import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { generateText } from 'ai';
import { derateModel, getDerateCatalog } from './derateModels.ts';

async function fixture(t: { after: (fn: () => void | Promise<void>) => void }) {
  let status = 200;
  let catalog: unknown = { data: [
    { id: 'provider/exact/model', context_length: 32768, modality: 'text' },
    { id: 'other/provider/exact/model', context_length: null, modality: 'text' },
    { id: 'image-by-name', context_length: 8192, modality: 'speech' },
    { id: 'unclassified-model', context_length: 4096 },
  ] };
  const requests: { path: string; auth: string | undefined; body: unknown }[] = [];
  const server = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(Buffer.from(chunk));
    const raw = Buffer.concat(chunks).toString();
    requests.push({ path: request.url!, auth: request.headers.authorization, body: raw ? JSON.parse(raw) : null });
    response.writeHead(status, { 'Content-Type': 'application/json' });
    if (status !== 200) { response.end(JSON.stringify({ error: 'private-provider-body test-secret' })); return; }
    if (request.url === '/v1/models') { response.end(JSON.stringify(catalog)); return; }
    response.end(JSON.stringify({
      id: 'completion-test', object: 'chat.completion', created: 1, model: 'provider/exact/model',
      choices: [{ index: 0, message: { role: 'assistant', content: 'Compiler feedback received.' }, finish_reason: 'stop' }],
      usage: { prompt_tokens: 5, completion_tokens: 4, total_tokens: 9 },
    }));
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const address = server.address();
  assert.ok(address && typeof address !== 'string');
  const previous = { ...process.env };
  Object.assign(process.env, { CADAM_BASE_URL: `http://127.0.0.1:${address.port}/v1`,
    CADAM_API_KEY: 'test-only-provider-key', CADAM_DEFAULT_MODEL: 'provider/exact/model', CADAM_VISION: 'false' });
  t.after(() => {
    process.env = previous;
    server.closeAllConnections();
    server.close();
  });
  return { requests, setStatus: (value: number) => { status = value; }, setCatalog: (value: unknown) => { catalog = value; } };
}

test('discovery filters explicit text modality and preserves exact IDs and unknown context', async (t) => {
  const api = await fixture(t);
  assert.deepEqual(await getDerateCatalog(), { models: [
    { id: 'provider/exact/model', context_length: 32768 },
    { id: 'other/provider/exact/model', context_length: null },
  ], defaultModel: 'provider/exact/model', vision: false });
  assert.equal(api.requests[0].auth, 'Bearer test-only-provider-key');
  api.setCatalog({ data: [] });
  assert.deepEqual((await getDerateCatalog()).models, []);
});
test('catalog failures remain failures and never disclose upstream bodies as empty success', async (t) => {
  const api = await fixture(t);
  for (const status of [401, 403, 429]) {
    api.setStatus(status);
    await assert.rejects(getDerateCatalog, (error: Error) => error.message.includes(`HTTP ${status}`) && !error.message.includes('test-secret'));
  }
  api.setStatus(200);
  api.setCatalog({ not_a_catalog: true });
  await assert.rejects(getDerateCatalog, /invalid model catalog/);
});
test('compatible provider sends the selected ID unchanged without a 64k output or structured-output demand', async (t) => {
  const api = await fixture(t);
  const result = await generateText({ model: derateModel('other/provider/exact/model'), prompt: 'Explain this compiler result.' });
  assert.equal(result.text, 'Compiler feedback received.');
  const request = api.requests.find((item) => item.path === '/v1/chat/completions')!;
  const body = request.body as Record<string, unknown>;
  assert.equal(body.model, 'other/provider/exact/model');
  assert.equal(body.max_tokens, undefined);
  assert.equal(body.max_completion_tokens, undefined);
  assert.equal(body.response_format, undefined);
});
