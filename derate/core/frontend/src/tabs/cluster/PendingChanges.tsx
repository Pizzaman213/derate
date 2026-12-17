import type { RelaunchPlan } from './doc'
import type { LaunchRequest, WiringOp } from '../../api/types'

/** One step of the last Save, and how it went. */
export interface SaveRow {
  key: string
  label: string
  status: 'done' | 'failed' | 'not applied' | 'launch requested'
  message: string | null
}

/** What Save will do, as it will be sent, and what the last Save did. */
export function PendingChanges({
  ops,
  stops,
  relaunches,
  launches,
  saved,
}: {
  ops: readonly WiringOp[]
  stops: readonly { id: string; label: string }[]
  relaunches: readonly RelaunchPlan[]
  launches: readonly LaunchRequest[]
  saved: readonly SaveRow[]
}) {
  const stopping = stops.length > 0 || relaunches.length > 0
  return (
    <div className="card2">
      <h3>Pending changes</h3>
      {ops.length === 0 && !stopping && launches.length === 0 && saved.length === 0 ? (
        <p className="unit">No changes. Wire something, then Save.</p>
      ) : null}
      {ops.length > 0 ? <pre className="mono wops">{JSON.stringify(ops, null, 2)}</pre> : null}
      {stopping || launches.length > 0 ? (
        <ul className="wlaunches">
          {stops.map(({ id, label }) => (
            <li key={`stop:${id}`} className="unit">
              {label}
            </li>
          ))}
          {relaunches.map((r) => (
            <li key={`relaunch:${r.deployment_id}`} className="unit">
              relaunch {r.model_id} on {r.node_ids.join(', ')} without {r.without.join(', ')}
            </li>
          ))}
          {launches.map((l, k) => (
            <li key={k} className="unit">
              launch {l.model_id} on {(l.node_ids ?? []).join(', ')}
              {l.parallelism?.tensor_parallel ? ` · tensor parallel ${l.parallelism.tensor_parallel}` : ''}
              {l.speculative_tokens ? ` · MTP ×${l.speculative_tokens}` : ''}
            </li>
          ))}
        </ul>
      ) : null}
      {saved.length > 0 ? (
        <ul className="wsaved" aria-label="Last save">
          {saved.map((r) => (
            <li key={r.key} data-status={r.status}>
              <span className="mono">{r.label}</span> — <b>{r.status}</b>
              {r.message ? <span className="wsaved-msg">{r.message}</span> : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  )
}
