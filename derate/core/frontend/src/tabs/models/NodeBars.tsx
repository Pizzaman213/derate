import { PhoneNote } from '../../components/PhoneNote'
import { useId, useState } from 'react'
import type { FitResult, MemoryReport, ParallelismPlan } from '../../api/types'
import { SegmentBar, SegmentKey, type Segment } from '../../components/Bars'
import { Lamp } from '../../components/Lamp'
import { Select } from '../../components/Select'
import { Verbatim, VerbatimList } from '../../components/Verbatim'
import { sizeLabel } from '../../format'
import { toggle, toggleGpu, type BoardRow, type GpuTile } from './board'
import { leftOn } from './memoryDrift'
import type { ModelSession } from './useModelSession'
import { gib } from './verdictView'

/** A plan's split as the header names it: degrees above one, `dp` as
 *  replicas because that is what it is to somebody choosing. */
function shapeLabel(a: Pick<ParallelismPlan, 'tensor_parallel' | 'pipeline_parallel' | 'expert_parallel' | 'data_parallel'>): string {
  const parts = [
    a.tensor_parallel > 1 ? `TP ${a.tensor_parallel}` : null,
    a.pipeline_parallel > 1 ? `PP ${a.pipeline_parallel}` : null,
    a.expert_parallel > 1 ? `EP ${a.expert_parallel}` : null,
    a.data_parallel > 1 ? `${a.data_parallel} replicas` : null,
  ].filter(Boolean)
  return parts.length ? parts.join(' · ') : 'one rank'
}

const VERDICT_WORD: Record<FitResult['verdict'], string> = {
  fits: 'fits',
  fits_degraded: 'fits, decode is slow',
  wont_fit: 'will not fit',
}

const TERMS: { key: keyof FitResult['breakdown']; label: string }[] = [
  { key: 'weights', label: 'weights' },
  { key: 'kv_cache', label: 'kv cache' },
  { key: 'activations', label: 'activations' },
  { key: 'comm_buffers', label: 'comm buffers' },
  { key: 'replicated', label: 'replicated' },
  { key: 'framework_overhead', label: 'framework overhead' },
]

/** Which machines this model would be served on.
 *
 *  It ranks nothing. The rows are in cluster order, and the verdict comes
 *  from the fit gate over whatever ends up ticked: a score computed here
 *  would be a second answer with no arithmetic behind it. Each row says what
 *  the server already reported: what the machine has free, and what this plan
 *  would leave or lack there. */
export function NodeBars({ s }: { s: ModelSession }) {
  const [why, setWhy] = useState(false)
  const { board, result } = s
  const judged = result ? (result.fit_live ?? result.fit) : null
  // A refusal about a file nobody measured charges nothing, because nothing is
  // known: no bar then, rather than one that says the model is free.
  const shown = judged && judged.breakdown.total > 0 ? judged : null
  const perNode = shown?.breakdown.total ?? null
  // Against the memory the verdict was taken on, never the newest reading: a
  // row said "short 0.5 GiB" under "Fits". The session re-plans when the two
  // drift apart.
  const judgedOn = new Map((result?.capacity?.nodes ?? []).map((m) => [m.node_id, m]))
  const leftFor = (row: BoardRow): Left | null =>
    shown && row.inPlan && row.allocatable != null ? leftAt(shown, judgedOn.get(row.nodeId)) : null
  // One array for every card's bar and the key under them, so they agree.
  const terms = shown ? rankSegments(shown) : null
  const many = board.effective.length > 1 || (result?.plan.node_ids.length ?? 0) > 1

  const ownerValue = s.nodeIds != null ? 'you' : 'planner'
  const pickOwner = (v: 'you' | 'planner') => {
    if (v === 'planner') {
      s.setNodeIds(null)
      s.setDegrees(null)
    } else {
      s.setNodeIds([...board.effective])
    }
  }

  return (
    <div className="mdl-nodes">
      <div className="mdl-nodes-head">
        <span className="label">Where it runs</span>
        <span className="unit">tick one node, or several to split</span>
        <span className="mdl-nodes-controls">
          {many && result ? (
            // Read-only: the split is the planner's, or the degrees set in
            // Advanced under "Machines & split"; the plan's reason says which.
            <span className="mono unit">{shapeLabel(result.plan)}</span>
          ) : null}
          <Select<'you' | 'planner'>
            aria-label="Who picks the nodes"
            value={ownerValue}
            options={[
              { value: 'planner', label: 'Planner picks' },
              { value: 'you', label: MACHINES_FROM[s.nodesOwner] },
            ]}
            onChange={pickOwner}
          />
        </span>
      </div>

      {board.rows.map((r) => (
        <NodeBar
          key={r.nodeId}
          row={r}
          checked={r.ticked || (s.nodeIds == null && r.inPlan)}
          onlyTicked={r.ticked && board.effective.length === 1}
          perNode={perNode}
          left={leftFor(r)}
          rankTerms={terms}
          onToggleGpu={(index, on) => {
            // A card choice is sent only for machines the operator named, so
            // choosing a card takes the machine set over from the planner.
            if (s.nodeIds == null) s.setNodeIds([...board.effective])
            s.setGpuIds(toggleGpu(board, r.nodeId, index, on))
          }}
          onToggle={(on) => {
            // Unticking the last machine would mean "plan on nothing", which
            // the gateway can only answer with a 400; the box is disabled for
            // that reason, and this hands the choice back if it ever fires.
            if (!on && board.effective.length === 1) return s.setNodeIds(null)
            // Sorted inside `toggle`, so two tick orders produce one request
            // body, one answer and one server-side memo key.
            s.setNodeIds(toggle(board, r.nodeId, on))
          }}
        />
      ))}

      {shown && result && terms ? (
        <div className="mdl-why">
          {/* Where the memory goes, on one line: what the fit gate charges each
              rank ("N per rank:", the gate's figure, not a reading of a card),
              every term with its size, and the way into the gate's reasons.
              Once for the plan rather than under every card, since each rank
              is charged the same terms. No budget line: over budget is per
              card (each has its own free memory), so each bar and its "short"
              note say it. */}
          <div className="mdl-charge">
            <span className="unit">
              Plan charges <span className="mono">{sizeLabel(shown.breakdown.total)}</span> per rank:
            </span>
            <SegmentKey
              segments={terms}
              usable={null}
              format={sizeLabel}
              label={`what the plan charges each rank, ${sizeLabel(shown.breakdown.total)} in all`}
            />
            {/* One label whatever the state: aria-expanded carries open/closed,
                and the accessible name starts with the visible word. */}
            <button
              type="button"
              className="mdl-textbtn"
              aria-expanded={why}
              aria-label={`Why ${sizeLabel(shown.breakdown.total)} per rank?`}
              onClick={() => setWhy((v) => !v)}
            >
              Why?
            </button>
          </div>
          {why ? (
            <div className="mdl-why-body">
              {/* Both budgets, each under its own legend and neither merged
                  into the other: they describe different memory. */}
              {result.fit ? (
                <div className="mdl-budget">
                  <span className="unit">{`Against idle hardware: ${VERDICT_WORD[result.fit.verdict]} —`}</span>
                  <Verbatim text={result.fit.reason} size="unit" />
                </div>
              ) : null}
              {result.fit_live ? (
                <div className="mdl-budget">
                  <span className="unit">{`Against what is free now: ${VERDICT_WORD[result.fit_live.verdict]} —`}</span>
                  <Verbatim text={result.fit_live.reason} size="unit" />
                </div>
              ) : null}
              {/* The planner's own argument for the shape, whole, and every
                  shape it turned down. Planner strings are the product. */}
              <div className="mdl-budget">
                <span className="unit">How it is split —</span>
                <Verbatim text={result.plan.reason} size="unit" />
              </div>
              {result.plan.rejected.length ? <VerbatimList items={result.plan.rejected} /> : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

/** One rank's breakdown as bar segments, the limiting term marked. */
function rankSegments(fit: FitResult): Segment[] {
  return TERMS.filter((t) => fit.breakdown[t.key] > 0).map((t) => ({
    key: t.key,
    label: t.label,
    bytes: fit.breakdown[t.key],
    limiting: t.key === fit.limiting_term,
  }))
}

const MACHINES_FROM = { planner: 'You picked', you: 'You picked', 'last-run': 'From your last run', saved: 'From your saved setup' }

/** What the plan leaves on a machine, and on each of its cards. */
interface Left {
  node: number
  card: (index: number) => number
}

function leftAt(fit: FitResult, m: MemoryReport | undefined): Left {
  const cards = m?.gpus ?? []
  const card = (i: number) => leftOn(fit, cards.find((g) => g.index === i)?.allocatable ?? null)
  // With several cards the machine's own figure is their sum, which is not
  // what one rank has: each card's row says its own.
  return { node: leftOn(fit, cards.length > 1 ? null : (m?.allocatable ?? null)), card }
}

const leftText = (n: number) => (n < 0 ? `short ${gib(-n)}` : `${gib(n)} left`)

function NodeBar({
  row,
  checked,
  onlyTicked,
  perNode,
  left,
  rankTerms,
  onToggle,
  onToggleGpu,
}: {
  row: BoardRow
  checked: boolean
  onlyTicked: boolean
  perNode: number | null
  left: Left | null
  rankTerms: Segment[] | null
  onToggle: (on: boolean) => void
  onToggleGpu: (index: number, on: boolean) => void
}) {
  const id = `${useId()}-node`
  let note: JSX.Element
  if (row.allocatable == null) note = <span className="unit">not read yet</span>
  else if (left) note = <span className={left.node < 0 ? 'unit mdl-sig-fault' : 'unit'}>{leftText(left.node)}</span>
  else note = <span className="unit">{`${gib(row.allocatable)} free`}</span>

  return (
    <div className="mdl-node">
      <input
        id={id}
        type="checkbox"
        checked={checked}
        disabled={!row.selectable || onlyTicked}
        onChange={(e) => onToggle(e.target.checked)}
        title={onlyTicked ? 'the last machine: it stays ticked' : undefined}
      />
      <label htmlFor={id} className="mdl-node-name">
        <Lamp
          signal={row.inPlan ? 'live' : 'idle'}
          hollow={!row.inPlan}
          size={7}
          label={row.inPlan ? `${row.name} is in the plan` : (row.unselectableReason ?? `${row.name} is not in the plan`)}
        />
        <span className="mono" title={row.unselectableReason ?? ''}>
          {row.name}
        </span>
      </label>
      {note}
      <span className="unit mdl-node-vram">{row.vram}</span>
      {row.gpus.length ? (
        <div className="mdl-gpus">
          {row.gpus.map((g) => (
            <GpuRow
              key={g.index}
              tile={g}
              rank={row.inPlan && g.ticked ? rankTerms : null}
              perRank={perNode}
              left={left && row.gpus.length > 1 ? left.card(g.index) : (left?.node ?? null)}
              onToggle={(on) => onToggleGpu(g.index, on)}
            />
          ))}
        </div>
      ) : null}
      {/* The registry's own sentence for why it cannot vouch for this machine,
          and the board's for why it cannot carry a rank. Shown, never hidden:
          "why isn't my other box being used" deserves an answer here. */}
      {!row.selectable && row.unselectableReason ? (
        <div className="mdl-node-note">
          <Verbatim text={row.unselectableReason} size="unit" />
        </div>
      ) : null}
      {!row.eligible && row.ineligibleReason ? (
        <div className="mdl-node-note">
          <Verbatim text={row.ineligibleReason} size="unit" />
        </div>
      ) : null}
    </div>
  )
}

/** One card: the box that chooses it, what it is, and its own bar.
 *
 *  A card carrying a rank draws the rank's breakdown against what is free on
 *  that card -- the same comparison the fit gate makes, now that a rank is
 *  budgeted per card -- with the card's whole memory as the dashed context
 *  line. A card not carrying one draws what is in use on it. */
function GpuRow({
  tile,
  rank,
  perRank,
  left,
  onToggle,
}: {
  tile: GpuTile
  rank: Segment[] | null
  perRank: number | null
  left: number | null
  onToggle: (on: boolean) => void
}) {
  const id = `${useId()}-gpu`
  const ranked = rank != null && perRank != null && left != null && tile.allocatable != null
  // The line the verdict was measured against, so bar and note are one figure.
  const free = ranked ? perRank + left : tile.allocatable
  let note: string
  if (free == null) note = tile.used != null ? `${gib(tile.used)} in use` : 'not read per card'
  else if (ranked) note = leftText(left)
  else note = `${gib(free)} free`
  const short = ranked && left < 0
  return (
    <div className="mdl-gpu">
      <input
        id={id}
        type="checkbox"
        checked={tile.ticked}
        disabled={tile.disabled}
        title={tile.disabledReason ?? undefined}
        onChange={(e) => onToggle(e.target.checked)}
      />
      <label htmlFor={id} className="mono" title={tile.disabledReason ?? undefined}>
        {tile.label}
        <PhoneNote text={tile.disabledReason} verbatim />
      </label>
      <span className={short ? 'unit mdl-sig-fault' : 'unit'}>{note}</span>
      <div className="mdl-gpu-bar">
        {rank ? (
          <SegmentBar segments={rank} usable={free} ceiling={tile.total} height={8} format={sizeLabel} />
        ) : (
          <SegmentBar
            segments={tile.used != null ? [{ key: 'used', label: 'in use', bytes: tile.used }] : []}
            usable={tile.total}
            height={8}
          />
        )}
      </div>
    </div>
  )
}
