import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { test, type TestContext } from 'node:test';
import { localChatState } from './localChatState.ts';

// Vite supplies the browser API origin and extensionless imports in production.
// Resolve only this module's browser boundary; exercise the real SDK transport.
const hooks = registerHooks({
  resolve(specifier, context, nextResolve) {
    if (context.parentURL === new URL('./localChatTransport.ts', import.meta.url).href) {
      if (specifier === '@/services/api') return {
        url: `data:text/javascript,${encodeURIComponent(`
          export const apiUrl = (path) => 'http://cadam.test/cadam/api/' + path;
          export async function apiJson(path, init) {
            const response = await fetch(apiUrl(path), init);
            if (!response.ok) throw new Error('API mutation failed');
            return response.json();
          }
        `)}`, shortCircuit: true,
      };
      if (specifier === './localChatState' || specifier === './localToolResults') return {
        url: new URL(`${specifier}.ts`, import.meta.url).href, shortCircuit: true,
      };
    }
    return nextResolve(specifier, context);
  },
});
// The resolver must be installed before this import; a static import loads too soon.
const { createLocalChatTransport, beginChatTurn, activeChatTurn, stopLocalChatTurn } =
  await import('./localChatTransport.ts');
hooks.deregister();

type ResponseFixture = { response: Response; push(chunk: unknown): void; close(): void };

function fixture(t: TestContext, project: string) {
  const responses: ResponseFixture[] = [];
  const bodies: unknown[] = [];
  const cancellations: string[] = [];
  t.mock.method(globalThis, 'fetch', async (url: string | URL | Request, init?: RequestInit) => {
    const path = String(url);
    if (path.endsWith('/parametric-chat')) {
      bodies.push(JSON.parse(String(init?.body)));
      const stream = responseStream();
      responses.push(stream);
      return stream.response;
    }
    cancellations.push(path);
    return Response.json({ ok: true });
  });
  t.after(() => localChatState.forget(project));
  const transport = createLocalChatTransport(project);
  return {
    responses, bodies, cancellations,
    async open() {
      const stream = await transport.sendMessages({
        trigger: 'submit-message', chatId: project, messages: [],
        messageId: undefined, abortSignal: undefined,
      });
      return stream.getReader();
    },
  };
}
function responseStream(): ResponseFixture {
  let source!: ReadableStreamDefaultController<Uint8Array>;
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({ start(controller) { source = controller; } });
  return {
    response: new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }),
    push(chunk: unknown) { source.enqueue(encoder.encode(`data: ${JSON.stringify(chunk)}\n\n`)); },
    close() { source.close(); },
  };
}
function turn(project: string, step: number) {
  return {
    type: 'data-turn', transient: true,
    data: { conversationId: project, turnId: 'turn', model: 'provider/exact/model', step },
  };
}

test('cached transport keeps initial and continuation bodies unchanged while consuming exact steps', async (t) => {
  const project = 'transport-steps';
  const f = fixture(t, project);
  beginChatTurn(project, 'provider/exact/model');
  const first = await f.open();
  f.responses[0].push(turn(project, 1));
  assert.deepEqual((await first.read()).value, turn(project, 1));
  f.responses[0].close();
  assert.equal((await first.read()).done, true);
  const next = await f.open();
  f.responses[1].push(turn(project, 2));
  assert.deepEqual((await next.read()).value, turn(project, 2));
  f.responses[1].close();
  assert.equal((await next.read()).done, true);
  assert.deepEqual(f.bodies, [
    { conversationId: project, model: 'provider/exact/model' },
    { conversationId: project, turnId: 'turn' },
  ]);
  assert.deepEqual(activeChatTurn(project), { turnId: 'turn', model: 'provider/exact/model', step: 2 });
});

test('older same-turn headers and payloads are suppressed without remotely cancelling the live round', async (t) => {
  const project = 'transport-delayed-round';
  const f = fixture(t, project);
  beginChatTurn(project, 'provider/exact/model');
  const first = await f.open();
  f.responses[0].push(turn(project, 1));
  await first.read();
  const delayed = await f.open();
  const newest = await f.open();
  f.responses[2].push(turn(project, 3));
  assert.deepEqual((await newest.read()).value, turn(project, 3));
  f.responses[0].push({ type: 'text-start', id: 'old-first' });
  f.responses[0].close();
  assert.equal((await first.read()).done, true);
  f.responses[1].push(turn(project, 2));
  f.responses[1].push({ type: 'text-start', id: 'old-delayed' });
  f.responses[1].close();
  assert.equal((await delayed.read()).done, true);
  f.responses[2].close();
  assert.equal((await newest.read()).done, true);
  assert.deepEqual(f.cancellations, []);
  assert.deepEqual(activeChatTurn(project), { turnId: 'turn', model: 'provider/exact/model', step: 3 });
});

test('Stop before the first data-turn cancels its late remote reservation and suppresses every chunk', async (t) => {
  const project = 'transport-stop-before-turn';
  const f = fixture(t, project);
  beginChatTurn(project, 'provider/exact/model');
  const reader = await f.open();
  await stopLocalChatTurn(project);
  assert.deepEqual(f.cancellations, []);
  f.responses[0].push(turn(project, 1));
  f.responses[0].push({ type: 'text-start', id: 'stopped' });
  f.responses[0].close();
  assert.equal((await reader.read()).done, true);
  assert.deepEqual(f.cancellations, [`http://cadam.test/cadam/api/conversations/${project}/turns/turn/cancel`]);
  assert.equal(activeChatTurn(project), null);
});
