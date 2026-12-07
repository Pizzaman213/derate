import { ApiError } from '../../api/client'
import { LoginForm, LoginPage, type LoginRefusal } from '../../components/LoginForm'
import { useAuth } from '../../state/auth'
import { useBackend } from '../../state/backend'
import { errorCode, retryAfterSeconds } from './lockout'

// Sign-in.
//
// Drawn before the frame, like first run: there is no session yet, so every
// panel the chrome would mount answers 401. AppShell's gate shows this for any
// path while an admin exists and this browser holds no session, and moves on
// by itself once `refresh()` says the session is there -- so this screen never
// navigates, it only asks the coordinator again.
//
// The gateway's refusal is rendered verbatim. The one thing computed here is
// the lockout's wait (lockout.ts), because "too many attempts" without a time
// sends people back to try again while the lock still holds -- and every
// failure inside the window makes the next lock longer.


export function LoginTab() {
  const { backend } = useBackend()
  const { refresh } = useAuth()
  return <LoginPage title="Sign in" description={
    <>This coordinator answers its screens only to an admin. Sign in with the username or
      email of an admin account.</>
  }>
    <LoginForm onLogin={async (username, password) => {
      await backend.login(username, password)
      await refresh()
    }} refusalOf={refusalOf} />
  </LoginPage>
}

/** A failed `POST /api/auth/login` as the form shows it. 401
 *  `invalid_credentials` and every other refusal carry the gateway's own
 *  sentence; 429 `login_locked` also carries when it lifts. A network failure
 *  is not an ApiError and says what the browser said. */
function refusalOf(err: unknown): LoginRefusal {
  const message = String((err as Error)?.message ?? err)
  if (!(err instanceof ApiError)) return { message, until: null }
  if (err.status !== 429 && errorCode(err.body) !== 'login_locked') return { message, until: null }
  // `headers` is read when the client carries it; until then the body's
  // `retry_after_s` is the source (lockout.ts names the precedence).
  const header = (err as ApiError & { headers?: Headers }).headers?.get('retry-after') ?? null
  const s = retryAfterSeconds(header, err.body)
  return { message, until: s === null ? null : Date.now() + s * 1000 }
}
