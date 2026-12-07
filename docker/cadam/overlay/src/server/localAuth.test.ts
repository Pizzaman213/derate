import { test, before } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { hasLocalCredentials, localUser, requestRefusal, validateLocalConfiguration } from './localAuth.ts';
import { LocalDatabase } from './localDatabase.ts';

before(() => Object.assign(process.env, {
  CADAM_GATE_MANAGED: 'true', CADAM_USER: 'derate', CADAM_PASSWORD: 'private-test-password',
  CADAM_BASE_URL: 'http://127.0.0.1:18290/v1', CADAM_API_KEY: 'test-key',
  CADAM_DEFAULT_MODEL: 'provider/exact/model', CADAM_VISION: 'false',
}));
const headers = () => ({ Authorization: `Basic ${Buffer.from('derate:private-test-password').toString('base64')}` });

test('Basic authentication rejects missing, wrong and bearer credentials', () => {
  for (const authorization of ['', 'Bearer test-key', `Basic ${Buffer.from('derate:wrong').toString('base64')}`, 'Basic !!!!']) {
    const req = new Request('http://cadam.lan:3094/cadam/', { headers: { authorization } });
    assert.equal(hasLocalCredentials(req), false);
    const response = requestRefusal(req)!;
    assert.equal(response.status, 401);
    assert.equal(response.headers.get('WWW-Authenticate'), 'Basic realm="CADAM"');
  }
  assert.equal(hasLocalCredentials(new Request('http://cadam.lan:3094/cadam/', { headers: headers() })), true);
});
test('only exact GET health is anonymous; valid credentials do not authorize outside paths', () => {
  assert.equal(requestRefusal(new Request('http://cadam.lan:3094/cadam/api/health')), undefined);
  for (const path of ['/cadam/', '/cadam/api/session', '/cadam/api/source', '/cadam/api/conversations', '/cadam/api/conversations/a/uploads/mesh/b']) {
    assert.equal(requestRefusal(new Request(`http://cadam.lan:3094${path}`))?.status, 401);
  }
  assert.equal(requestRefusal(new Request('http://cadam.lan:3094/outside', { headers: headers() }))?.status, 404);
  assert.equal(requestRefusal(new Request('http://cadam.lan:3094/cadam/api/health', { method: 'POST', headers: headers() }))?.status, 403);
});
test('mutations require actual same Origin, not forwarded headers or cookie authentication', () => {
  for (const origin of ['', 'https://other.example', 'http://cadam.lan:8088']) {
    const req = new Request('http://cadam.lan:3094/cadam/api/conversations', {
      method: 'POST', headers: { ...headers(), origin, 'x-forwarded-host': 'other.example' },
    });
    assert.equal(requestRefusal(req)?.status, 403);
  }
  assert.equal(requestRefusal(new Request('http://cadam.lan:3094/cadam/api/conversations', {
    method: 'POST', headers: { ...headers(), origin: 'http://cadam.lan:3094' },
  })), undefined);
  assert.equal(requestRefusal(new Request('http://cadam.lan:3094/cadam/', { headers: { cookie: 'session=anything' } }))?.status, 401);
});
test('startup configuration has no password or provider fallback', () => {
  validateLocalConfiguration();
  for (const key of ['CADAM_USER', 'CADAM_PASSWORD', 'CADAM_BASE_URL', 'CADAM_API_KEY', 'CADAM_DEFAULT_MODEL', 'CADAM_VISION']) {
    const previous = process.env[key];
    delete process.env[key];
    assert.throws(validateLocalConfiguration, new RegExp(key));
    process.env[key] = previous;
  }
});
test('current-user payload enables managed account only for exact server flag', () => {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-gate-user-'));
  const database = new LocalDatabase(directory);
  const previous = process.env.CADAM_GATE_MANAGED;
  try {
    for (const flag of [undefined, '', 'false', 'TRUE', '1', 'true']) {
      if (flag === undefined) delete process.env.CADAM_GATE_MANAGED;
      else process.env.CADAM_GATE_MANAGED = flag;
      assert.deepEqual(localUser(database), {
        id: database.ownerId, name: 'derate', gate_managed: flag === 'true',
      });
      // A managed account is still Basic-authenticated upstream, with exact Origin.
      const forged = new Request('http://cadam.apps.example/cadam/api/session', {
        headers: { Host: 'cadam.apps.example', 'X-Forwarded-Host': 'cadam.apps.example' },
      });
      assert.equal(requestRefusal(forged)?.status, 401);
      if (flag === 'true') assert.equal(requestRefusal(new Request('http://cadam.lan:3094/cadam/api/conversations', {
        method: 'POST', headers: { ...headers(), origin: 'https://cadam.apps.example' },
      }))?.status, 403);
      else assert.equal(hasLocalCredentials(new Request('http://cadam.lan:3094/cadam/', { headers: headers() })), false);
    }
  } finally {
    if (previous === undefined) delete process.env.CADAM_GATE_MANAGED;
    else process.env.CADAM_GATE_MANAGED = previous;
    database.close();
    rmSync(directory, { recursive: true, force: true });
  }
});
test('owner survives reopen; corrupt database fails rather than resetting work', () => {
  const directory = mkdtempSync(join(tmpdir(), 'cadam-owner-'));
  try {
    const first = new LocalDatabase(directory);
    const id = first.ownerId;
    first.close();
    const reopened = new LocalDatabase(directory);
    assert.equal(reopened.ownerId, id);
    reopened.close();
    writeFileSync(join(directory, 'cadam.sqlite'), 'not a database');
    assert.throws(() => new LocalDatabase(directory));
  } finally { rmSync(directory, { recursive: true, force: true }); }
});
