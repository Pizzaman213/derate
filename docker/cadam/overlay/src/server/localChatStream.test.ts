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
import { handleAiChatRequest } from './aiChat.ts';

const exactModel = 'provider/owner/model/exact';
test('real compatible SDK streams stable build ID, persists browser result and continues exact turn model', async (t) => {
  const requests: Record<string, unknown>[] = [];
  const artifact = { title: 'Plate', version: 'v1', code: 'width=40; cube([width,30,4]);' };
  const server = createServer(async (request, response) => {
    if (request.url === '/v1/models') {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ data: [{ id: exactModel, modality: 'text', context_length: 8192 }] }));
      return;
    }
    let body = '';
    for await (const chunk of request) body += chunk;
    const parsed = JSON.parse(body);
    if (!parsed.stream) {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ id: 'auxiliary', model: exactModel, choices: [{ message: { role: 'assistant', content: 'Plate' }, finish_reason: 'stop' }], usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 } }));
      return;
    }
    requests.push(parsed);
    const followup = requests.length > 1;
    const name = followup ? 'answer_user' : 'build_parametric_model';
    const input = followup ? { message: 'Done.' } : artifact;
    response.writeHead(200, { 'Content-Type': 'text/event-stream' });
    response.write(`data: ${JSON.stringify({ id: 'fixture', object: 'chat.completion.chunk', created: 1, model: exactModel,
      choices: [{ index: 0, delta: { role: 'assistant', tool_calls: [{ index: 0, id: followup ? 'answer' : 'build', type: 'function', function: { name, arguments: JSON.stringify(input) } }] }, finish_reason: null }] })}\n\n`);
    response.write(`data: ${JSON.stringify({ id: 'fixture', object: 'chat.completion.chunk', created: 1, model: exactModel,
      choices: [{ index: 0, delta: {}, finish_reason: 'tool_calls' }], usage: { prompt_tokens: 10, completion_tokens: 20, total_tokens: 30 } })}\n\n`);
    response.end('data: [DONE]\n\n');
  });
  const listening = once(server, 'listening');
  server.listen(0, '127.0.0.1');
  await listening;
  t.after(async () => {
    const closed = once(server, 'close');
    server.close();
    server.closeAllConnections();
    await closed;
  });
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const names = ['CADAM_GATE_MANAGED', 'CADAM_BASE_URL', 'CADAM_API_KEY', 'CADAM_DEFAULT_MODEL', 'CADAM_VISION', 'CADAM_USER', 'CADAM_PASSWORD'] as const;
  const previous = names.map((name) => process.env[name]);
  process.env.CADAM_GATE_MANAGED = 'true';
  Object.assign(process.env, { CADAM_BASE_URL: `http://127.0.0.1:${address.port}/v1`, CADAM_API_KEY: 'fixture-test-key', CADAM_DEFAULT_MODEL: exactModel, CADAM_VISION: 'false', CADAM_USER: 'local', CADAM_PASSWORD: 'stream-test-password' });
  t.after(() => names.forEach((name, index) => { if (previous[index] === undefined) delete process.env[name]; else process.env[name] = previous[index]; }));
  const directory = mkdtempSync(join(tmpdir(), 'cadam-stream-'));
  const database = new LocalDatabase(directory);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  const store = new LocalStore(database);
  const conversation = store.createConversation({ id: randomUUID(), title: 'Plate', settings: { model: exactModel } });
  store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts: [{ type: 'text', text: 'Make a plate.' }] });
  const uploads = new LocalUploads(store, false);
  let turnId: string | undefined;
  let assistantId: string | undefined;
  for (let round = 0; round < 2; round++) {
    const result = await handleAiChatRequest(new Request('http://cadam.lan:3092/cadam/api/parametric-chat', {
      method: 'POST', headers: { authorization: `Basic ${Buffer.from('local:stream-test-password').toString('base64')}`,
        origin: 'http://cadam.lan:3092', 'content-type': 'application/json' },
      body: JSON.stringify(round ? { conversationId: conversation.id, turnId } : { conversationId: conversation.id, model: exactModel }),
    }), { store, uploads });
    assert.equal(result.status, 200);
    const chunks = (await result.text()).split('\n')
      .filter((line) => line.startsWith('data: ') && line !== 'data: [DONE]')
      .map((line) => JSON.parse(line.slice(6)));
    const snapshot = chunks.find((chunk) => chunk.type === 'data-turn')?.data;
    assert.ok(snapshot);
    assert.equal(snapshot.conversationId, conversation.id);
    assert.equal(snapshot.model, exactModel);
    assert.equal(snapshot.step, round + 1);
    if (turnId) assert.equal(snapshot.turnId, turnId);
    turnId = snapshot.turnId;
    const start = chunks.find((chunk) => chunk.type === 'start');
    assert.ok(start);
    if (assistantId) assert.equal(start.messageId, assistantId);
    assistantId = start.messageId;
    assert.ok(chunks.some((chunk) => chunk.type === 'tool-input-available'));
    const final = store.listMessages(conversation.id).find((message) => message.id === assistantId)!;
    assert.ok(final);
    const parts = final.parts.map((part) => part.type === 'tool-build_parametric_model' && part.state === 'input-available'
      ? { ...part, state: 'output-available' as const, output: { status: 'success' as const, message: 'Compiled.' } }
      : part.type === 'tool-answer_user' && part.state === 'input-available'
        ? { ...part, state: 'output-available' as const, output: { message: part.input.message } } : part);
    store.patchMessage(conversation.id, final.id, { parts, turnId: snapshot.turnId, turnStep: snapshot.step });
    if (!round) store.patchConversation(conversation.id, { settings: { model: 'different/model' } });
  }
  assert.equal(store.getTurn(conversation.id, turnId!).state, 'completed');
  assert.deepEqual(requests.map((request) => request.model), [exactModel, exactModel]);
  for (const request of requests) {
    assert.equal(request.tool_choice, 'auto');
    assert.equal(request.max_tokens, undefined);
    assert.equal(request.max_completion_tokens, undefined);
    assert.equal(request.response_format, undefined);
  }
});
