import { useCallback, useEffect, useState } from 'react'
import { LoginForm, LoginPage } from '../components/LoginForm'
import { IssueList } from '../components/IssueList'
import { Verbatim } from '../components/Verbatim'
import { login, logout, readState } from './client'
import { GateFailure, gateRefusal, gateUrl, stateRedirect, type GateState } from './protocol'

export function AppGate() {
  const { pathname, search } = window.location
  const account = pathname === '/_derate/account'
  const [state, setState] = useState<GateState | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(true)
  const [signingOut, setSigningOut] = useState(false)

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setRefreshing(true)
    try {
      const current = await readState(search, signal)
      if (signal?.aborted) return
      setState(current)
      setProblem(null)
      const redirect = stateRedirect(current, pathname, search)
      if (redirect) window.location.replace(redirect)
    } catch (error) {
      if (signal?.aborted) return
      // A failed refresh must not leave an old CSRF/session state usable.
      setState(null)
      setProblem(gateRefusal(error).message)
    } finally {
      if (!signal?.aborted) setRefreshing(false)
    }
  }, [pathname, search])

  useEffect(() => {
    const controller = new AbortController()
    void refresh(controller.signal)
    return () => controller.abort()
  }, [refresh])

  useEffect(() => {
    document.title = state ? `${state.title} · derate app login` : 'derate app login'
  }, [state?.title])

  const signIn = async (username: string, password: string) => {
    if (!state) throw new Error('Reload the app login before signing in.')
    try {
      const next = await login(search, username, password, state.csrf)
      window.location.assign(next)
    } catch (error) {
      // Every attempt rotates the bootstrap cookie; read its new matching CSRF.
      await refresh()
      throw error
    }
  }

  const signOut = async () => {
    if (!state || signingOut) return
    setSigningOut(true)
    setProblem(null)
    try {
      await logout(search, state.csrf)
      window.location.replace(gateUrl('login', search))
    } catch (error) {
      if (error instanceof GateFailure && error.status === 401) {
        window.location.replace(gateUrl('login', search, true))
      } else {
        await refresh()
        setProblem(gateRefusal(error).message)
      }
    } finally {
      setSigningOut(false)
    }
  }

  const title = state ? (account ? `${state.title} account` : `Sign in to ${state.title}`) : 'App login'
  return <LoginPage title={title} where={account ? 'app account' : 'app login'} description={
    state
      ? account
        ? 'This session grants access only to this app. Signing out ends its derate app session.'
        : 'Use the app-only username and password configured by the operator, not your coordinator admin credentials.'
      : 'A separate sign-in for this app. Coordinator admin credentials are not used here.'
  }>
    {state?.transport === 'http' && state.warning && <IssueList
      label="Connection security" issues={[{ id: 'transport', level: 'warn', message: state.warning }]}
    />}
    {!state && refreshing && <p role="status">Loading app login…</p>}
    {problem && <div className="setup-warn setup-fault" role="alert"><Verbatim text={problem} size="label" /></div>}
    {!state && !refreshing && <button className="btn" type="button" onClick={() => void refresh()}>Try again</button>}
    {state && !state.authenticated && !account && <LoginForm
      usernameLabel="App username" onLogin={signIn} refusalOf={gateRefusal} disabled={refreshing}
      notice={new URLSearchParams(search).get('reason') === 'expired'
        ? <p role="status">Your app session has ended. Sign in again to continue.</p> : undefined}
    />}
    {state?.authenticated && account && <div className="setup-row" aria-busy={signingOut}>
      <a className="btnlike" href={state.next}>Open app</a>
      <button className="btn" type="button" disabled={signingOut || refreshing} onClick={() => void signOut()}>
        {signingOut ? 'Signing out…' : 'Sign out'}
      </button>
    </div>}
  </LoginPage>
}
