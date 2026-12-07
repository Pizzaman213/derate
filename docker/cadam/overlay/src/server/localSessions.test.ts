import { test } from 'node:test';
import assert from 'node:assert/strict';
import { authCookie, LOGIN_COOKIE, LocalSessions, safeNext, SESSION_COOKIE, SESSION_IDLE_MS, SESSION_MAX_MS } from './localSessions.ts';

const origin = 'http://cadam.lan:3094';
const request = (cookie = '') => new Request(`${origin}/cadam/`, { headers: { cookie } });
test('opaque sessions expire by idle and absolute limits, revoke on logout, credentials change and restart', () => {
  let now = 1_800_000_000_000;
  const sessions = new LocalSessions(() => now);
  const token = sessions.create();
  const req = request(`${SESSION_COOKIE}=${token}`);
  assert.ok(sessions.session(req));
  assert.equal(sessions.session(request(`${SESSION_COOKIE}=${token}; ${SESSION_COOKIE}=forged`)), undefined);
  assert.equal(sessions.session(request('session=admin-token; derate_session=admin-token')), undefined);
  assert.equal(new LocalSessions(() => now).session(req), undefined);
  now += SESSION_IDLE_MS;
  assert.equal(sessions.session(req), undefined);
  const absolute = request(`${SESSION_COOKIE}=${sessions.create()}`);
  for (let hours = 0; hours < 23; hours++) { now += 60 * 60 * 1000; assert.ok(sessions.session(absolute)); }
  now += 60 * 60 * 1000;
  assert.equal(sessions.session(absolute), undefined);
  assert.equal(SESSION_MAX_MS, 24 * 60 * 60 * 1000);
  const revoked = request(`${SESSION_COOKIE}=${sessions.create()}`);
  sessions.logout(revoked);
  assert.equal(sessions.session(revoked), undefined);
  const changed = request(`${SESSION_COOKIE}=${sessions.create()}`);
  const previous = process.env.CADAM_PASSWORD;
  process.env.CADAM_PASSWORD = 'changed-test-password';
  assert.equal(sessions.session(changed), undefined);
  if (previous === undefined) delete process.env.CADAM_PASSWORD; else process.env.CADAM_PASSWORD = previous;
});
test('bootstrap requires signature, original origin, cookie match and ten-minute expiry', () => {
  let now = 1_800_000_000_000;
  const sessions = new LocalSessions(() => now);
  const token = sessions.bootstrap(origin);
  const req = request(`${LOGIN_COOKIE}=${token}`);
  assert.equal(sessions.validBootstrap(req, token), true);
  assert.equal(sessions.validBootstrap(request(), token), false);
  assert.equal(sessions.validBootstrap(req, token.replace(/.$/, token.endsWith('x') ? 'y' : 'x')), false);
  assert.equal(sessions.validBootstrap(new Request('https://cadam.lan:3094/cadam/', { headers: { cookie: `${LOGIN_COOKIE}=${token}` } }), token), false);
  assert.equal(new LocalSessions(() => now).validBootstrap(req, token), false);
  now += 600_000;
  assert.equal(sessions.validBootstrap(req, token), false);
});
test('global login admission is bounded and cannot be keyed by attacker forwarding headers', () => {
  let now = 1_800_000_000_000;
  const sessions = new LocalSessions(() => now);
  for (let attempt = 0; attempt < 8; attempt++) assert.equal(sessions.reserveLogin(), 0);
  for (let attempt = 0; attempt < 100; attempt++) assert.equal(sessions.reserveLogin(), 60);
  now += 60_000;
  assert.equal(sessions.reserveLogin(), 0);
});
test('session count is bounded and cookies are app-scoped, HttpOnly, strict and Secure only on real HTTPS', () => {
  const sessions = new LocalSessions();
  const first = request(`${SESSION_COOKIE}=${sessions.create()}`);
  for (let index = 0; index < 256; index++) sessions.create();
  assert.equal(sessions.session(first), undefined);
  const plain = authCookie(new Request(`${origin}/cadam/login`, { headers: { 'x-forwarded-proto': 'https' } }), SESSION_COOKIE, 'opaque', 60);
  assert.match(plain, /Path=\/cadam; HttpOnly; SameSite=Strict; Max-Age=60$/);
  assert.doesNotMatch(plain, /Secure|Domain=/);
  assert.match(authCookie(new Request('https://cadam.lan/cadam/login'), SESSION_COOKIE, 'opaque', 60), /; Secure$/);
});
test('next retains local deep links and refuses external, encoded, auth-loop and malformed redirect targets', () => {
  assert.equal(safeNext('/cadam/conversations/abc?view=model#part'), '/cadam/conversations/abc?view=model#part');
  for (const next of ['//[', '//user@:bad', 'http://[']) assert.equal(safeNext(next), '/cadam/', next);
  for (const next of ['https://evil.example', '//evil.example/cadam/', '/cadam.evil/', '/outside', '/cadam/../outside', '/cadam/\\evil', '/cadam/%5cevil', '/cadam/%0aevil', '/cadam/%252foutside', '/cadam/login', '/cadam/%6cogin', '/cadam/account?next=foo', '/cadam/logout', '/cadam/%', '/cadam/\n']) assert.equal(safeNext(next), '/cadam/', next);
});
test('logout and timer-driven idle expiry cancel admitted request signals without a later authentication call', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 1_800_000_000_000 });
  const sessions = new LocalSessions();
  const loggedOut = request(`${SESSION_COOKIE}=${sessions.create()}`);
  const firstSignal = sessions.requestSignal(loggedOut);
  assert.equal(firstSignal.aborted, false);
  sessions.logout(loggedOut);
  assert.equal(firstSignal.aborted, true);
  const expired = request(`${SESSION_COOKIE}=${sessions.create()}`);
  const secondSignal = sessions.requestSignal(expired);
  t.mock.timers.tick(SESSION_IDLE_MS);
  assert.equal(secondSignal.aborted, true);
  assert.equal(sessions.session(expired), undefined);
});
