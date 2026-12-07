import { defineMiddleware } from 'nitro';
import { readFile } from 'node:fs/promises';
import { localRequestSignal, localUser } from './localAuth.ts';
import { localAccessResponse } from './localLoginRoutes.ts';
import { localDatabase } from './localDatabase.ts';
import { ownedStaticAsset } from './localStatic.ts';
import { localRoutes } from './localRoutes.ts';
import { getDerateCatalog } from './derateModels.ts';
import { bindLocalResponse } from './localResponse.ts';

export default defineMiddleware(async (event, next) => {
  const refusal = await localAccessResponse(event.req);
  if (refusal) return refusal;
  const path = new URL(event.req.url).pathname;
  if (path === '/cadam/api/health' && event.req.method === 'GET') {
    localDatabase();
    return Response.json({ ok: true }, { headers: { 'Cache-Control': 'no-store' } });
  }
  const dispatch = async () => {
    if (path === '/cadam/api/session' && event.req.method === 'GET') {
      return Response.json({ user: localUser() }, { headers: { 'Cache-Control': 'no-store' } });
    }
    if (path === '/cadam/api/models') {
      if (event.req.method !== 'GET') return Response.json({ error: 'Method not allowed' }, { status: 405 });
      try {
        return Response.json(await getDerateCatalog(localRequestSignal(event.req)), { headers: { 'Cache-Control': 'no-store' } });
      } catch (error) {
        return Response.json({ error: error instanceof Error ? error.message : 'Model discovery failed. Retry.' }, { status: 502 });
      }
    }
    if (path === '/cadam/api/source' && event.req.method === 'GET') {
      const archive = await readFile('/source-offer/cadam-standalone-0.1.0.tar.gz');
      return new Response(archive, { headers: {
        'Content-Type': 'application/gzip',
        'Content-Disposition': 'attachment; filename="cadam-standalone-0.1.0.tar.gz"',
        'Cache-Control': 'no-store',
      } });
    }
    const response = await localRoutes(event.req) ?? await ownedStaticAsset(event.req) ?? await next();
    if (!(response instanceof Response)) return response;
    const headers = new Headers(response.headers);
    headers.set('Content-Security-Policy', "img-src 'self' data: blob:; media-src 'none'");
    return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
  };
  const response = await dispatch();
  return response instanceof Response ? bindLocalResponse(event.req, response) : response;
});
