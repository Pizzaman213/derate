import { useState } from 'react'
import type { EngineNode, EngineRow } from '../../api/enginesTypes'
import { Verbatim } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { useEngines } from '../../state/resources'
import { shortDigest } from './update'
import { driftLine, driftedDeployments, engineState, nodeProgress, shortDate, versionText } from './engines'

const NONE = '—'

/** Settings -> Engines: one card per inference engine with the release it is
 *  pinned to, the one before it, and the catalog rows that can be pinned.
 *  A pin is a job (pull on every node, probe, flag check, then write), so a
 *  press here answers 202 and the card follows the job on the next polls. */
export function EnginesSection() {
  const [busy, setBusy] = useState(false)
  const report = useEngines(busy)
  const running = report.data?.engines.some((e) => e.job?.state === 'running') ?? false
  if (running !== busy) setBusy(running)

  if (report.data) {
    return (
      <>
        {report.data.engines.map((e) => (
          <EngineCard key={e.name} engine={e} nodes={report.data!.nodes} />
        ))}
      </>
    )
  }
  return (
    <div className="card2">
      <h3>Engines</h3>
      {report.error ? (
        <div className="label" role="alert" style={{ color: 'var(--fault)' }}>
          Could not read engines
          <Verbatim text={report.error.message} size="label" />
        </div>
      ) : (
        <div className="unit" aria-busy="true" aria-live="polite">Reading…</div>
      )}
    </div>
  )
}

function EngineCard({ engine, nodes }: { engine: EngineRow; nodes: EngineNode[] }) {
  const { backend, invalidate } = useBackend()
  const [error, setError] = useState<string | null>(null)
  // Local guard: the job only shows up on the next poll, and a second press
  // while the first is in flight must not be possible.
  const [sending, setSending] = useState(false)
  const s = engineState(engine)
  const pinning = s.status === 'pinning' || sending

  const run = async (call: () => Promise<unknown>) => {
    setError(null)
    setSending(true)
    try {
      await call()
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setSending(false)
    }
  }

  const pinRows = (label: string, p: EngineRow['pinned']): [string, string][] =>
    p
      ? [
          [label, p.id],
          ['Image', p.image],
          ['Digest', shortDigest(p.digest ?? '')],
          ['Version', p.engine_version],
          ['Verified', shortDate(p.verified_at)],
        ]
      : [[label, NONE]]
  const rows = [...pinRows('Pinned', engine.pinned), ...pinRows('Previous', engine.previous)]
  const drifted = driftedDeployments(engine)
  const versions = [...new Set(engine.deployments.map((d) => versionText(d.engine_version)))]

  return (
    <div className="card2">
      <h3>{engine.name}</h3>
      <div className="unit" aria-live="polite" style={s.status === 'failed' ? { color: 'var(--fault)' } : undefined}>
        {s.headline}
      </div>
      {s.detail ? (
        <div role="alert">
          <Verbatim text={s.detail} size="label" />
        </div>
      ) : null}
      <div>
        {rows.map(([k, v], i) => (
          <div className="row" key={`${k}-${i}`}>
            <span>{k}</span>
            <span className="mono">{v}</span>
          </div>
        ))}
      </div>
      <div className="sub" style={{ marginTop: 'var(--space-16)' }}>Releases</div>
      <div style={{ display: 'grid', gap: 'var(--space-12)', marginTop: 'var(--space-6)' }}>
        {s.rows.map((r) => {
          // Only the row the job is pulling reads Pinning…; the others wait.
          const thisRow = pinning && engine.job?.row_id === r.id
          return (
            <div key={r.id} style={{ display: 'grid', gap: 'var(--space-4)' }}>
              <div className="row">
                <span className="mono">{r.id}</span>
                {r.isCurrent ? null : (
                  <button
                    type="button"
                    className="ghost"
                    disabled={pinning}
                    aria-busy={thisRow}
                    onClick={() => void run(() => backend.pinEngine(engine.name, r.id))}
                  >
                    {thisRow ? 'Pinning…' : 'Pin'}
                  </button>
                )}
              </div>
              <div className="unit mono">{r.image}</div>
              {r.note ? <div className="unit">{r.note}</div> : null}
              <div className="chips">
                <span className="pill mono">{r.platform}</span>
                <span className="pill mono">
                  present on {r.presentOn}/{nodes.length} nodes
                </span>
                {r.isCurrent ? <span className="pill">current</span> : null}
                {r.isPrevious && !r.isCurrent ? <span className="pill">previous</span> : null}
              </div>
            </div>
          )
        })}
      </div>
      {engine.previous ? (
        <button
          type="button"
          className="ghost"
          disabled={!s.canRollback || sending}
          aria-busy={sending}
          style={{ marginTop: 'var(--space-12)' }}
          onClick={() => void run(() => backend.rollbackEngine(engine.name))}
        >
          {sending ? 'Rolling back…' : `Roll back to ${engine.previous.id}`}
        </button>
      ) : null}
      {engine.job?.state === 'running' ? (
        <div aria-live="polite">
          {Object.entries(engine.job.per_node).map(([node, n]) => (
            <div className="row" key={node}>
              <span className="mono">{nodeProgress(node, n)}</span>
            </div>
          ))}
        </div>
      ) : null}
      {engine.problems.map((p, i) => (
        <Verbatim key={`${i}-${p}`} text={p} size="label" />
      ))}
      <div className="sub" style={{ marginTop: 'var(--space-16)' }}>Machines</div>
      {nodes.map((n) => (
        <div className="row" key={n.node_id}>
          <span>{n.node_id}</span>
          {n.platform ? <span className="mono">{n.platform}</span> : <Verbatim text={n.refusal ?? NONE} size="unit" />}
        </div>
      ))}
      <div className="sub" style={{ marginTop: 'var(--space-16)' }}>Deployments</div>
      <div className="unit" style={{ marginTop: 'var(--space-6)' }}>
        {engine.deployments.length
          ? `${engine.deployments.length} deployment${engine.deployments.length === 1 ? '' : 's'} launched on ${versions.join(', ')}`
          : 'No deployments on this engine.'}
      </div>
      {drifted.map((d) => (
        <div className="unit mono" key={d.deployment_id}>
          {driftLine(d.deployment_id, d.engine_version, engine.pinned?.engine_version ?? NONE)}
        </div>
      ))}
      {error ? (
        <div className="label" role="alert" style={{ color: 'var(--fault)', marginTop: 'var(--space-8)' }}>
          <Verbatim text={error} size="label" />
        </div>
      ) : null}
    </div>
  )
}
