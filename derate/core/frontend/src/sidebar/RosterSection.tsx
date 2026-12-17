import { useState } from 'react'
import type { NodeStateDTO } from '../api/types'
import { useCapacity, useCluster, useTopology } from '../state/resources'
import { useMetrics } from '../state/metrics'
import { useSelection } from '../state/selection'
import { useHover } from '../state/hover'
import { usePhone } from '../state/usePhone'
import { nodeLive, nodeSignal, utilKind } from '../state/live'
import { fromState, nodeName } from '../state/names'
import { windowLabel, type HistoryWindow } from '../state/history'
import { Lamp } from '../components/Lamp'
import { Readout } from '../components/Readout'
import { ProportionBar } from '../components/Bars'
import { pct, relativeTime } from '../format'
import { Spark } from './Spark'
import { latest, type Pt } from './scrub'
import { useNodeSeries } from './useNodeSeries'
import { useSidebarWindow } from './window'
import { fitChip, headroom, headroomLine, type FitRow } from './headroom'

// Ported from mockups-next/js/sidebar.js `roster()`, then extended: every card
// carries a 60 s / 5 m / 1 h trace per figure that can be scrubbed (the value
// shown is the one under the pointer), a headroom line that says what is left
// and what fits in it, and a launch-ready / won't-fit chip for the model the
// rest of the rail is about. Hovering a card lights the node in the graph.
//
// The slots model of the mockup does not exist on the wire -- a node has zero
// or more deployments touching it -- so there is no "N free" count here.

// The sidebar's traces are 24 px tall: a 24 h window is too coarse to read
// there, so the rail offers the three that are legible. The node sheet keeps 24h.
const SIDEBAR_WINDOWS: HistoryWindow[] = ['live', '5m', '1h']

const BIG_TRACE_H = 44

export function RosterSection() {
  const cluster = useCluster()
  const topology = useTopology()
  const capacity = useCapacity(null, null, null)
  const { selDep } = useSelection()
  const { window, setWindow } = useSidebarWindow()

  const nodes = cluster.data?.nodes ?? []

  const servedNameById = new Map(
    (topology.data?.deployments ?? []).map((d) => [d.deployment_id, d.served_name]),
  )
  const deploymentIdsByNode = new Map(
    (topology.data?.nodes ?? []).map((n) => [n.node_id, n.deployments]),
  )

  // The model the chip answers for: the selected deployment's, looked up in the
  // capacity walk. Absent from the walk -> no chip, never a guessed one.
  const selModel = (cluster.data?.deployments ?? []).find((d) => d.served_name === selDep)?.model_id
  const rows = (capacity.data?.live?.rows ?? []) as FitRow[]
  const selRow = selModel ? (rows.find((r) => r.model_id === selModel) ?? null) : null

  return (
    <section>
      <h2 style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 'var(--space-8)' }}>
        <span>Nodes</span>
        <span className="winline" role="group" aria-label="Sidebar telemetry window">
          {SIDEBAR_WINDOWS.map((w) => (
            <button type="button" key={w} aria-pressed={w === window} onClick={() => setWindow(w)}>
              {windowLabel(w)}
            </button>
          ))}
        </span>
      </h2>
      <div style={{ display: 'grid', gap: 'var(--space-12)' }}>
        {nodes.map((n) => {
          const id = n.profile.node_id
          const names = (deploymentIdsByNode.get(id) ?? [])
            .map((depId) => servedNameById.get(depId))
            .filter((x): x is string => Boolean(x))
          return <NodeCard key={id} node={n} deployments={names} selRow={selRow} />
        })}
        {nodes.length === 0 ? <p className="unit">No nodes yet.</p> : null}
      </div>
    </section>
  )
}

function NodeCard({
  node: n,
  deployments,
  selRow,
}: {
  node: NodeStateDTO
  deployments: string[]
  selRow: FitRow | null
}) {
  const { frame, stale } = useMetrics()
  const { openSheet, selectNode, selNode } = useSelection()
  const { hoverNode, setHoverNode } = useHover()
  const phone = usePhone()
  const { window } = useSidebarWindow()
  const total = n.profile.addressable_memory
  const series = useNodeSeries(n.profile.node_id, window, total)
  const [scrub, setScrub] = useState<{ power?: Pt | null; mem?: Pt | null; util?: Pt | null }>({})

  const id = n.profile.node_id
  const name = nodeName(fromState(n))
  const live = nodeLive(n, frame, stale)
  const signal = nodeSignal(n, live)
  const down = signal === 'fault'
  const grey = down || !live.fresh
  const ineligible = n.eligible === false
  const idle = deployments.length === 0

  // What each figure reads. Scrubbing wins; otherwise the live frame; and under
  // an archive window the newest sample OF THAT WINDOW, because "5m" with the
  // live number beside it would be two answers on one card.
  const archive = window !== 'live'
  const at = (k: 'power' | 'mem' | 'util', liveV: number | null) =>
    scrub[k]?.v ?? (archive ? (latest(series[k])?.v ?? null) : liveV)
  const power = at('power', live.power_w)
  const memPct = at('mem', live.memory_used_pct)
  const util = at('util', live.util_pct)
  const scrubbing = scrub.power != null || scrub.mem != null || scrub.util != null

  const room = headroom(down ? null : memPct, total)
  const chip = fitChip(selRow, room?.freeBytes ?? null)
  // A verdict nobody asked for is noise: every node saying "launch-ready" tells
  // you nothing. Show it for the node you are looking at, and always when the
  // answer is no.
  const looking = selNode === id || hoverNode === id
  const showChip = chip != null && (looking || chip === 'wont-fit')
  const open = looking
  // Selected, as opposed to merely hovered: this is the card the rail is about.
  const big = selNode === id
  const traces = [
    { key: 'mem' as const, name: 'memory', points: series.mem, value: memPct, unit: '%' },
    { key: 'power' as const, name: 'power', points: series.power, value: power, unit: ' W' },
    { key: 'util' as const, name: 'GPU', points: series.util, value: util, unit: '%' },
  ]

  return (
    <button
      type="button"
      onClick={(e) => {
        // A phone has no second click: a double tap there is the browser's zoom.
        if (phone || e.detail === 0) openSheet({ kind: 'node', id })
        else selectNode(id)
      }}
      onDoubleClick={() => openSheet({ kind: 'node', id })}
      onPointerEnter={() => setHoverNode(id)}
      onPointerLeave={() => setHoverNode(null)}
      onFocus={() => setHoverNode(id)}
      onBlur={() => setHoverNode(null)}
      aria-label={phone ? `${name}: open its detail` : `${name}: Enter or double-click for detail`}
      aria-pressed={phone ? undefined : selNode === id}
      data-hl={hoverNode === id ? 'true' : undefined}
      data-open={open ? 'true' : undefined}
      className="node-card"
      title={ineligible ? (n.ineligible_reason ?? undefined) : undefined}
      style={{
        font: 'inherit',
        textAlign: 'left',
        width: '100%',
        background: 'none',
        display: 'grid',
        gap: 'var(--space-4)',
        cursor: 'pointer',
        opacity: ineligible ? 'var(--opacity-55)' : 1,
        border: selNode === id ? '1px solid var(--ink)' : ineligible ? '1px dashed var(--rule)' : '1px solid transparent',
        borderRadius: 'var(--radius)',
        padding: 'var(--space-4) var(--space-6)',
        margin: '0 calc(-1 * var(--space-6))',
      }}
    >
      <div className="row" style={{ padding: '0 0 var(--space-3)', gap: 'var(--space-8)' }}>
        <span
          className="label"
          title={name}
          style={{
            fontWeight: ineligible ? 400 : 500,
            color: ineligible ? 'var(--ink-muted)' : undefined,
            minWidth: 0,
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          }}
        >
          {name}
        </span>
        <span className="mono unit" style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-6)', flex: '0 0 auto' }}>
          <Lamp
            signal={signal}
            hollow={grey && !down}
            label={down ? `${id} unreachable` : signal === 'warn' ? `${id} under pressure` : `${id} healthy`}
          />
          <Readout value={down ? null : power} width={3} unit="W" stale={grey} />
        </span>
      </div>

      {ineligible && n.ineligible_reason ? (
        <div className="unit" style={{ whiteSpace: 'pre-wrap' }}>{n.ineligible_reason}</div>
      ) : null}

      <ProportionBar
        value={down || memPct == null ? null : memPct / 100}
        tone={grey ? 'muted' : 'ink'}
        label={memPct == null ? `no memory reading for ${id}` : `${pct(memPct)} percent of addressable memory in use on ${id}`}
      />

      <div className="unit" style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-6)', flexWrap: 'wrap' }}>
        <span>{headroomLine(room, null)}</span>
        {showChip && chip ? (
          <span
            className="mono"
            title={`${selRow?.label ?? 'the selected model'}, sized by the capacity walk`}
            style={{
              border: '1px solid var(--rule)',
              borderRadius: 'var(--radius-sm)',
              padding: '0 var(--space-4)',
              color: chip === 'wont-fit' ? 'var(--warn)' : 'var(--live)',
            }}
          >
            {chip === 'launch-ready' ? 'launch-ready' : "won't fit"}
          </span>
        ) : null}
      </div>

      <div className="node-more">
        <div className="node-more-inner">
      {/* Selected: the card opens larger -- one row per figure, each with its
          current (or scrubbed) value and a taller trace. Hovered only: the
          compact three-up strip. */}
      {big ? (
        <div style={{ display: 'grid', gap: 'var(--space-8)' }}>
          {traces.map((t) => (
            <div key={t.key} style={{ display: 'grid', gap: 'var(--space-2)' }}>
              <div className="row unit">
                <span>{t.name}</span>
                <span className="mono">{t.value == null ? '—' : `${Math.round(t.value)}${t.unit}`}</span>
              </div>
              <Spark points={t.points} height={BIG_TRACE_H} label={`${id} ${t.name}, ${windowLabel(window)}`} onScrub={(p) => setScrub((s) => ({ ...s, [t.key]: p }))} />
            </div>
          ))}
        </div>
      ) : (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 'var(--space-8)' }}>
            {traces.map((t) => (
              <Spark key={t.key} points={t.points} label={`${id} ${t.name}, ${windowLabel(window)}`} onScrub={(p) => setScrub((s) => ({ ...s, [t.key]: p }))} />
            ))}
          </div>
          <div className="unit" style={{ display: 'grid', gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 'var(--space-8)' }}>
            {traces.map((t) => <span key={t.key}>{t.name}</span>)}
          </div>
        </>
      )}

      <div className="unit">{idle ? 'idle · no deployments' : deployments.join(' · ')}</div>

      <div className="unit" style={{ marginTop: 'var(--space-2)', opacity: idle && !down ? 'var(--opacity-55)' : 1 }}>
        {down
          ? `unreachable · last seen ${relativeTime(n.last_seen)}`
          : `${utilKind(n.profile)} ${pct(util)}%${n.profile.device_class === 'gb10' ? ' · shared' : ''}${
              archive || scrubbing ? ` · ${scrubbing ? 'scrubbed' : windowLabel(window)}` : ''
            }`}
      </div>
        </div>
      </div>
    </button>
  )
}
