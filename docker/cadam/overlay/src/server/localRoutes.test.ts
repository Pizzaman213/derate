import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { TestContext } from 'node:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore } from './localStore.ts';
import { LocalUploads } from './localUploads.ts';
import { localRoutes, initializeLocalStorage } from './localRoutes.ts';

function server(t: TestContext) {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-routes-'));
  const database = new LocalDatabase(directory);
  const store = new LocalStore(database);
  const uploads = new LocalUploads(store, false);
  const oldUser = process.env.CADAM_USER;
  const oldPassword = process.env.CADAM_PASSWORD;
  const oldManaged = process.env.CADAM_GATE_MANAGED;
  process.env.CADAM_GATE_MANAGED = 'true';
  process.env.CADAM_USER = 'local';
  process.env.CADAM_PASSWORD = 'private-test-password';
  t.after(() => {
    database.close(); rmSync(directory, { recursive: true, force: true });
    if (oldUser === undefined) delete process.env.CADAM_USER; else process.env.CADAM_USER = oldUser;
    if (oldPassword === undefined) delete process.env.CADAM_PASSWORD; else process.env.CADAM_PASSWORD = oldPassword;
    if (oldManaged === undefined) delete process.env.CADAM_GATE_MANAGED; else process.env.CADAM_GATE_MANAGED = oldManaged;
  });
  const call = (path: string, method = 'GET', body?: unknown, headers: Record<string, string> = {}) => {
    const request = new Request(`http://cadam.lan:3092/cadam/api/${path}`, {
      method, headers: { authorization: `Basic ${Buffer.from('local:private-test-password').toString('base64')}`,
        origin: 'http://cadam.lan:3092', 'content-type': 'application/json', ...headers },
      ...(body === undefined ? {} : { body: body instanceof Uint8Array ? new Uint8Array(body) : typeof body === 'string' ? body : JSON.stringify(body) }),
    });
    return localRoutes(request, store, uploads);
  };
  return { store, uploads, call };
}
test('HTTP routes enforce credentials/origin and reject malformed input without trusting server fields', async (t) => {
  const { call } = server(t);
  assert.equal((await call('conversations', 'GET', undefined, { authorization: '' }))!.status, 401);
  assert.equal((await call('conversations', 'POST', {}, { origin: 'http://elsewhere.lan:3092' }))!.status, 403);
  assert.equal((await call('conversations', 'POST', '{broken'))!.status, 400);
  assert.equal((await call('conversations', 'POST', { id: randomUUID(), title: 'Plate', user_id: randomUUID() }))!.status, 400);
  assert.equal((await call(`conversations/${randomUUID()}`))!.status, 404);
  assert.equal((await call('conversations/not-uuid'))!.status, 400);
  const projectId = randomUUID();
  await call('conversations', 'POST', { id: projectId, title: 'Bounded' });
  assert.equal((await call(`conversations/${projectId}/uploads/mesh/${randomUUID()}`, 'PUT', '', {
    'content-type': 'model/stl', 'content-length': '104857601', 'x-cadam-filename': 'huge.stl',
  }))!.status, 400);
});
test('HTTP project and message payloads follow the client contract with bare list responses', async (t) => {
  const { store, call } = server(t);
  const id = randomUUID();
  const response = await call('conversations', 'POST', { id, title: 'Plate', settings: { model: 'served/exact/model' } });
  assert.equal(response!.status, 200);
  const project = await response!.json();
  assert.equal(project.user_id, store.database.ownerId);
  assert.equal(project.type, 'parametric');
  const messageId = randomUUID();
  assert.equal((await call(`conversations/${id}/messages`, 'POST', { id: messageId, role: 'user', parent_message_id: null, parts: [{ type: 'text', text: 'Make a plate' }], metadata: {} }))!.status, 200);
  const messages = await (await call(`conversations/${id}/messages`))!.json();
  assert.equal(Array.isArray(messages), true);
  assert.equal(messages[0].id, messageId);
  const list = await (await call('conversations'))!.json();
  assert.equal(list[0].first_message.text, 'Make a plate');
  assert.equal(list[0].message_count, 1);
  const patched = await (await call(`conversations/${id}/messages/${messageId}`, 'PATCH', { rating: -1 }))!.json();
  assert.equal(patched.rating, -1);
  assert.deepEqual(await (await call(`conversations/${id}`, 'DELETE'))!.json(), { ok: true });
  assert.equal((await call(`conversations/${id}/messages`))!.status, 404);
});
test('HTTP upload requests expose bytes and metadata but not filesystem paths', async (t) => {
  const { store, call } = server(t);
  const id = randomUUID();
  store.createConversation({ id, title: 'Plate' });
  const objectId = randomUUID();
  const path = `conversations/${id}/uploads/mesh/${objectId}`;
  const body = 'solid triangle\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid triangle\n';
  const put = await call(path, 'PUT', body, { 'content-type': 'model/stl', 'x-cadam-filename': encodeURIComponent('my plate.stl') });
  assert.equal(put!.status, 200);
  const metadata = await put!.json();
  assert.equal(metadata.original_name, 'my plate.stl');
  assert.equal('storage_key' in metadata, false);
  assert.deepEqual(await (await call(`${path}?metadata=1`))!.json(), metadata);
  const bytes = await call(path);
  assert.equal(bytes!.headers.get('content-type'), 'model/stl');
  assert.equal(await bytes!.text(), body);
  assert.deepEqual(await (await call(path, 'DELETE'))!.json(), { ok: true });
  assert.equal((await call(path))!.status, 404);
});
test('startup and cancel dispatch make interrupted turns recoverable and block late continuation', async (t) => {
  const { store, uploads, call } = server(t);
  const id = randomUUID();
  store.createConversation({ id, title: 'Plate' });
  const first = store.startTurn(id, { id: randomUUID(), model: 'exact/model', parent_message_id: null });
  initializeLocalStorage(store, uploads);
  assert.equal(store.getTurn(id, first.id).state, 'failed');
  const next = store.startTurn(id, { id: randomUUID(), model: 'different/model', parent_message_id: null });
  const controller = new AbortController();
  store.registerTurnAbort(id, next.id, controller);
  const response = await call(`conversations/${id}/turns/${next.id}/cancel`, 'POST');
  assert.deepEqual(await response!.json(), { ok: true });
  assert.equal(controller.signal.aborted, true);
  assert.equal(store.getTurn(id, next.id).state, 'cancelled');
});
test('HTTP generated images require the matching durable round header before replacing bytes', async (t) => {
  const { store, call } = server(t);
  const project = store.createConversation({ id: randomUUID(), title: 'Plate' });
  const turn = store.startTurn(project.id, { id: randomUUID(), model: 'model', parent_message_id: null });
  const assistant = store.insertMessage(project.id, { id: randomUUID(), role: 'assistant', parent_message_id: null, parts: [] },
    { turnId: turn.id, turnStep: turn.steps });
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC', 'base64');
  const headers = { 'content-type': 'image/png', 'x-cadam-filename': 'current.png', 'x-cadam-turn-id': turn.id };
  store.setTurnState(project.id, turn.id, 'awaiting_tool');
  const next = store.continueTurn(project.id, turn.id);
  for (const kind of ['thumbnail', 'inspection']) {
    const path = `conversations/${project.id}/uploads/${kind}/${assistant.id}`;
    assert.equal((await call(path, 'PUT', png, { ...headers, 'x-cadam-turn-step': String(next.steps) }))!.status, 200);
    for (const [step, status] of [[undefined, 400], [String(turn.steps), 409], [String(next.steps + 1), 409], ['0', 400], ['1.5', 400]] as const) {
      assert.equal((await call(path, 'PUT', png, {
        ...headers, 'x-cadam-filename': 'stale.png', ...(step === undefined ? {} : { 'x-cadam-turn-step': step }),
      }))!.status, status);
      assert.equal((await (await call(`${path}?metadata=1`))!.json()).original_name, 'current.png');
    }
    assert.equal((await call(path, 'PUT', png, {
      'content-type': 'image/png', 'x-cadam-filename': 'unbound.png', 'x-cadam-turn-step': String(next.steps),
    }))!.status, 409);
    assert.deepEqual(Buffer.from(await (await call(path))!.arrayBuffer()), png);
  }
});
