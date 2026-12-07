import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readRequestBytes, RequestBodyError } from './localRequestBody.ts';

const endpoint = 'http://cadam.lan:3094/cadam/login';
test('shared body reader enforces declared and streamed bounds without buffering beyond the cap', async () => {
  assert.equal((await readRequestBytes(new Request(endpoint, { method: 'POST', body: 'small' }), 5)).toString(), 'small');
  for (const request of [new Request(endpoint, { method: 'POST', body: 'large', headers: { 'content-length': '100' } }), new Request(endpoint, { method: 'POST', body: 'oversized' })]) {
    await assert.rejects(readRequestBytes(request, 5), error => error instanceof RequestBodyError && error.kind === 'too-large');
  }
});
test('revocation cancels a paused body and timeout uses its distinct error kind', async () => {
  for (const timeout of [false, true]) {
    const controller = new AbortController();
    let cancelled = false;
    let readStarted!: () => void;
    const started = new Promise<void>(resolve => { readStarted = resolve; });
    const body = new ReadableStream<Uint8Array>({ pull() { readStarted(); }, cancel() { cancelled = true; } });
    const request = new Request(endpoint, { method: 'POST', body, duplex: 'half' } as RequestInit);
    const pending = readRequestBytes(request, 5, { signal: controller.signal, ...(timeout ? { timeoutMs: 10 } : {}) });
    const refusal = assert.rejects(pending, error => error instanceof RequestBodyError && error.kind === (timeout ? 'timeout' : 'aborted'));
    await started;
    if (!timeout) controller.abort();
    await refusal;
    assert.equal(cancelled, true);
  }
});
