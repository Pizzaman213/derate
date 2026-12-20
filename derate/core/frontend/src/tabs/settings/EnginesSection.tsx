import { useEffect, useState } from 'react'
import { StackTable } from '../../components/StackTable'
import type { EngineNode, EngineRow } from '../../api/enginesTypes'
import { EngineMark } from '../../components/EngineMark'
import { runtimeName } from '../../state/runtime'
import { Lamp } from '../../components/Lamp'
import { Verbatim } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { useEngines } from '../../state/resources'
import { shortDigest } from './update'
import { driftLine, driftedDeployments, engineState, nodeProgress, shortDate, SEARCHABLE, versionText } from './engines'
import { FindVersions } from './FindVersions'

/** Settings -> Engines: the machines once, then one row per supported engine
 *  that opens like a provider's -- its pin, its releases (Pin on each), its
 *  problems and deployments -- and Find versions, which reads each engine's
 *  registry for newer images and adds one as a pin_only release row.
 *  A pin is a job (pull on every node, probe, flag check, then write), so a
 *  press here answers 202 and the row follows the job on the next polls. */
export function EnginesSection() {
  const { backend } = useBackend()
  const [busy, setBusy] = useState(false)
  const report = useEngines(busy)
  const running = report.data?.engines.some((e) => e.job?.state === 'running') ?? false
  if (running !== busy) setBusy(running)
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [finding, setFinding] = useState(false)
  // The newest published release per searchable engine, for the row's
  // "… published" note. One registry read each, cached on the server.
  const [newest, setNewest] = useState<Record<string, string>>({})
  useEffect(() => {
    let live = true
    for (const engine of SEARCHABLE) {
      backend.engineVersions(engine, '', false).then(
        (v) => {
          const top = v.results[0]
          if (live && top && !top.in_catalog) setNewest((n) => ({ ...n, [engine]: top.tag }))
        },
        () => undefined,
      )
    }
    return () => {
      live = false
    }
  }, [backend])

  if (!report.data) {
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
  const { engines, nodes } = report.data
  return (
    <>
      <MachinesCard nodes={nodes} />
      <div className="card2">
        <div className="prov-head">
          <h3>Engines</h3>
          <button
            type="button"
            className="prov-btn"
            aria-expanded={finding}
            aria-controls="eng-find"
            onClick={() => setFinding(!finding)}
          >
            {finding ? 'Close' : 'Find versions'}
          </button>
        </div>
        <div style={{ overflowX: 'auto' }}>
          <StackTable className="prov-table">
            <thead>
              <tr>
                <th scope="col">Engine</th>
                <th scope="col">Pin</th>
                <th scope="col" style={{ textAlign: 'right' }}>Releases</th>
                <th scope="col" style={{ textAlign: 'right' }}>Deployments</th>
                <th scope="col">State</th>
              </tr>
            </thead>
            <tbody>
              {engines.map((e) => (
                <EngineRows
                  key={e.name}
                  engine={e}
                  nodes={nodes}
                  newest={newest[e.name] ?? null}
                  open={open[e.name] ?? false}
                  onToggle={() => setOpen((o) => ({ ...o, [e.name]: !(o[e.name] ?? false) }))}
                />
              ))}
            </tbody>
          </StackTable>
        </div>
        {finding ? (
          <section id="eng-find" className="prov-panel prov-add">
            <FindVersions
              engines={engines}
              nodes={nodes}
              onAdded={(engine: string) => setOpen((o) => ({ ...o, [engine]: true }))}
            />
          </section>
        ) : null}
      </div>
    </>
  )
}

/** Every machine once, reachable first: what each release is matched to. */
function MachinesCard({ nodes }: { nodes: EngineNode[] }) {
  const sorted = [...nodes].sort((a, b) => Number(!a.platform) - Number(!b.platform))
  return (
    <div className="card2">
      <h3>Machines</h3>
      <div className="eng-machines">
        {sorted.map((n) => (
          <span key={n.node_id} className="eng-machine">
            <Lamp signal={n.platform ? 'live' : 'fault'} label={n.platform ? 'reachable' : 'unreachable'} />
            <span className="mono">{n.node_id}</span>
            {n.platform ? <span className="unit">{n.platform}</span> : <Verbatim text={n.refusal ?? ''} size="unit" />}
          </span>
        ))}
        {nodes.length === 0 ? <span className="unit">No machine is reachable.</span> : null}
      </div>
    </div>
  )
}

function EngineRows({
  engine, nodes, newest, open, onToggle,
}: { engine: EngineRow; nodes: EngineNode[]; newest: string | null; open: boolean; onToggle: () => void }) {
  const s = engineState(engine)
  const uncovered = engine.problems.filter((p) => p.includes('no release row covers it'))
  const signal = s.status === 'failed' ? 'fault' : s.status === 'pinning' || engine.problems.length ? 'warn' : 'live'
  const stateText =
    s.status === 'pinning' ? s.headline
      : s.status === 'failed' ? 'pin failed'
        : uncovered.length ? `${uncovered.map((p) => p.split(' ')[0]).join(', ')} not covered`
          : engine.problems.length ? `${engine.problems.length} problem${engine.problems.length === 1 ? '' : 's'}`
            : 'ready'
  const panelId = `eng-panel-${engine.name}`
  return (
    <>
      <tr
        className="prov-row"
        data-open={open || undefined}
        onClick={(e) => {
          if ((e.target as HTMLElement).closest('button, a, input')) return
          if (window.getSelection()?.toString()) return
          onToggle()
        }}
      >
        <td>
          <button type="button" className="prov-toggle eng-toggle" aria-expanded={open} aria-controls={panelId} onClick={onToggle}>
            <span className="eng-chevron" data-open={open || undefined} aria-hidden="true" />
            <EngineMark engine={engine.name} small />
            <span>{runtimeName(engine.name)}</span>
          </button>
        </td>
        <td className="mono">{engine.pinned ? engine.pinned.id : <span className="unit">not pinned</span>}</td>
        <td className="num">{engine.rows.length}</td>
        <td className="num">{engine.deployments.length}</td>
        <td className="unit prov-fill">
          <div className="prov-clip" title={stateText}>
            <Lamp signal={signal} label={stateText} />{' '}
            <span style={{ color: signal === 'live' ? 'var(--ink)' : `var(--${signal})` }}>{stateText}</span>
            {newest ? <span> · {newest} published</span> : null}
          </div>
        </td>
      </tr>
      {open ? (
        <tr id={panelId} className="prov-panel-row">
          <td colSpan={5}>
            <EnginePanel engine={engine} nodes={nodes} />
          </td>
        </tr>
      ) : null}
    </>
  )
}

function EnginePanel({ engine, nodes }: { engine: EngineRow; nodes: EngineNode[] }) {
  const { backend, invalidate } = useBackend()
  const [error, setError] = useState<string | null>(null)
  // Local guard: the job only shows up on the next poll, and a second press
  // while the first is in flight must not be possible.
  const [sending, setSending] = useState(false)
  const s = engineState(engine)
  const pinning = s.status === 'pinning' || sending
  const reachable = nodes.filter((n) => n.platform).length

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

  const drifted = driftedDeployments(engine)
  const versions = [...new Set(engine.deployments.map((d) => versionText(d.engine_version)))]

  return (
    <div className="prov-panel">
      {engine.problems.map((p, i) => (
        <div key={`${i}-${p}`} className="signin-notice">
          <Verbatim text={p} size="unit" />
        </div>
      ))}
      <section className="prov-sec">
        <h4 className="label">Pin</h4>
        <div className="unit" aria-live="polite" style={s.status === 'failed' ? { color: 'var(--fault)' } : undefined}>
          {s.headline}
        </div>
        {s.detail ? (
          <div role="alert">
            <Verbatim text={s.detail} size="label" />
          </div>
        ) : null}
        {engine.pinned ? (
          <div className="unit">
            <span className="mono">{engine.pinned.image}</span> · {shortDigest(engine.pinned.digest ?? '')} · verified{' '}
            {shortDate(engine.pinned.verified_at)}
          </div>
        ) : null}
        {engine.previous ? (
          <div className="prov-kv">
            <span className="unit">
              previous: <span className="mono">{engine.previous.id}</span> ({engine.previous.engine_version})
            </span>
            <button
              type="button"
              className="prov-btn"
              disabled={!s.canRollback || sending}
              aria-busy={sending}
              onClick={() => void run(() => backend.rollbackEngine(engine.name))}
            >
              {sending ? 'Rolling back…' : `Roll back to ${engine.previous.id}`}
            </button>
          </div>
        ) : null}
        {engine.job?.state === 'running'
          ? Object.entries(engine.job.per_node).map(([node, n]) => (
              <div className="unit mono" key={node}>{nodeProgress(node, n)}</div>
            ))
          : null}
      </section>

      <section className="prov-sec">
        <h4 className="label">
          Releases <span className="unit">· {engine.rows.length}</span>
        </h4>
        <StackTable className="prov-models">
          <thead>
            <tr>
              <th>Release</th>
              <th>Platform</th>
              <th>On</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {s.rows.map((r) => {
              const thisRow = pinning && engine.job?.row_id === r.id
              return (
                <tr key={r.id}>
                  <td className="prov-fill">
                    <div className="prov-clip mono">{r.id}</div>
                    <div className="prov-clip unit mono" title={r.image}>{r.image}</div>
                    {r.note ? <div className="prov-clip unit" title={r.note}>{r.note}</div> : null}
                  </td>
                  <td className="mono">{r.platform}</td>
                  <td className="mono" title={r.presentOnIds.join(', ') || 'on no machine yet'}>
                    {r.presentOn}/{reachable}
                  </td>
                  <td style={{ textAlign: 'right' }}>
                    {r.isCurrent ? (
                      <span className="unit">current</span>
                    ) : (
                      <>
                        {r.isPrevious ? <span className="unit">previous </span> : null}
                        <button
                          type="button"
                          className="prov-btn"
                          disabled={pinning}
                          aria-busy={thisRow}
                          onClick={() => void run(() => backend.pinEngine(engine.name, r.id))}
                        >
                          {thisRow ? 'Pinning…' : 'Pin'}
                        </button>
                        {!r.shipped && !r.isPrevious ? (
                          <>
                            {' '}
                            <button
                              type="button"
                              className="prov-btn"
                              disabled={pinning}
                              aria-label={`Remove ${r.id}`}
                              onClick={() => void run(() => backend.removeEngineRelease(engine.name, r.id))}
                            >
                              Remove
                            </button>
                          </>
                        ) : null}
                      </>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </StackTable>
      </section>

      <section className="prov-sec">
        <h4 className="label">Deployments</h4>
        <div className="unit">
          {engine.deployments.length
            ? `${engine.deployments.length} deployment${engine.deployments.length === 1 ? '' : 's'} launched on ${versions.join(', ')}`
            : 'No deployments on this engine.'}
        </div>
        {drifted.map((d) => (
          <div className="unit mono" key={d.deployment_id}>
            {driftLine(d.deployment_id, d.engine_version, engine.pinned?.engine_version ?? '—')}
          </div>
        ))}
      </section>
      {error ? (
        <div className="label" role="alert" style={{ color: 'var(--fault)' }}>
          <Verbatim text={error} size="label" />
        </div>
      ) : null}
    </div>
  )
}
