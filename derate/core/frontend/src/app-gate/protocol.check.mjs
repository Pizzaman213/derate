// Hermetic decisions at the app boundary: rejected redirect/state envelopes,
// session-dependent navigation and refusal presentation. No source/wiring assertions.
import { load, report } from '../check/harness.mjs'

const P = await load(import.meta.url, './protocol.ts')
const { check, done } = report()
const throws = (fn) => {
  try { fn(); return false } catch { return true }
}

const hint = '/project/one?panel=geometry&view=solid#part'
const search = `?next=${encodeURIComponent(hint)}&unrelated=discard&reason=expired`
for (const route of ['state', 'login', 'account', 'logout']) {
  const path = new URL(P.gateUrl(route, search), 'https://cadam.apps.example')
  check(path.pathname === `/_derate/${route}` && path.searchParams.get('next') === hint,
    `${route} preserves the deep-link hint without interpreting it`)
  check([...path.searchParams.keys()].join() === 'next', `${route} drops unrelated query state`)
}
check(P.gateUrl('login', '') === '/_derate/login', 'no hint does not invent a client default')
check(new URL(P.gateUrl('login', search, true), 'https://cadam.apps.example').searchParams.get('reason') === 'expired',
  'ended-session navigation explicitly explains why sign-in returned')

for (const next of ['/', hint, '/%E2%9C%93', '/projects?q=one']) {
  check(P.destination(next) === next, `server-approved local destination stays exact: ${next}`)
}
for (const next of [null, false, {}, '', 'https://other.example', '//other.example', '/\\other.example',
  '/\nother.example', '/_derate', '/_derate/account', '/project/../_derate/login', '/%5Fderate/account', '/%zz']) {
  check(throws(() => P.destination(next)), `unsafe or reserved destination refuses: ${JSON.stringify(next)}`)
}

const state = { title: 'CADAM', authenticated: false, csrf: 'bootstrap-memory-only', next: hint }
check(P.gateState(state).next === hint, 'state retains the server-selected deep link')
const warning = 'Server-owned test connection warning.'
const httpState = { ...state, transport: 'http', warning }
check(P.gateState(httpState, 'http:').warning === warning, 'explicit HTTP retains the server warning verbatim')
check(P.gateState(state).transport === 'https', 'legacy state retains HTTPS compatibility')
for (const row of [state, { ...httpState, transport: 'https' }, { ...httpState, transport: 'ftp' },
  { ...httpState, warning: null }, { ...httpState, warning: ' ' }]) {
  check(throws(() => P.gateState(row, 'http:')), 'HTTP login requires explicit transport and a visible server warning')
}
check(throws(() => P.gateState(httpState, 'https:')), 'state transport must match the actual page')
for (const patch of [{ title: '' }, { authenticated: undefined }, { authenticated: 'false' }, { csrf: '' }, { csrf: false }, { next: '//other.example' }]) {
  check(throws(() => P.gateState({ ...state, ...patch })), `invalid state fails closed: ${JSON.stringify(patch)}`)
}
check(throws(() => P.gateState(null)), 'missing state is an error, not signed out')
check(P.stateRedirect(state, '/_derate/login', search) === null, 'signed-out login stays on the credential form')
check(P.stateRedirect({ ...state, authenticated: true }, '/_derate/login', search) === hint,
  'authenticated login goes to the server next path')
check(P.stateRedirect({ ...state, authenticated: true }, '/_derate/account', search) === null,
  'authenticated account stays available for sign-out')
const expired = new URL(P.stateRedirect(state, '/_derate/account', search), 'https://cadam.apps.example')
check(expired.pathname === '/_derate/login' && expired.searchParams.get('next') === hint && expired.searchParams.get('reason') === 'expired',
  'anonymous account returns to login with deep link and ended-session explanation')

const locked = new P.GateFailure(429, JSON.stringify({ error: { code: 'login_locked', message: 'Wait before signing in.' }, retry_after_s: 25 }), '40', 1000)
check(P.gateRefusal(locked).message === 'Wait before signing in.' && P.gateRefusal(locked).until === 41000,
  'a locked gate response carries its own sentence and the HTTP retry deadline into the shared form')
const wrong = new P.GateFailure(401, JSON.stringify({ error: { code: 'invalid_credentials', message: 'Username or password is incorrect.' }, retry_after_s: 30 }), '30', 1000)
check(P.gateRefusal(wrong).until === null && P.gateRefusal(wrong).message === 'Username or password is incorrect.',
  'wrong credentials remain generic and do not become a timed lock from unrelated retry metadata')
const missingWait = new P.GateFailure(429, JSON.stringify({ error: { message: 'Locked.' } }), null)
check(P.gateRefusal(missingWait).until === null, 'an unknown lock duration remains unknown')
check(!P.gateRefusal(new P.GateFailure(502, '<html>upstream details</html>', null)).message.includes('<html>'),
  'a non-gate error never exposes an upstream HTML document')
check(P.gateRefusal(new TypeError('Failed to fetch')).message.includes('Check your connection'),
  'network failure names the recovery action instead of implying wrong credentials')
check(P.gateRefusal(new Error('The app login returned an invalid response.')).message.includes('invalid response'),
  'invalid protocol responses remain distinguishable from network and credential refusals')

done()
