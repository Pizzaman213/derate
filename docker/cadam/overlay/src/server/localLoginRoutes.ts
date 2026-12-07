import { gateManaged, requestRefusal, validLocalPassword } from './localAuth.ts';
import { accountPage, loginPage } from './localLoginPage.ts';
import { authCookie, constantEqual, LOGIN_COOKIE, localSessions, safeNext, SESSION_COOKIE, SESSION_MAX_MS } from './localSessions.ts';
import { readRequestBytes, RequestBodyError } from './localRequestBody.ts';
import { bindLocalResponse } from './localResponse.ts';

const FORM_BYTES = 8192;
async function loginForm(request: Request): Promise<URLSearchParams> {
  if (request.headers.get('content-type')?.split(';')[0]?.trim() !== 'application/x-www-form-urlencoded') {
    throw new Response('Expected a login form', { status: 415 });
  }
  try {
    const bytes = await readRequestBytes(request, FORM_BYTES, { timeoutMs: 10_000 });
    return new URLSearchParams(bytes.toString('utf8'));
  } catch (error) {
    if (!(error instanceof RequestBodyError)) throw error;
    throw new Response(error.kind === 'too-large' ? 'Login form is too large' : error.kind === 'timeout' ? 'Login form timed out' : 'Login form interrupted', {
      status: error.kind === 'too-large' ? 413 : error.kind === 'timeout' ? 408 : 400,
    });
  }
}
function redirect(location: string): Response {
  return new Response(null, { status: 303, headers: { Location: location } });
}
function protectedResponse(response: Response): Response {
  response.headers.set('Cache-Control', 'no-store');
  if (!response.headers.has('Content-Security-Policy')) response.headers.set('Content-Security-Policy', "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'");
  response.headers.set('X-Frame-Options', 'DENY');
  response.headers.set('X-Content-Type-Options', 'nosniff');
  response.headers.set('Referrer-Policy', 'same-origin');
  return response;
}
function showLogin(request: Request, next: string, error?: string, retryAfter?: number): Response {
  const csrf = localSessions.bootstrap(new URL(request.url).origin);
  const response = loginPage({ csrf, next, insecure: new URL(request.url).protocol !== 'https:', error, retryAfter });
  response.headers.append('Set-Cookie', authCookie(request, LOGIN_COOKIE, csrf, 600));
  return response;
}
/** Runs before the normal refusal/dispatch; only these explicit native routes are public. */
export async function localLoginRoutes(request: Request): Promise<Response | undefined> {
  if (gateManaged()) return undefined;
  const url = new URL(request.url);
  if (!['/cadam/login', '/cadam/account', '/cadam/logout'].includes(url.pathname)) return undefined;
  let response: Response;
  if (request.method === 'GET' && url.pathname === '/cadam/login') {
    const next = safeNext(url.searchParams.get('next'));
    response = localSessions.session(request) ? redirect(next) : showLogin(request, next);
  } else if (request.method === 'GET' && url.pathname === '/cadam/account') {
    const session = localSessions.session(request);
    response = session ? bindLocalResponse(request, accountPage({ csrf: session.csrf, insecure: url.protocol !== 'https:', user: process.env.CADAM_USER! })) : redirect('/cadam/login?next=%2Fcadam%2F');
  } else if (request.method === 'POST' && ['/cadam/login', '/cadam/logout'].includes(url.pathname)) {
    if (request.headers.get('origin') !== url.origin) return protectedResponse(new Response('A matching Origin is required', { status: 403 }));
    try {
      const form = await loginForm(request);
      if ([...form.keys()].some(key => form.getAll(key).length !== 1)) return protectedResponse(new Response('Duplicate form fields', { status: 400 }));
      const csrf = form.get('csrf') ?? '';
      if (url.pathname === '/cadam/logout') {
        const session = localSessions.session(request);
        if (!session || !constantEqual(csrf, session.csrf)) return protectedResponse(new Response('Invalid sign-out request', { status: 403 }));
        localSessions.logout(request);
        response = redirect('/cadam/login');
        response.headers.append('Set-Cookie', authCookie(request, SESSION_COOKIE, '', 0));
        response.headers.append('Set-Cookie', authCookie(request, LOGIN_COOKIE, '', 0));
      } else {
        if (!localSessions.validBootstrap(request, csrf)) return protectedResponse(new Response('Login form expired. Reload the login page.', { status: 403 }));
        const next = safeNext(form.get('next'));
        const retryAfter = localSessions.reserveLogin();
        if (retryAfter) response = showLogin(request, next, 'Too many sign-in attempts. Please wait and try again.', retryAfter);
        else if (!validLocalPassword(form.get('username') ?? '', form.get('password') ?? '')) response = showLogin(request, next, 'Incorrect username or password.');
        else {
          localSessions.logout(request);
          const token = localSessions.create();
          response = redirect(next);
          response.headers.append('Set-Cookie', authCookie(request, SESSION_COOKIE, token, SESSION_MAX_MS / 1000));
          response.headers.append('Set-Cookie', authCookie(request, LOGIN_COOKIE, '', 0));
        }
      }
    } catch (error) {
      if (!(error instanceof Response)) throw error;
      response = error;
    }
  } else response = new Response('Method not allowed', { status: 405, headers: { Allow: url.pathname === '/cadam/account' ? 'GET' : url.pathname === '/cadam/logout' ? 'POST' : 'GET, POST' } });
  return protectedResponse(response);
}
/** Same boundary used by Nitro and directly exercised by the route consumers. */
export async function localAccessResponse(request: Request): Promise<Response | undefined> {
  return await localLoginRoutes(request) ?? requestRefusal(request);
}
