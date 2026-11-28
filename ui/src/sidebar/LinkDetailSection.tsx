import { useSelection } from '../state/selection'
import { useTopology } from '../state/resources'
import { useBackend } from '../state/backend'
import { fmt, relativeTime } from '../format'
import { canTune, tuningLabel, tuningState } from '../tabs/cluster/tuning'
import { Lamp } from '../components/Lamp'
import { useState } from 'react'

/** The selected link, in the rail. Same facts and the same action as the
 *  cluster tab's rail (`tabs/cluster/SelectionRail.tsx`) -- measured GB/s,
 *  collective latency, tuning state -- so the sidebar can answer without
 *  leaving the screen the link was clicked on. The button reads the SERVER's
 *  `measuring`: a local flag would clear in milliseconds and invite a second
 *  press that blocks silently behind the first. */
export function LinkDetailSection() {
  const { selLink, selectLink } = useSelection()
  const topology = useTopology()
  const { backend, invalidate } = useBackend()
  const [error, setError] = useState<string | null>(null)
  if (!selLink) return null
  const [a, b] = selLink.split('~') as [string, string]
  const edge = (topology.data?.edges ?? []).find(
    (e) => [e.src, e.dst].sort().join('~') === selLink,
  )
  const state = tuningState(edge?.tuning)
  const measuring = edge?.measuring === true

  const tune = async () => {
    setError(null)
    try {
      await backend.tuneLink(a, b)
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Calibration failed to start.')
    }
  }

  return (
    <section>
      <h2>Link · {a} ↔ {b}</h2>
      <div className="row">
        <span className="label">all-reduce</span>
        <span className="mono">{edge?.all_reduce_gbps != null ? `${fmt(edge.all_reduce_gbps, 1)} GB/s` : '—'}</span>
      </div>
      <div className="row">
        <span className="label">latency</span>
        <span className="mono">{edge?.latency_us != null ? `${fmt(edge.latency_us, 1)} µs` : '—'}</span>
      </div>
      <div className="row">
        <span className="label">tuning</span>
        <span className="mono" style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-6)' }}>
          <Lamp
            signal={state === 'failed' ? 'warn' : state === 'uncalibrated' ? 'idle' : 'live'}
            hollow={state === 'uncalibrated'}
            label={`tuning ${state}`}
          />
          {state}
        </span>
      </div>
      <div className="unit">{tuningLabel(edge?.tuning)}</div>
      {edge?.tuning?.measured_at ? (
        <div className="unit">calibrated {relativeTime(edge.tuning.measured_at)}</div>
      ) : null}
      <div style={{ display: 'flex', gap: 'var(--space-8)', marginTop: 'var(--space-8)' }}>
        <button type="button" disabled={!canTune(edge?.tuning, measuring)} onClick={() => void tune()}>
          {measuring ? 'Calibrating…' : state === 'uncalibrated' ? 'Calibrate' : 'Re-calibrate'}
        </button>
        <button type="button" onClick={() => selectLink(a, b)}>Close</button>
      </div>
      {error ? (
        <div className="label" style={{ color: 'var(--fault)', marginTop: 'var(--space-6)', whiteSpace: 'pre-wrap' }}>{error}</div>
      ) : null}
    </section>
  )
}
