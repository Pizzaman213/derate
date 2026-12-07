import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Icon } from './Icon'
import { PasswordField } from './PasswordField'
import { Verbatim } from './Verbatim'
import { formatRetry } from '../tabs/login/lockout'
import '../tabs/setup/setup.css'
import '../tabs/login/login.css'

export interface LoginRefusal {
  message: string
  /** Server retry deadline in epoch milliseconds; null means no known deadline. */
  until: number | null
}

export function LoginPage({ title, description, where = 'sign in', children }: {
  title: string; description: ReactNode; where?: string; children: ReactNode
}) {
  return <div className="setup">
    <header className="setup-head">
      <Icon name="derate-mark" label="derate" size={24} className="brand-mark" />
      <span className="setup-wordmark">derate</span>
      <span className="setup-where setup-note mono">{where}</span>
    </header>
    <main className="setup-main">
      <div className="setup-auth">
        <h1 className="login-title"><Icon name="lock" decorative size={24} /><span>{title}</span></h1>
        <p className="setup-lede">{description}</p>
        {children}
      </div>
    </main>
  </div>
}

/** Presentation and ephemeral form state only; callers own authentication. */
export function LoginForm({ onLogin, refusalOf, usernameLabel = 'Username or email', disabled = false, notice }: {
  onLogin: (username: string, password: string) => Promise<void>
  refusalOf: (error: unknown) => LoginRefusal
  usernameLabel?: string; disabled?: boolean; notice?: ReactNode
}) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [refusal, setRefusal] = useState<LoginRefusal | null>(null)
  const [now, setNow] = useState(() => Date.now())
  const form = useRef<HTMLFormElement>(null)
  const errorId = useId()
  const locked = refusal?.until != null && refusal.until > now

  useEffect(() => {
    if (!locked) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [locked])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || locked || disabled || !username || !password) return
    setBusy(true)
    setRefusal(null)
    try {
      await onLogin(username, password)
    } catch (error) {
      setRefusal(refusalOf(error))
      setNow(Date.now())
      // Focus the cleared credential after React re-enables it, without remounting the form.
      window.requestAnimationFrame(() => form.current?.querySelector<HTMLInputElement>('input[name="password"]')?.focus())
    } finally {
      setPassword('')
      setBusy(false)
    }
  }
  const waitLeft = refusal?.until != null ? (refusal.until - now) / 1000 : null

  return <form ref={form} className="login-form" onSubmit={(event) => void submit(event)} aria-busy={busy}>
    {notice}
    <label className="label">
      {usernameLabel}
      <input className="setup-field" name="username" autoComplete="username" autoFocus
        value={username} onChange={(event) => setUsername(event.target.value)} disabled={busy || disabled}
        aria-invalid={refusal ? true : undefined} aria-describedby={refusal ? errorId : undefined} />
    </label>
    <label className="label">
      Password
      <PasswordField inputClassName="setup-field" name="password" autoComplete="current-password"
        value={password} onChange={setPassword} disabled={busy || disabled}
        aria-invalid={refusal ? true : undefined} aria-describedby={refusal ? errorId : undefined} />
    </label>
    {refusal && <div id={errorId} className="setup-warn setup-fault" role="alert">
      <Verbatim text={refusal.message} size="label" />
      {waitLeft !== null && <p className="login-wait">{formatRetry(Math.max(0, waitLeft))}</p>}
    </div>}
    <div className="setup-row">
      <button type="submit" className="btn primary" disabled={busy || locked || disabled || !username || !password}>
        {busy ? 'Signing in…' : 'Sign in'}
      </button>
    </div>
  </form>
}
