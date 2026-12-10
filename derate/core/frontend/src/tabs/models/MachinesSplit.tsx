/** Advanced → "Machines & split": which machines, and how the model is split.
 *
 *  The planner's answer is one sentence, rendered verbatim: the fewest GPUs
 *  that hold the model, tensor parallel inside a machine, pipeline across
 *  machines (models/planner/README.md). Machines are ticked under "Where it
 *  runs"; TP and PP typed here are used exactly. The link is reported, not
 *  ranked on, so measuring one changes the caption and not the split. */

import { useId, useState } from 'react'
import type { LinkMeasurement } from '../../api/types'
import { Disclosure } from '../../components/Panel'
import { Lamp } from '../../components/Lamp'
import { Verbatim } from '../../components/Verbatim'
import { planShortFromDegrees } from '../../format'
import { useBackend } from '../../state/backend'
import { DegreeFields } from './DegreeFields'
import type { ModelSession } from './useModelSession'

export function MachinesSplit({ s, open, onToggle }: { s: ModelSession; open: boolean; onToggle: () => void }) {
  const { backend, invalidate } = useBackend()
  const uid = useId()
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const [error, setError] = useState<Record<string, string>>({})
  const plan = s.result?.plan ?? null

  const measure = async (a: string, b: string) => {
    const key = `${a} ${b}`
    setBusy((m) => ({ ...m, [key]: true }))
    setError((m) => ({ ...m, [key]: '' }))
    try {
      await backend.measureLink(a, b)
      invalidate()
    } catch (e) {
      setError((m) => ({ ...m, [key]: e instanceof Error ? e.message : String(e) }))
    } finally {
      setBusy((m) => ({ ...m, [key]: false }))
    }
  }

  // The pairs the plan actually crosses, once each.
  const used = new Set(plan?.node_ids ?? [])
  const seen = new Set<string>()
  const links = (s.cluster?.links ?? []).filter((l) => {
    const pair = [l.src, l.dst].sort().join(' ')
    if (!used.has(l.src) || !used.has(l.dst) || seen.has(pair)) return false
    seen.add(pair)
    return true
  })
  const unmeasured = s.board.unmeasuredPairs.filter(([a, b]) => used.has(a) && used.has(b))

  const shape = plan ? `${planShortFromDegrees(plan)} on ${plan.node_ids.length} machine${plan.node_ids.length === 1 ? '' : 's'}` : 'planning'
  return (
    <Disclosure
      summary={`Machines & split — ${shape}${s.degrees ? ', your degrees' : ''}`}
      open={open}
      onToggle={onToggle}
    >
      <div className="mdl-stack">
        {plan ? <Verbatim text={plan.reason} size="unit" /> : null}
        <div className="bararea">
          <DegreeFields idPrefix={`${uid}-dg`} degrees={s.degrees} onChange={s.setDegrees} effective={plan} />
        </div>
        <p className="unit">Blank TP and PP mean the planner's split; tick machines under "Where it runs" to choose them.</p>
        {unmeasured.map(([a, b]) => (
          <LinkState
            key={`${a} ${b}`}
            pair={[a, b]}
            link={null}
            busy={busy[`${a} ${b}`] === true}
            error={error[`${a} ${b}`] ?? ''}
            onMeasure={() => void measure(a, b)}
          />
        ))}
        {links.map((l) => (
          <LinkState
            key={`${l.src} ${l.dst}`}
            pair={[l.src, l.dst]}
            link={l}
            busy={busy[`${l.src} ${l.dst}`] === true}
            error={error[`${l.src} ${l.dst}`] ?? ''}
            onMeasure={() => void measure(l.src, l.dst)}
          />
        ))}
        {plan && plan.measured_link_gbps > 0 ? (
          <p className="unit">{`Slowest link this plan crosses: ${plan.measured_link_gbps.toFixed(1)} GB/s all-reduce, measured.`}</p>
        ) : null}
      </div>
    </Disclosure>
  )
}

/** What carried the measured collective between two planned machines. */
function LinkState({
  pair,
  link,
  busy,
  error,
  onMeasure,
}: {
  pair: [string, string]
  link: LinkMeasurement | null
  busy: boolean
  error: string
  onMeasure: () => void
}) {
  const [signal, text] =
    link == null
      ? (['idle', 'never measured'] as const)
      : link.method === 'tcp'
        ? (['fault', 'NCCL fell back to TCP'] as const)
        : (['live', link.gpudirect_rdma ? 'RDMA' : `measured over ${link.method}`] as const)
  return (
    <div className="mdl-link">
      <Lamp signal={signal} label={text} />
      <span className="mono unit">{`${pair[0]} ↔ ${pair[1]}: ${text}`}</span>
      <button type="button" className="ghost" disabled={busy} onClick={onMeasure}>
        {busy ? 'Measuring…' : link ? 'Check again' : 'Measure'}
      </button>
      {error ? <Verbatim text={error} size="unit" /> : null}
    </div>
  )
}
