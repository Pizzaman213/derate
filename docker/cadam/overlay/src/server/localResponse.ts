import { gateManaged, localRequestSignal, unauthorized } from './localAuth.ts';

const boundBodies = new WeakSet<ReadableStream<Uint8Array>>();

/** Session cancellation closes the upstream reader even while its next chunk is stalled. */
export function bindLocalResponse(request: Request, response: Response): Response {
  if (gateManaged() || (response.body && boundBodies.has(response.body))) return response;
  const signal = localRequestSignal(request);
  if (signal.aborted) {
    void response.body?.cancel().catch(() => {});
    return unauthorized();
  }
  if (!response.body) return response;
  const reader = response.body.getReader();
  let abort = () => {};
  const cleanup = () => signal.removeEventListener('abort', abort);
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      abort = () => {
        cleanup();
        void reader.cancel().catch(() => {});
        controller.error(new DOMException('CADAM session ended', 'AbortError'));
      };
      signal.addEventListener('abort', abort, { once: true });
      if (signal.aborted) abort();
    },
    async pull(controller) {
      try {
        const chunk = await reader.read();
        if (signal.aborted) return;
        if (chunk.done) { cleanup(); controller.close(); }
        else controller.enqueue(chunk.value);
      } catch (error) { cleanup(); if (!signal.aborted) controller.error(error); }
    },
    cancel(reason) { cleanup(); return reader.cancel(reason); },
  });
  boundBodies.add(body);
  return new Response(body, { status: response.status, statusText: response.statusText, headers: response.headers });
}
