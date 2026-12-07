import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { hasLocalCredentials, requestRefusal } from './localAuth.ts';
import { localAccessResponse, localLoginRoutes } from './localLoginRoutes.ts';
import { LOGIN_COOKIE, SESSION_COOKIE } from './localSessions.ts';
import { LocalDatabase } from './localDatabase.ts';
import { LocalStore } from './localStore.ts';
import { LocalUploads } from './localUploads.ts';
import { localRoutes } from './localRoutes.ts';

const origin = 'http://cadam.lan:3094';
const basic = `Basic ${Buffer.from('derate:native-test-password').toString('base64')}`;
function cookie(response: Response, name: string): string {
  const header = response.headers.getSetCookie().find(value => value.startsWith(`${name}=`));
  assert.ok(header, `Missing ${name}`);
  return header.split(';')[0]!;
}
function post(path: string, fields: Record<string, string>, cookies: string, extra: Record<string, string> = {}): Request {
  return new Request(`${origin}${path}`, { method: 'POST', headers: {
    origin, cookie: cookies, 'content-type': 'application/x-www-form-urlencoded', ...extra,
  }, body: new URLSearchParams(fields) });
}
test('native page, protected data, real store mutations, CSRF, logout and Basic isolation share one boundary', async (t) => {
  const environment = { CADAM_GATE_MANAGED: 'false', CADAM_USER: 'derate', CADAM_PASSWORD: 'native-test-password' };
  const previous = Object.fromEntries(Object.keys(environment).map(key => [key, process.env[key]]));
  Object.assign(process.env, environment);
  t.after(() => { for (const [key, value] of Object.entries(previous)) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  const deep = '/cadam/conversations/existing?view=model';
  const document = await localAccessResponse(new Request(`${origin}${deep}`, { headers: { accept: 'text/html', authorization: basic } }));
  assert.equal(document?.status, 303);
  assert.equal(document?.headers.get('location'), `/cadam/login?next=${encodeURIComponent(deep)}`);
  assert.equal(document?.headers.get('www-authenticate'), null);
  for (const path of ['/cadam/assets/app.js', '/cadam/libraries/BOSL.zip', '/cadam/api/models', '/cadam/api/session', '/cadam/api/source', '/cadam/api/conversations', '/cadam/api/conversations/owned/uploads/mesh/private']) {
    const denied = await localAccessResponse(new Request(`${origin}${path}`, { headers: { authorization: basic, cookie: 'session=admin; derate_session=admin' } }));
    assert.equal(denied?.status, 401, path);
    assert.equal(denied?.headers.get('www-authenticate'), null, path);
  }
  assert.equal(await localAccessResponse(new Request(`${origin}/cadam/api/health`)), undefined);
  const login = (await localAccessResponse(new Request(`${origin}/cadam/login?next=${encodeURIComponent(deep)}`)))!;
  assert.equal(login.status, 200);
  const html = await login.text();
  assert.match(html, /CADAM/);
  assert.match(html, /Unsecured connection/);
  assert.doesNotMatch(html, /native-test-password|localStorage|https?:\/\//);
  assert.equal(login.headers.get('cache-control'), 'no-store');
  assert.match(login.headers.get('content-security-policy')!, /frame-ancestors 'none'/);
  assert.equal(login.headers.get('x-frame-options'), 'DENY');
  const bootstrap = cookie(login, LOGIN_COOKIE);
  const csrf = bootstrap.slice(LOGIN_COOKIE.length + 1);
  const fields = { username: 'derate', password: 'native-test-password', csrf, next: deep };
  assert.equal((await localAccessResponse(post('/cadam/login', fields, '')))?.status, 403);
  assert.equal((await localAccessResponse(post('/cadam/login', { ...fields, csrf: 'forged' }, bootstrap)))?.status, 403);
  for (const hostile of ['', 'null', 'https://foreign.example', 'http://cadam.lan:8088']) {
    assert.equal((await localAccessResponse(post('/cadam/login', fields, bootstrap, { origin: hostile, 'x-forwarded-host': 'cadam.lan:3094' })))?.status, 403);
  }
  const wrong = (await localAccessResponse(post('/cadam/login', { ...fields, password: 'wrong' }, bootstrap)))!;
  assert.equal(wrong.status, 401);
  assert.equal(wrong.headers.get('www-authenticate'), null);
  const oversized = post('/cadam/login', { ...fields, password: 'x'.repeat(9000) }, bootstrap);
  assert.equal((await localAccessResponse(oversized))?.status, 413);
  const authenticated = (await localAccessResponse(post('/cadam/login', fields, bootstrap)))!;
  assert.equal(authenticated.status, 303);
  assert.equal(authenticated.headers.get('location'), deep);
  const sessionCookie = cookie(authenticated, SESSION_COOKIE);
  assert.match(sessionCookie, /^cadam_session=[A-Za-z0-9_-]{43}$/);
  assert.match(authenticated.headers.getSetCookie()[0]!, /Path=\/cadam; HttpOnly; SameSite=Strict/);
  const sessionReq = new Request(`${origin}/cadam/api/session`, { headers: { cookie: sessionCookie } });
  assert.equal(hasLocalCredentials(sessionReq), true);
  assert.equal(requestRefusal(sessionReq), undefined);
  const account = (await localAccessResponse(new Request(`${origin}/cadam/account`, { headers: { cookie: sessionCookie } })))!;
  assert.equal(account.status, 200);
  const accountHtml = await account.text();
  const logoutCsrf = /name="csrf" value="([^"]+)"/.exec(accountHtml)?.[1];
  assert.ok(logoutCsrf, 'Account must provide the session-bound logout CSRF');
  const directory = mkdtempSync(join(tmpdir(), 'cadam-native-boundary-'));
  const database = new LocalDatabase(directory);
  t.after(() => { database.close(); rmSync(directory, { recursive: true, force: true }); });
  const store = new LocalStore(database);
  const uploads = new LocalUploads(store, false);
  const id = randomUUID();
  const mutation = (requestOrigin = origin) => new Request(`${origin}/cadam/api/conversations`, { method: 'POST', headers: { origin: requestOrigin, cookie: sessionCookie, 'content-type': 'application/json' }, body: JSON.stringify({ id, title: 'Preserved native project' }) });
  assert.equal((await localRoutes(mutation('https://foreign.example'), store, uploads))?.status, 403);
  assert.equal((await localRoutes(mutation(), store, uploads))?.status, 200);
  assert.equal(store.getConversation(id).title, 'Preserved native project');
  assert.equal((await localAccessResponse(post('/cadam/logout', { csrf: 'forged' }, sessionCookie)))?.status, 403);
  assert.equal((await localAccessResponse(new Request(`${origin}/cadam/logout`, { headers: { cookie: sessionCookie } })))?.status, 405);
  const logout = (await localAccessResponse(post('/cadam/logout', { csrf: logoutCsrf }, sessionCookie)))!;
  assert.equal(logout.status, 303);
  assert.match(logout.headers.getSetCookie()[0]!, /Max-Age=0/);
  assert.equal(requestRefusal(sessionReq)?.status, 401);
  assert.equal(hasLocalCredentials(new Request(`${origin}/cadam/`, { headers: { authorization: basic, cookie: sessionCookie } })), false);
  assert.equal(store.getConversation(id).title, 'Preserved native project');
  process.env.CADAM_GATE_MANAGED = 'true';
  assert.equal(await localLoginRoutes(new Request(`${origin}/cadam/login`)), undefined);
  assert.equal(hasLocalCredentials(new Request(`${origin}/cadam/`, { headers: { authorization: basic } })), true);
  assert.equal(hasLocalCredentials(sessionReq), false);
  process.env.CADAM_GATE_MANAGED = 'false';
  let limited: Response | undefined;
  for (let index = 0; index < 8; index++) limited = await localAccessResponse(post('/cadam/login', { ...fields, password: 'wrong' }, bootstrap, { 'x-forwarded-for': `192.0.2.${index}` }));
  assert.equal(limited?.status, 429);
  assert.ok(Number(limited?.headers.get('retry-after')) > 0);
});
