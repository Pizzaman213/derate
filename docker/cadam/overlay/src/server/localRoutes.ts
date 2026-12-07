import { json } from './api.ts';
import { authenticateLocal, requestRefusal } from './localAuth.ts';
import { LocalStore, LocalStoreError, localStore } from './localStore.ts';
import { LocalUploads, localUploads } from './localUploads.ts';
import { uploadKindSchema, uuidSchema, turnStepSchema } from '../../shared/localApi.ts';
import { parseLocal } from './localStore.ts';
import { readLocalJson as requestJson, readLocalBytes as requestBytes } from './localProtectedBody.ts';

/** Called once at process initialization, before readiness is advertised. */
export function initializeLocalStorage(store = localStore(), uploads = localUploads()): void {
  store.recoverInterruptedTurns();
  uploads.recoverDeletions();
}
/** Returns undefined only when this dispatcher does not own the route. Auth is never optional. */
export async function localRoutes(request: Request, store: LocalStore = localStore(), uploads: LocalUploads = localUploads()): Promise<Response | undefined> {
  const url = new URL(request.url);
  const prefix = '/cadam/api/conversations';
  if (url.pathname !== prefix && !url.pathname.startsWith(`${prefix}/`)) return undefined;
  try {
    const method = request.method;
    const pieces = url.pathname.slice(prefix.length).split('/').filter(Boolean);
    const refusal = requestRefusal(request);
    if (refusal) return refusal;
    const conversationId = pieces[0];
    if (!conversationId) {
      if (method === 'GET') return json(store.listConversations());
      if (method === 'POST') {
        const body = await requestJson(request) as Parameters<LocalStore['createConversation']>[0];
        authenticateLocal(request);
        return json(store.createConversation(body));
      }
      return json({ error: 'method_not_allowed' }, 405);
    }
    parseLocal(uuidSchema, conversationId);
    if (pieces.length === 1) {
      if (method === 'GET') return json(store.getConversation(conversationId));
      if (method === 'PATCH') {
        const body = await requestJson(request) as Parameters<LocalStore['patchConversation']>[1];
        authenticateLocal(request);
        return json(store.patchConversation(conversationId, body));
      }
      if (method === 'DELETE') { uploads.deleteConversation(conversationId); return json({ ok: true }); }
      return json({ error: 'method_not_allowed' }, 405);
    }
    if (pieces[1] === 'messages') {
      if (pieces.length === 2) {
        if (method === 'GET') return json(store.listMessages(conversationId));
        if (method === 'POST') {
          const body = await requestJson(request) as Parameters<LocalStore['insertMessage']>[1];
          authenticateLocal(request);
          return json(store.insertMessage(conversationId, body));
        }
        return json({ error: 'method_not_allowed' }, 405);
      }
      if (pieces.length === 3 && method === 'PATCH') {
        const body = await requestJson(request) as Parameters<LocalStore['patchMessage']>[2];
        authenticateLocal(request);
        return json(store.patchMessage(conversationId, pieces[2]!, body));
      }
    }
    if (pieces[1] === 'uploads' && pieces.length === 4) {
      const kind = parseLocal(uploadKindSchema, pieces[2]);
      const objectId = parseLocal(uuidSchema, pieces[3]);
      if (method === 'GET') {
        if (url.searchParams.get('metadata') === '1') return json(uploads.getMetadata(conversationId, kind, objectId));
        const result = uploads.get(conversationId, kind, objectId);
        return new Response(new Uint8Array(result.bytes), { headers: {
          'Content-Type': result.metadata.mime_type,
          'Content-Length': String(result.metadata.size),
          'X-Content-Type-Options': 'nosniff',
          'Cache-Control': 'private, no-store',
          'Content-Disposition': `inline; filename*=UTF-8''${encodeURIComponent(result.metadata.original_name)}`,
        } });
      }
      if (method === 'PUT') {
        let filename: string;
        try { filename = decodeURIComponent(request.headers.get('x-cadam-filename') ?? ''); }
        catch { throw new LocalStoreError(400, 'Invalid filename encoding'); }
        const turnId = request.headers.get('x-cadam-turn-id') ?? undefined;
        if (turnId) parseLocal(uuidSchema, turnId);
        const stepHeader = request.headers.get('x-cadam-turn-step');
        const turnStep = stepHeader === null ? undefined : parseLocal(turnStepSchema, Number(stepHeader));
        const bytes = await requestBytes(request);
        authenticateLocal(request);
        return json(uploads.put(conversationId, kind, objectId, bytes, {
          mimeType: request.headers.get('content-type') ?? '', filename, turnId, turnStep,
        }));
      }
      if (method === 'DELETE') { uploads.remove(conversationId, kind, objectId); return json({ ok: true }); }
      return json({ error: 'method_not_allowed' }, 405);
    }
    if (pieces[1] === 'turns' && pieces.length === 4 && pieces[3] === 'cancel' && method === 'POST') {
      store.cancelTurn(conversationId, parseLocal(uuidSchema, pieces[2]));
      return json({ ok: true });
    }
    return json({ error: 'not_found' }, 404);
  } catch (error) {
    if (error instanceof Response) return error;
    if (error instanceof LocalStoreError) return json({ error: error.message }, error.status);
    return json({ error: 'Local project storage failed. Please retry.' }, 500);
  }
}
