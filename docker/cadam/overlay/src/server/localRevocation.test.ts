import { test } from 'node:test';
import type { TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { localLoginRoutes } from './localLoginRoutes.ts';
import { localSessions, SESSION_COOKIE } from './localSessions.ts';
import { bindLocalResponse } from './localResponse.ts';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore } from './localStore.ts';
import { LocalUploads } from './localUploads.ts';
import { localRoutes } from './localRoutes.ts';
import { handleAiChatRequest } from './aiChat.ts';

const origin = 'http://cadam.lan:3094';
const exactModel = 'fixture/exact-model';
function fixture(t: TestContext) {
  const values = { CADAM_GATE_MANAGED: 'false', CADAM_USER: 'derate', CADAM_PASSWORD: 'revocation-test-password', CADAM_DEFAULT_MODEL: exactModel, CADAM_VISION: 'false', CADAM_API_KEY: 'fixture-only-key' };
  const previous = Object.fromEntries([...Object.keys(values), 'CADAM_BASE_URL'].map(key => [key, process.env[key]]));
  Object.assign(process.env, values);
  t.after(() => { for (const [key, value] of Object.entries(previous)) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  const directory = mkdtempSync(join(tmpdir(), 'cadam-revoke-'));
  const database = new LocalDatabase(directory);
  const store = new LocalStore(database);
  const uploads = new LocalUploads(store, false);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  const cookie = `${SESSION_COOKIE}=${localSessions.create()}`;
  const request = new Request(`${origin}/cadam/`, { headers: { cookie } });
  const csrf = localSessions.session(request)!.csrf;
  const logout = async () => {
    const response = await localLoginRoutes(new Request(`${origin}/cadam/logout`, { method: 'POST', headers: { cookie, origin, 'content-type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ csrf }) }));
    assert.equal(response?.status, 303);
  };
  return { store, uploads, cookie, logout };
}
test('logout cancels already admitted paused create and upload bodies before any store mutation', async (t) => {
  const { store, uploads, cookie, logout } = fixture(t);
  const conversation = store.createConversation({ id: randomUUID(), title: 'Existing project' });
  let cancelCount = 0;
  const admitted: Promise<void>[] = [];
  const pending: Promise<Response | undefined>[] = [];
  for (const path of ['conversations', `conversations/${conversation.id}/uploads/mesh/${randomUUID()}`]) {
    let started!: () => void;
    admitted.push(new Promise<void>(resolve => { started = resolve; }));
    const body = new ReadableStream<Uint8Array>({ pull() { started(); }, cancel() { cancelCount++; } });
    const request = new Request(`${origin}/cadam/api/${path}`, { method: path === 'conversations' ? 'POST' : 'PUT', headers: { cookie, origin, 'content-type': path === 'conversations' ? 'application/json' : 'model/stl', 'x-cadam-filename': 'private.stl' }, body, duplex: 'half' } as RequestInit);
    pending.push(localRoutes(request, store, uploads));
  }
  await Promise.all(admitted);
  await logout();
  assert.deepEqual((await Promise.all(pending)).map(response => response?.status), [401, 401]);
  assert.equal(cancelCount, 2);
  assert.equal(store.listConversations().length, 1);
  assert.deepEqual(store.listMessages(conversation.id), []);
});
test('logout during paused discovery cancels model preflight and creates no turn or assistant message', async (t) => {
  const { store, uploads, cookie, logout } = fixture(t);
  let entered!: () => void;
  const paused = new Promise<void>(resolve => { entered = resolve; });
  let release!: () => void;
  const resume = new Promise<void>(resolve => { release = resolve; });
  const server = createServer(async (_request, response) => {
    entered(); await resume;
    response.setHeader('Content-Type', 'application/json');
    response.end(JSON.stringify({ data: [{ id: exactModel, modality: 'text' }] }));
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(async () => { release(); const closed = once(server, 'close'); server.close(); server.closeAllConnections(); await closed; });
  const address = server.address(); assert.ok(address && typeof address !== 'string');
  process.env.CADAM_BASE_URL = `http://127.0.0.1:${address.port}/v1`;
  const conversation = store.createConversation({ id: randomUUID(), title: 'Paused preflight', settings: { model: exactModel } });
  const message = store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts: [{ type: 'text', text: 'Build a plate' }] });
  const pending = handleAiChatRequest(new Request(`${origin}/cadam/api/parametric-chat`, { method: 'POST', headers: { cookie, origin, 'content-type': 'application/json' }, body: JSON.stringify({ conversationId: conversation.id, model: exactModel }) }), { store, uploads });
  await paused; await logout(); release();
  assert.equal((await pending).status, 401);
  assert.equal(store.listMessages(conversation.id).length, 1);
  assert.equal(store.getConversation(conversation.id).current_message_leaf_id, message.id);
});
test('logout closes an already admitted stalled response reader and cancels its upstream', async (t) => {
  const { cookie, logout } = fixture(t);
  let cancelled = false;
  const upstream = new ReadableStream<Uint8Array>({ start(controller) { controller.enqueue(new TextEncoder().encode('first chunk')); }, cancel() { cancelled = true; } });
  const response = bindLocalResponse(new Request(`${origin}/cadam/api/source`, { headers: { cookie } }), new Response(upstream));
  const reader = response.body!.getReader();
  assert.equal(new TextDecoder().decode((await reader.read()).value), 'first chunk');
  const pending = assert.rejects(reader.read(), /CADAM session ended/);
  await logout(); await pending;
  assert.equal(cancelled, true);
});
test('logout aborts the real SDK model stream, closes its client response and cancels the reserved turn', { timeout: 5000 }, async (t) => {
  const { store, uploads, cookie, logout } = fixture(t);
  let entered!: () => void;
  let upstreamClosed!: () => void;
  const streaming = new Promise<void>(resolve => { entered = resolve; });
  const disconnected = new Promise<void>(resolve => { upstreamClosed = resolve; });
  const server = createServer(async (request, response) => {
    if (request.url === '/v1/models') {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ data: [{ id: exactModel, modality: 'text' }] }));
      return;
    }
    let text = '';
    for await (const chunk of request) text += chunk;
    if (!JSON.parse(text).stream) {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ id: 'title', model: exactModel, choices: [{ message: { role: 'assistant', content: 'Plate' }, finish_reason: 'stop' }] }));
      return;
    }
    response.once('close', upstreamClosed);
    response.writeHead(200, { 'Content-Type': 'text/event-stream' });
    response.write(`data: ${JSON.stringify({ id: 'fixture', object: 'chat.completion.chunk', created: 1, model: exactModel, choices: [{ index: 0, delta: { role: 'assistant', content: 'Working' }, finish_reason: null }] })}\n\n`);
    entered();
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(async () => { const closed = once(server, 'close'); server.close(); server.closeAllConnections(); await closed; });
  const address = server.address(); assert.ok(address && typeof address !== 'string');
  process.env.CADAM_BASE_URL = `http://127.0.0.1:${address.port}/v1`;
  const conversation = store.createConversation({ id: randomUUID(), title: 'Active stream', settings: { model: exactModel } });
  store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts: [{ type: 'text', text: 'Build a plate' }] });
  const response = await handleAiChatRequest(new Request(`${origin}/cadam/api/parametric-chat`, { method: 'POST', headers: { cookie, origin, 'content-type': 'application/json' }, body: JSON.stringify({ conversationId: conversation.id, model: exactModel }) }), { store, uploads });
  assert.equal(response.status, 200);
  const reader = response.body!.getReader();
  let text = '';
  while (!text.includes('"turnId"')) text += new TextDecoder().decode((await reader.read()).value);
  const turnId = /"turnId":"([^"]+)"/.exec(text)?.[1];
  assert.ok(turnId);
  await streaming;
  await logout();
  await assert.rejects(reader.read(), /CADAM session ended/);
  await disconnected;
  assert.equal(store.getTurn(conversation.id, turnId).state, 'cancelled');
});
test('main stream failure aborts a concurrently stalled title before logout detaches any work', { timeout: 5000 }, async (t) => {
  const { store, uploads, cookie, logout } = fixture(t);
  let titleEntered!: () => void;
  let titleClosed!: () => void;
  const titleStarted = new Promise<void>(resolve => { titleEntered = resolve; });
  const titleDisconnected = new Promise<void>(resolve => { titleClosed = resolve; });
  const server = createServer(async (request, response) => {
    if (request.url === '/v1/models') {
      response.setHeader('Content-Type', 'application/json');
      response.end(JSON.stringify({ data: [{ id: exactModel, modality: 'text' }] }));
      return;
    }
    let text = '';
    for await (const chunk of request) text += chunk;
    if (!JSON.parse(text).stream) {
      response.once('close', titleClosed);
      response.writeHead(200, { 'Content-Type': 'application/json' });
      response.flushHeaders();
      titleEntered();
      return; // Deliberately stalled fixture-only title response.
    }
    await titleStarted;
    response.writeHead(200, { 'Content-Type': 'text/event-stream' });
    const chunk = (delta: unknown, finish_reason: string | null = null) => `data: ${JSON.stringify({ id: 'fixture', object: 'chat.completion.chunk', created: 1, model: exactModel, choices: [{ index: 0, delta, finish_reason }] })}\n\n`;
    response.write(chunk({ role: 'assistant', tool_calls: [{ index: 0, id: 'unsupported', type: 'function', function: { name: 'unsupported_fixture_tool', arguments: '{}' } }] }));
    response.end(`${chunk({}, 'tool_calls')}data: [DONE]\n\n`);
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(async () => { const closed = once(server, 'close'); server.close(); server.closeAllConnections(); await closed; });
  const address = server.address(); assert.ok(address && typeof address !== 'string');
  process.env.CADAM_BASE_URL = `http://127.0.0.1:${address.port}/v1`;
  const conversation = store.createConversation({ id: randomUUID(), title: 'Preserved title', settings: { model: exactModel } });
  store.insertMessage(conversation.id, { id: randomUUID(), role: 'user', parent_message_id: null, parts: [{ type: 'text', text: 'Build a plate' }] });
  const response = await handleAiChatRequest(new Request(`${origin}/cadam/api/parametric-chat`, { method: 'POST', headers: { cookie, origin, 'content-type': 'application/json' }, body: JSON.stringify({ conversationId: conversation.id, model: exactModel }) }), { store, uploads });
  assert.equal(response.status, 200);
  const consumed = response.text().catch(() => '');
  await titleDisconnected; // Must happen on failure itself, before a later logout.
  const assistant = store.listMessages(conversation.id).find(message => message.role === 'assistant');
  assert.ok(assistant?.metadata?.turnId);
  assert.equal(store.getTurn(conversation.id, assistant.metadata.turnId).state, 'failed');
  await logout();
  await consumed;
  assert.equal(store.getTurn(conversation.id, assistant.metadata.turnId).state, 'failed');
  assert.equal(store.getConversation(conversation.id).title, 'Preserved title');
});
