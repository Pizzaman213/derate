import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { loginPage, accountPage } from './localLoginPage.ts';
import { INSECURE_HTTP_WARNING } from '../../shared/localLoginPolicy.ts';

function assertPrivatePage(response: Response, html: string): void {
  assert.equal(response.headers.get('Cache-Control'), 'no-store');
  assert.equal(response.headers.get('X-Frame-Options'), 'DENY');
  assert.equal(response.headers.get('WWW-Authenticate'), null);
  const style = html.match(/<style>([\s\S]*?)<\/style>/)![1];
  const hash = createHash('sha256').update(style).digest('base64');
  const policy = response.headers.get('Content-Security-Policy')!;
  for (const directive of ["default-src 'none'", "script-src 'none'", "form-action 'self'", "base-uri 'none'", "frame-ancestors 'none'", `style-src 'sha256-${hash}'`]) {
    assert.ok(policy.includes(directive));
  }
  assert.ok(!policy.includes('unsafe-inline'));
  assert.doesNotMatch(html, /<script|<link|<img|\son\w+=|localStorage|sessionStorage/i);
  assert.doesNotMatch(html, /(?:src|href|action)="https?:/);
}

test('login is a script-free POST form with labelled fields and CSRF/return path', async () => {
  const response = loginPage({ csrf: 'bootstrap-token', next: '/cadam/editor/project?view=side#model', insecure: true });
  const html = await response.text();
  assert.equal(response.status, 200);
  assertPrivatePage(response, html);
  assert.match(html, /type="hidden" name="csrf" value="bootstrap-token"/);
  assert.match(html, /type="hidden" name="next" value="\/cadam\/editor\/project\?view=side#model"/);
  for (const field of ['username', 'password']) {
    assert.match(html, new RegExp(`<label for="${field}">`));
  }
  assert.doesNotMatch(html, /name="(?:username|password)"[^>]*\svalue=/);
  assert.ok(html.indexOf(INSECURE_HTTP_WARNING) < html.indexOf('<form'));
  const secureHtml = await loginPage({ csrf: 'x', next: '/cadam/', insecure: false }).text();
  assert.ok(!secureHtml.includes(INSECURE_HTTP_WARNING));
});

test('untrusted text and hidden values cannot introduce markup or attributes', async () => {
  const attack = '\"><script>alert(1)</script><input name="password" value="stolen">&\'';
  const response = loginPage({ csrf: attack, next: attack, error: attack, insecure: false });
  const html = await response.text();
  assert.equal(response.status, 401);
  assertPrivatePage(response, html);
  assert.match(html, /&quot;&gt;&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(html, /&amp;&#39;/);
  assert.match(html, /role="alert" id="login-error"/);
  assert.match(html, /aria-describedby="login-error"/);
  const account = await accountPage({ csrf: attack, user: attack, insecure: false }).text();
  assert.doesNotMatch(account, /<script|value="stolen"/);
});

test('throttled form is retryable without script, with a numeric Retry-After header', async () => {
  const response = loginPage({ csrf: 'new-token', next: '/cadam/', insecure: true, error: 'Try later', retryAfter: 2.2 });
  const html = await response.text();
  assert.equal(response.status, 429);
  assert.equal(response.headers.get('Retry-After'), '3');
  assert.match(html, /Wait 3 seconds/);
  assert.doesNotMatch(html, /\sdisabled(?:\s|>|=)/);
  assertPrivatePage(response, html);
  for (const retryAfter of [0, -1, NaN, Infinity]) {
    const invalid = loginPage({ csrf: 'x', next: '/cadam/', insecure: false, retryAfter });
    assert.equal(invalid.status, 200);
    assert.equal(invalid.headers.get('Retry-After'), null);
  }
});

test('account uses same-app navigation and a CSRF-protected POST logout', async () => {
  const response = accountPage({ csrf: 'session-csrf', user: 'private-user', insecure: true });
  const html = await response.text();
  assertPrivatePage(response, html);
  assert.match(html, /href="\/cadam\/"/);
  assert.match(html, /type="hidden" name="csrf" value="session-csrf"/);
  assert.doesNotMatch(html, /href="\/cadam\/logout|\/api\/auth|\/_derate\/|type="password"/);
  assert.ok(html.includes(INSECURE_HTTP_WARNING));
});
