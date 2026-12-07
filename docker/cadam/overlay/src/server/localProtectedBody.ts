import { MAX_UPLOAD_BYTES } from '../../shared/localApi.ts';
import { authenticateLocal, localRequestSignal } from './localAuth.ts';
import { LocalStoreError } from './localStore.ts';
import { readRequestBytes, RequestBodyError } from './localRequestBody.ts';

export async function readLocalBytes(request: Request, maximum = MAX_UPLOAD_BYTES): Promise<Buffer> {
  try {
    const bytes = await readRequestBytes(request, maximum, { signal: localRequestSignal(request) });
    authenticateLocal(request);
    return bytes;
  } catch (error) {
    if (!(error instanceof RequestBodyError)) throw error;
    authenticateLocal(request);
    throw new LocalStoreError(400, error.kind === 'too-large' ? 'Request body is too large' : 'Request body interrupted');
  }
}
export async function readLocalJson(request: Request): Promise<unknown> {
  const bytes = await readLocalBytes(request, 16 * 1024 * 1024);
  try { return JSON.parse(bytes.toString('utf8')); }
  catch { throw new LocalStoreError(400, 'Malformed JSON'); }
}
