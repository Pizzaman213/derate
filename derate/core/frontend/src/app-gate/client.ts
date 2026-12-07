import { destination, GateFailure, gateState, gateUrl } from './protocol'

/** Deliberately independent of api/client: app sessions never contact admin endpoints. */
async function request(route: 'state' | 'login' | 'logout', search: string, body?: Record<string, string>, signal?: AbortSignal): Promise<unknown> {
  const response = await fetch(gateUrl(route, search), {
    method: body ? 'POST' : 'GET',
    credentials: 'same-origin',
    cache: 'no-store',
    redirect: 'error',
    headers: body ? { 'Content-Type': 'application/json', Accept: 'application/json' } : { Accept: 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
    signal,
  })
  const text = await response.text()
  if (!response.ok) throw new GateFailure(response.status, text, response.headers.get('retry-after'))
  try {
    return JSON.parse(text) as unknown
  } catch {
    throw new Error('The app login returned an invalid response. Reload and try again.')
  }
}

export async function readState(search: string, signal?: AbortSignal) {
  return gateState(await request('state', search, undefined, signal), window.location.protocol)
}

export async function login(search: string, username: string, password: string, csrf: string): Promise<string> {
  const result = await request('login', search, { username, password, csrf }) as { ok?: unknown; next?: unknown } | null
  if (result?.ok !== true) throw new Error('The app login did not confirm sign-in. Reload and try again.')
  return destination(result.next)
}

export async function logout(search: string, csrf: string): Promise<void> {
  const result = await request('logout', search, { csrf }) as { ok?: unknown } | null
  if (result?.ok !== true) throw new Error('The app login did not confirm sign-out. Try again.')
}
