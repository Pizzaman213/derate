import { errorCode, retryAfterSeconds } from '../tabs/login/lockout'

export interface GateState {
  title: string
  authenticated: boolean
  csrf: string
  next: string
  transport?: 'http' | 'https'
  warning?: string | null
}

/** Only the navigation hint survives across reserved routes, never arbitrary query fields. */
export function gateUrl(route: 'state' | 'login' | 'logout' | 'account', search: string, expired = false): string {
  const params = new URLSearchParams()
  const next = new URLSearchParams(search).get('next')
  if (next !== null) params.set('next', next)
  if (expired) params.set('reason', 'expired')
  const query = params.toString()
  return `/_derate/${route}${query ? `?${query}` : ''}`
}
/** Login redirects only after the server confirms a session; account never opens anonymously. */
export function stateRedirect(state: GateState, pathname: string, search: string): string | null {
  if (pathname === '/_derate/account') return state.authenticated ? null : gateUrl('login', search, true)
  return state.authenticated ? state.next : null
}

/** The server decides next. Refuse a broken response instead of navigating off origin. */
export function destination(value: unknown): string {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || /[\\\u0000-\u0020\u007f]/.test(value)) {
    throw new Error('The app login returned an invalid destination. Reload and try again.')
  }
  let path: string
  try {
    path = decodeURIComponent(new URL(value, 'https://app.invalid').pathname)
  } catch {
    throw new Error('The app login returned an invalid destination. Reload and try again.')
  }
  if (path === '/_derate' || path.startsWith('/_derate/')) {
    throw new Error('The app login returned an invalid destination. Reload and try again.')
  }
  return value
}

export function gateState(value: unknown, protocol = 'https:'): GateState {
  const row = value as Partial<GateState> | null
  if (!row || typeof row.title !== 'string' || !row.title || typeof row.authenticated !== 'boolean' || typeof row.csrf !== 'string' || !row.csrf) {
    throw new Error('The app login returned an invalid state. Reload and try again.')
  }
  const transport = row.transport ?? 'https'
  if (!['http', 'https'].includes(transport) || protocol !== `${transport}:`
    || (transport === 'http' && (typeof row.warning !== 'string' || !row.warning.trim()))) {
    throw new Error('The app login returned invalid connection security information. Reload and try again.')
  }
  return {
    title: row.title, authenticated: row.authenticated, csrf: row.csrf, next: destination(row.next),
    transport, warning: typeof row.warning === 'string' ? row.warning : null,
  }
}

/** Preserve the gate's refusal sentence; HTML/proxy errors are never printed as a login error. */
export class GateFailure extends Error {
  readonly code: string | null
  readonly until: number | null
  constructor(readonly status: number, body: string, retryAfter: string | null, now = Date.now()) {
    let message = 'The app login could not complete the request. Try again.'
    try {
      const envelope = JSON.parse(body) as { error?: { message?: unknown } }
      if (typeof envelope?.error?.message === 'string' && envelope.error.message) message = envelope.error.message
    } catch { /* A non-JSON response has no gate sentence to render. */ }
    super(message)
    this.code = errorCode(body)
    const seconds = status === 429 || this.code === 'login_locked' ? retryAfterSeconds(retryAfter, body, now) : null
    this.until = seconds === null ? null : now + seconds * 1000
  }
}

export function gateRefusal(error: unknown): { message: string; until: number | null } {
  if (error instanceof GateFailure) return { message: error.message, until: error.until }
  if (error instanceof TypeError) return { message: 'Cannot reach the app login. Check your connection and try again.', until: null }
  return { message: error instanceof Error ? error.message : 'The app login could not complete the request. Try again.', until: null }
}
