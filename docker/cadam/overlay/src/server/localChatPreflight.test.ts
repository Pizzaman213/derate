import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore } from './localStore.ts';
import { LocalUploads } from './localUploads.ts';
import { reserveTurn } from './localChatTurn.ts';
import { handleAiChatRequest } from './aiChat.ts';

const exactModel = 'provider/model/exact';
test('actual chat handler releases failed discovery, unavailable model and invalid context continuations before reservation', async (t) => {
  let failure = 'discovery';
  let duringDiscovery: (() => void) | undefined;
  const server = createServer((request, response) => {
    assert.equal(request.url, '/v1/models');
    duringDiscovery?.();
    response.writeHead(failure === 'discovery' ? 503 : 200, { 'Content-Type': 'application/json' });
    response.end(JSON.stringify({ data: [{ id: failure === 'model' ? 'another/model' : exactModel, modality: 'text' }] }));
  });
  const listening = once(server, 'listening');
  server.listen(0, '127.0.0.1');
  await listening;
  t.after(async () => { const closed = once(server, 'close'); server.close(); server.closeAllConnections(); await closed; });
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const environment = { CADAM_GATE_MANAGED: 'true', CADAM_USER: 'local', CADAM_PASSWORD: 'preflight-password',
    CADAM_BASE_URL: `http://127.0.0.1:${address.port}/v1`, CADAM_API_KEY: 'fixture-key', CADAM_DEFAULT_MODEL: exactModel, CADAM_VISION: 'false' };
  const previous = Object.fromEntries(Object.keys(environment).map((name) => [name, process.env[name]]));
  Object.assign(process.env, environment);
  t.after(() => { for (const [name, value] of Object.entries(previous)) { if (value === undefined) delete process.env[name]; else process.env[name] = value; } });
  const directory = mkdtempSync(join(tmpdir(), 'cadam-preflight-'));
  const database = new LocalDatabase(directory);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  const store = new LocalStore(database);
  const uploads = new LocalUploads(store, false);
  const prepare = (missingMesh = false) => {
    const conversation = store.createConversation({ id: randomUUID(), title: 'Plate', settings: { model: exactModel } });
    const parts = missingMesh ? [{ type: 'data-mesh-context', data: { meshId: randomUUID(), fileType: 'stl', filename: 'missing.stl' } }]
      : [{ type: 'text', text: 'Make a plate' }];
    const user = store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts });
    const reserved = reserveTurn(store, conversation.id, user.id, exactModel);
    store.setTurnState(conversation.id, reserved.turn.id, 'awaiting_tool');
    return { conversation, reserved };
  };
  const call = (conversationId: string, turnId: string) => handleAiChatRequest(new Request('http://cadam.lan:3092/cadam/api/parametric-chat', {
    method: 'POST', headers: { authorization: `Basic ${Buffer.from('local:preflight-password').toString('base64')}`,
      origin: 'http://cadam.lan:3092', 'content-type': 'application/json' }, body: JSON.stringify({ conversationId, turnId }),
  }), { store, uploads });
  for (failure of ['discovery', 'model', 'context']) {
    const { conversation, reserved } = prepare(failure === 'context');
    const response = await call(conversation.id, reserved.turn.id);
    assert.equal(response.status, failure === 'discovery' ? 503 : failure === 'model' ? 409 : 400);
    assert.match(JSON.stringify(await response.json()), failure === 'discovery' ? /discovery failed/ : failure === 'model' ? /unavailable/ : /STL is missing/);
    const turn = store.getTurn(conversation.id, reserved.turn.id);
    assert.equal(turn.state, 'failed');
    assert.equal(turn.steps, 1);
    store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: reserved.assistantId, parts: [{ type: 'text', text: 'Retry' }] });
  }
  failure = 'discovery';
  const { conversation, reserved } = prepare();
  duringDiscovery = () => { reserveTurn(store, conversation.id, reserved.assistantId, 'ignored', reserved.turn.id); };
  assert.equal((await call(conversation.id, reserved.turn.id)).status, 503);
  const newer = store.getTurn(conversation.id, reserved.turn.id);
  assert.equal(newer.steps, 2);
  assert.equal(newer.state, 'running');
  duringDiscovery = undefined;
  // A duplicate while the next step is running must not capture/fail that step.
  assert.equal((await call(conversation.id, reserved.turn.id)).status, 409);
  assert.equal(store.getTurn(conversation.id, reserved.turn.id).state, 'running');
});
