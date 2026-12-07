import { constantEqual, localSessions, safeNext } from './localSessions.ts';
import { localDatabase } from './localDatabase.ts';
import { requiredEnv } from './env.ts';

import type { LocalUser } from '../../shared/localApi.ts';
export function validateLocalConfiguration() {
  const name = requiredEnv('CADAM_USER');
  if (name.includes(':')) throw new Error('CADAM_USER cannot contain a colon');
  requiredEnv('CADAM_PASSWORD');
  requiredEnv('CADAM_API_KEY');
  requiredEnv('CADAM_DEFAULT_MODEL');
  const url = new URL(requiredEnv('CADAM_BASE_URL'));
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
      url.search || url.hash || !url.pathname.replace(/\/$/, '').endsWith('/v1')) {
    throw new Error('CADAM_BASE_URL must be an HTTP(S) /v1 endpoint without credentials or query');
  }
  if (!['true', 'false'].includes(requiredEnv('CADAM_VISION'))) {
    throw new Error('CADAM_VISION must be true or false');
  }
}
export function gateManaged(): boolean { return process.env.CADAM_GATE_MANAGED === 'true'; }
export function validLocalPassword(username: string, password: string): boolean {
  // Evaluate both comparisons regardless of whether the username matches.
  const nameMatches = constantEqual(username, requiredEnv('CADAM_USER'));
  const passwordMatches = constantEqual(password, requiredEnv('CADAM_PASSWORD'));
  return nameMatches && passwordMatches;
}
export function hasLocalCredentials(request: Request): boolean {
  if (!gateManaged()) return localSessions.session(request) !== undefined;
  const header = request.headers.get('authorization') ?? '';
  const encoded = /^Basic ([A-Za-z0-9+/]+={0,2})$/i.exec(header)?.[1];
  const supplied = encoded && encoded.length <= 8192 ? Buffer.from(encoded, 'base64').toString('utf8') : '';
  return constantEqual(supplied, `${requiredEnv('CADAM_USER')}:${requiredEnv('CADAM_PASSWORD')}`);
}
export function unauthorized(): Response {
  return Response.json({ error: 'Authentication required' }, {
    status: 401,
    headers: { ...(gateManaged() ? { 'WWW-Authenticate': 'Basic realm="CADAM"' } : {}), 'Cache-Control': 'no-store' },
  });
}
export function localUser(database = localDatabase()): LocalUser {
  return {
    id: database.ownerId,
    name: requiredEnv('CADAM_USER'),
    gate_managed: gateManaged(),
  };
}
export function authenticateLocal(request: Request): void {
  if (request.signal.aborted || !hasLocalCredentials(request)) throw unauthorized();
}
export function localRequestSignal(request: Request): AbortSignal {
  return gateManaged() ? request.signal : localSessions.requestSignal(request);
}
export function requestRefusal(request: Request): Response | undefined {
  const url = new URL(request.url);
  if (url.pathname !== '/cadam' && !url.pathname.startsWith('/cadam/')) {
    return Response.json({ error: 'Not found' }, { status: 404 });
  }
  if (request.method === 'GET' && url.pathname === '/cadam/api/health') return;
  if (!hasLocalCredentials(request)) {
    const document = request.method === 'GET' &&
      (request.headers.get('sec-fetch-dest') === 'document' ||
       (!request.headers.has('sec-fetch-dest') && request.headers.get('accept')?.includes('text/html')));
    if (!gateManaged() && document && !url.pathname.startsWith('/cadam/api/')) {
      return new Response(null, { status: 303, headers: {
        Location: `/cadam/login?next=${encodeURIComponent(safeNext(url.pathname + url.search))}`,
        'Cache-Control': 'no-store',
      } });
    }
    return unauthorized();
  }
  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method) &&
      request.headers.get('origin') !== url.origin) {
    return Response.json({ error: 'A matching Origin is required' }, { status: 403 });
  }
}
