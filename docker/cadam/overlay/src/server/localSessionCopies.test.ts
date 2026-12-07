import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as sessionModule from './localSessions.ts';

const { LOGIN_COOKIE, LocalSessions, localSessions, SESSION_COOKIE } = sessionModule;

test('separately evaluated server modules share sessions, bootstrap signing, throttling and cancellation ownership', async () => {
  // A distinct query URL intentionally models independently emitted production modules.
  const copy = await import(new URL('./localSessions.ts?independent-server-bundle', import.meta.url).href) as typeof sessionModule;
  assert.notEqual(copy.LocalSessions, LocalSessions, 'The second URL must actually evaluate a distinct module copy');
  assert.equal(copy.localSessions, localSessions, 'Nitro and TanStack must use one complete process-local auth owner');
  const origin = 'http://cadam.lan:3094';
  const token = localSessions.create();
  const request = new Request(`${origin}/cadam/api/parametric-chat`, { headers: { cookie: `${SESSION_COOKIE}=${token}` } });
  assert.ok(copy.localSessions.session(request));
  const csrf = localSessions.bootstrap(origin);
  assert.equal(copy.localSessions.validBootstrap(new Request(`${origin}/cadam/login`, { headers: { cookie: `${LOGIN_COOKIE}=${csrf}` } }), csrf), true);
  const signal = copy.localSessions.requestSignal(request);
  localSessions.logout(request);
  assert.equal(signal.aborted, true);
  assert.equal(copy.localSessions.session(request), undefined);
  for (let attempt = 0; attempt < 8; attempt++) assert.equal((attempt % 2 ? copy.localSessions : localSessions).reserveLogin(), 0);
  assert.ok(copy.localSessions.reserveLogin() > 0);
  assert.ok(localSessions.reserveLogin() > 0);
});
