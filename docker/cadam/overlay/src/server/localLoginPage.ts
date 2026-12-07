import { createHash } from 'node:crypto';
import { INSECURE_HTTP_WARNING } from '../../shared/localLoginPolicy.ts';
import { themeTokensCss } from './localThemeTokens.ts';

export { INSECURE_HTTP_WARNING } from '../../shared/localLoginPolicy.ts';

// The pack supplies the palette and automatic system-theme media queries.
const styles = themeTokensCss + `
:root{color-scheme:light dark}
*{box-sizing:border-box}body{margin:0;background:var(--panel);color:var(--ink);font:var(--size-body)/1.6 var(--font-sans)}
main{width:min(100%,32rem);margin:clamp(var(--space-24),8vh,var(--space-96)) auto;padding:var(--space-24)}
.brand{font-size:var(--size-wordmark);font-weight:500;letter-spacing:var(--tracking-tight);border-bottom:1px solid var(--rule);padding-bottom:var(--space-12)}
.brand span{font-size:var(--size-label);font-weight:400;color:var(--ink-muted);margin-left:var(--space-12)}
h1{font-size:var(--size-h1);line-height:1.25;margin:var(--space-24) 0 var(--space-12)}p{margin:var(--space-12) 0;overflow-wrap:anywhere}
h1,strong{font-weight:500}
.muted{color:var(--ink-muted)}.notice{padding:var(--space-12);border:var(--focus-ring-width) solid currentColor;border-radius:var(--radius)}
.warning{color:var(--warn);background:var(--panel-raised)}.error{color:var(--fault)}
form{display:grid;gap:var(--space-12);margin:var(--space-24) 0}label{display:grid;gap:var(--space-6);font-size:var(--size-label);font-weight:500}
input,button,.button{font:inherit;min-height:var(--space-48)}
input{width:100%;padding:var(--space-8) var(--input-pad-x);background:var(--input-bg);color:var(--input-fg);border:1px solid var(--input-border);border-radius:var(--input-radius)}
button,.button{padding:var(--button-pad-y) var(--button-pad-x);border:1px solid var(--button-border);border-radius:var(--button-radius);background:var(--button-bg);color:var(--button-fg);cursor:pointer;text-align:center;text-decoration:none}
button:hover,.button:hover{background:var(--button-hover-bg)}button:active,.button:active{background:var(--button-pressed-bg)}
a{color:inherit;text-underline-offset:var(--space-4)}a:focus-visible,input:focus-visible,button:focus-visible{outline:var(--focus-ring-width) solid var(--focus-ring);outline-offset:var(--space-3)}
.actions{display:grid;gap:var(--space-12)}footer{border-top:1px solid var(--rule);padding-top:var(--space-12);font-size:var(--size-label);color:var(--ink-muted)}
`;
const styleHash = createHash('sha256').update(styles).digest('base64');

function escape(value: string): string {
  return value.replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]!);
}

function page(title: string, content: string, insecure: boolean, status = 200, retryAfter?: number): Response {
  const headers = new Headers({
    'Content-Type': 'text/html; charset=utf-8',
    'Cache-Control': 'no-store',
    'Content-Security-Policy': `default-src 'none'; style-src 'sha256-${styleHash}'; script-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`,
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'same-origin',
  });
  if (retryAfter) headers.set('Retry-After', String(retryAfter));
  return new Response(`<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${escape(title)} · derate</title><style>${styles}</style></head><body><main><header class="brand">derate<span>Private app workspace</span></header><h1>${escape(title)}</h1>${insecure ? `<aside class="notice warning" role="note" aria-label="Connection security">${escape(INSECURE_HTTP_WARNING)}</aside>` : ''}${content}<footer>This login is for CADAM only, not your derate administrator account.</footer></main></body></html>`, { status, headers });
}

export function loginPage(options: {
  csrf: string; next: string; insecure: boolean; error?: string; retryAfter?: number;
}): Response {
  const { csrf, next, insecure, error } = options;
  const retryAfter = Number.isFinite(options.retryAfter) && options.retryAfter! > 0
    ? Math.ceil(options.retryAfter!) : undefined;
  const feedback = error || retryAfter
    ? `<div class="notice error" role="alert" id="login-error">${error ? `<p>${escape(error)}</p>` : ''}${retryAfter ? `<p>Wait ${retryAfter} seconds before trying again.</p>` : ''}</div>` : '';
  return page('Sign in to CADAM', `
<p class="muted">Use this app’s configured username and password to open your private projects.</p>
${feedback}
<form method="post" action="/cadam/login">
<input type="hidden" name="csrf" value="${escape(csrf)}">
<input type="hidden" name="next" value="${escape(next)}">
<label for="username">Username<input id="username" name="username" type="text" required autocomplete="username" autocapitalize="none" spellcheck="false"${feedback ? ' aria-invalid="true" aria-describedby="login-error"' : ' autofocus'}></label>
<label for="password">Password<input id="password" name="password" type="password" required autocomplete="current-password"${feedback ? ' aria-invalid="true" aria-describedby="login-error" autofocus' : ''}></label>
<button type="submit">Sign in</button>
</form>
<p class="muted">Signing in does not change your projects, selected model or API key. Ask the app operator if you need your login reset.</p>`, insecure, retryAfter ? 429 : error ? 401 : 200, retryAfter);
}

export function accountPage(options: { csrf: string; insecure: boolean; user: string }): Response {
  return page('CADAM account', `
<p>Signed in as <strong>${escape(options.user)}</strong>.</p>
<p class="muted">Signing out ends this browser’s CADAM session. Your projects, configured credentials, model and API key stay unchanged.</p>
<div class="actions"><a class="button" href="/cadam/">Open CADAM</a></div>
<form method="post" action="/cadam/logout" autocomplete="off">
<input type="hidden" name="csrf" value="${escape(options.csrf)}">
<button type="submit">Sign out of CADAM</button>
</form>`, options.insecure);
}
