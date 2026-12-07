export class RequestBodyError extends Error {
  readonly kind: 'too-large' | 'timeout' | 'aborted';
  constructor(kind: 'too-large' | 'timeout' | 'aborted') { super(`Request body ${kind}`); this.kind = kind; }
}
/** Shared byte bound for login, project mutations and chat; never waits for cancellation to settle. */
export async function readRequestBytes(request: Request, maximum: number, options: { timeoutMs?: number; signal?: AbortSignal } = {}): Promise<Buffer> {
  const signal = options.signal ?? request.signal;
  if (signal.aborted) throw new RequestBodyError('aborted');
  const length = request.headers.get('content-length');
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > maximum)) throw new RequestBodyError('too-large');
  if (!request.body) return Buffer.alloc(0);
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  let timer: NodeJS.Timeout | undefined;
  let abort = () => {};
  // Upstream's ES2022 types do not include Promise.withResolvers.
  const interrupted = new Promise<never>((_, reject) => {
    abort = () => { reject(new RequestBodyError('aborted')); void reader.cancel().catch(() => {}); };
    signal.addEventListener('abort', abort, { once: true });
    if (options.timeoutMs !== undefined) timer = setTimeout(() => {
      reject(new RequestBodyError('timeout'));
      void reader.cancel().catch(() => {});
    }, options.timeoutMs);
  });
  try {
    if (signal.aborted) abort();
    while (true) {
      const chunk = await Promise.race([reader.read(), interrupted]);
      if (signal.aborted) throw new RequestBodyError('aborted');
      if (chunk.done) break;
      size += chunk.value.byteLength;
      if (size > maximum) {
        void reader.cancel().catch(() => {});
        throw new RequestBodyError('too-large');
      }
      chunks.push(chunk.value);
    }
  } finally {
    clearTimeout(timer);
    signal.removeEventListener('abort', abort);
    reader.releaseLock();
  }
  return Buffer.concat(chunks, size);
}
