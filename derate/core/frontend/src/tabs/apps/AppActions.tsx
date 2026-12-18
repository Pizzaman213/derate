import { useEffect, useRef, useState } from 'react'
import type { AppEntry, AppLogin } from '../../api/appsTypes'
import { Icon } from '../../components/Icon'
import { IssueList } from '../../components/IssueList'
import { RevealModal } from '../../components/RevealModal'
import { Verbatim } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { errorLines, sharedSignInWarning, type CardView, type OpenTarget } from './apps'

/** The card's buttons, and the three things they can leave on screen: an
 *  inline Remove confirmation, the server's refusal, and the one-time
 *  password reveal. Which buttons exist comes from `view.can`, which reads
 *  the server; the only local guard is a ref against a double click while a
 *  request is in flight. */
export function AppActions({
  app,
  view,
  target,
  onEdit,
  onDetails,
  onRemoved,
}: {
  app: AppEntry
  view: CardView
  target: OpenTarget
  onEdit?: () => void
  /** Opens the app sheet (`?open=app:<id>`); the card passes it, the sheet does not. */
  onDetails?: () => void
  /** Called once Remove has succeeded: the sheet closes itself. */
  onRemoved?: () => void
}) {
  const { backend, invalidate } = useBackend()
  const [errors, setErrors] = useState<string[]>([])
  const [login, setLogin] = useState<AppLogin | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [purge, setPurge] = useState(false)
  const [busy, setBusy] = useState(false)
  const inflight = useRef(false)
  const removeRef = useRef<HTMLButtonElement>(null)
  const purgeRef = useRef<HTMLInputElement>(null)
  const returnFocus = useRef(false)

  // Opening the confirmation moves focus into it; Cancel hands it back to the
  // Remove button that opened it, so a keyboard user is never dropped.
  useEffect(() => {
    if (confirming) purgeRef.current?.focus()
    else if (returnFocus.current) {
      returnFocus.current = false
      removeRef.current?.focus()
    }
  }, [confirming])

  const act = async (run: () => Promise<unknown>) => {
    if (inflight.current) return
    inflight.current = true
    setBusy(true)
    setErrors([])
    try {
      const answer = (await run()) as { login?: AppLogin | null } | undefined
      if (answer?.login) setLogin(answer.login)
      invalidate()
    } catch (e) {
      setErrors(errorLines(e))
    } finally {
      inflight.current = false
      setBusy(false)
    }
  }

  const ghost = (label: string, run: () => Promise<unknown>) => (
    <button type="button" className="ghost" disabled={busy} onClick={() => void act(run)}>
      {label}
    </button>
  )

  return (
    <>
      <div className="appbtns">
        {!app.installed && view.state !== 'working' && view.state !== 'foreign' ? (
          <button
            type="button"
            disabled={!view.can.install || busy}
            aria-busy={busy}
            onClick={() => void act(() => backend.installApp(app.id))}
          >
            {view.state === 'failed' ? 'Install again' : 'Install'}
          </button>
        ) : null}
        {view.state === 'working' ? (
          <button type="button" disabled aria-busy="true">
            {view.label}
          </button>
        ) : null}
        {view.can.open ? (
          <a className="btnlike" href={target.url} target="_blank" rel="noreferrer">
            Open <Icon name="external-link" size={12} decorative />
          </a>
        ) : null}
        {view.can.start ? ghost('Start', () => backend.startApp(app.id)) : null}
        {view.can.stop ? ghost('Stop', () => backend.stopApp(app.id)) : null}
        {view.can.password ? ghost('Reset password', () => backend.resetAppPassword(app.id)) : null}
        {view.can.rotate ? ghost('Renew key now', () => backend.rotateAppKey(app.id)) : null}
        {onDetails ? (
          <button type="button" className="ghost" onClick={onDetails}>
            Details
          </button>
        ) : null}
        {onEdit ? (
          <button type="button" className="ghost" onClick={onEdit}>
            Edit definition
          </button>
        ) : null}
        {view.can.remove && app.foreign ? ghost('Clear old record', () => backend.removeApp(app.id, false)) : null}
        {view.can.remove && !app.foreign && !confirming ? (
          <button ref={removeRef} type="button" className="ghost" disabled={busy} onClick={() => setConfirming(true)}>
            Remove
          </button>
        ) : null}
      </div>

      {view.can.open && target.sharesSignIn ? <Verbatim text={sharedSignInWarning(app.title)} size="unit" /> : null}

      {confirming ? (
        <div className="appconfirm" role="group" aria-label={`Remove ${app.title}`}>
          <span className="unit">Removes the container and deletes its key. Its data is kept unless you tick below.</span>
          <label className="appcheck">
            <input ref={purgeRef} type="checkbox" checked={purge} onChange={(e) => setPurge(e.target.checked)} />
            Also delete its data
          </label>
          <div className="appbtns">
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  await backend.removeApp(app.id, purge)
                  setConfirming(false)
                  setPurge(false)
                  onRemoved?.()
                })
              }
            >
              {purge ? 'Remove and delete data' : 'Remove'}
            </button>
            <button
              type="button"
              className="ghost"
              onClick={() => {
                returnFocus.current = true
                setConfirming(false)
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}

      {errors.length ? (
        <div role="alert">
          <IssueList
            label={`${app.title}: what went wrong`}
            issues={errors.map((message, i) => ({ id: String(i), level: 'error', message }))}
          />
        </div>
      ) : null}

      {login ? (
        <RevealModal
          secret={login.password_once}
          title={`${app.title} login`}
          lead={`This is the only time derate shows the password. It is kept in the app container's environment (readable by anyone who can run docker on this machine), never in derate's own data; ${
            app.password_reset ? 'Reset password makes a new one.' : `${app.title} reads it only once, so change it inside ${app.title}.`
          }`}
          copyLabel="Copy password"
          note={
            <>
              User <span className="mono">{login.user}</span>, at <span className="mono">{target.url}</span>
            </>
          }
          onDone={() => setLogin(null)}
        />
      ) : null}
    </>
  )
}
