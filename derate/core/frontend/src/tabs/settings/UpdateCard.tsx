import { useState } from 'react'
import { Verbatim } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { useUpdateStatus } from '../../state/resources'
import { channelLabel, shortDigest, updateState } from './update'

const NONE = '—'

/** Settings -> Update. Follows the branch this node was installed from: the
 *  channel is read off its image name by the server, never chosen here. */
export function UpdateCard() {
  const status = useUpdateStatus()
  const { backend, invalidate } = useBackend()
  const [error, setError] = useState<string | null>(null)
  // Local guard: `applying` only flips on the next poll, and a second press
  // while the first is in flight must not be possible.
  const [busy, setBusy] = useState(false)
  const s = status.data
  const state = s ? updateState(s) : null

  const apply = async () => {
    setError(null)
    setBusy(true)
    try {
      await backend.applyUpdate()
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const rows: [string, string][] = s
    ? [
        ['Branch', channelLabel(s.channel)],
        ['Image', s.image || NONE],
        ['Build', s.build || NONE],
        ['Installed', shortDigest(s.installed_digest)],
        ['Latest', shortDigest(s.latest_digest)],
      ]
    : []

  return (
    <div className="card2">
      <h3>Update</h3>
      <div className="unit">
        Pulls the newest image from the branch this node follows, then restarts it.
      </div>
      {s ? (
        <>
          <div>
            {rows.map(([k, v]) => (
              <div className="row" key={k}>
                <span>{k}</span>
                <span className="mono">{v}</span>
              </div>
            ))}
          </div>
          <div className="unit" aria-live="polite">
            {state === 'available' ? 'A newer build is available.' : null}
            {state === 'current' ? 'This node is up to date.' : null}
            {state === 'unchecked' ? 'Could not compare against the registry.' : null}
            {state === 'applying' ? s.message || 'Updating…' : null}
          </div>
          {s.image.includes('@') ? (
            <div className="unit">
              Installed pinned to a digest. Updating moves it to the latest build of its branch.
            </div>
          ) : null}
          {s.reason ? <Verbatim text={s.reason} size="label" /> : null}
          <button
            className="btn-below"
            type="button"
            disabled={!s.can_apply || s.applying || busy}
            aria-busy={s.applying || busy}
            onClick={() => void apply()}
          >
            {s.applying || busy ? 'Updating…' : 'Update now'}
          </button>
        </>
      ) : status.error ? (
        <div className="label" role="alert" style={{ color: 'var(--fault)' }}>
          Could not read update status
          <Verbatim text={status.error.message} size="label" />
        </div>
      ) : (
        <div className="unit" aria-busy="true" aria-live="polite">Reading…</div>
      )}
      {error ? (
        <div className="label" role="alert" style={{ color: 'var(--fault)', marginTop: 'var(--space-8)' }}>
          <Verbatim text={error} size="label" />
        </div>
      ) : null}
    </div>
  )
}
