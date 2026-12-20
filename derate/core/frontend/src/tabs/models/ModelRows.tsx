import { useState } from 'react'
import type { ReactNode } from 'react'
import type { CapacityReport, MetricsDeploymentFrame, ModelSearchResponse } from '../../api/types'
import { Icon } from '../../components/Icon'
import { ProportionBar } from '../../components/Bars'
import { Lamp } from '../../components/Lamp'
import type { Resource } from '../../state/backend'
import { OwnerMark, useAvatars } from './OwnerMark'
import { ownerOf, repoOf } from './owner'
import { TERMINAL, band, hitRanges, serving } from './rows'
import { kindLabel } from './kinds'
import { memoryUse, rowFacts, rowWord, speedText } from './rowView'
import { Hits } from './Hits'
import { describeQuery } from './query'
import type { CapacityIndex, ModelRow } from './rows'
import type { Group } from './sorts'
import { budgetClause } from './ladder'
import { AUTO_CHECK, machinesPhrase } from './useModelList'
import type { ListView, WayOut } from './views'
import { bandWord, formatParams } from './verdictView'

export interface ModelRowsProps {
  groups: Group[]
  /** Rows an admin pinned, drawn first under `Pinned`. */
  pinnedGroup?: Group | null
  hubOnlyGroup: Group | null
  pins?: ReadonlySet<string>
  onTogglePin?(modelId: string): void
  view: ListView
  words: string
  /** A search or a filter is on, so every match has to show. */
  narrowed: boolean
  selectedId: string | null
  onOpen(row: ModelRow): void
  loading: boolean
  fatal: Error | null
  emptyNote: string
  /** What to change when nothing matched. */
  waysOut: WayOut[]
  onWayOut(w: WayOut): void
  wontCount: number
  showWont: boolean
  onShowWont(v: boolean): void
  caption: ReactNode
  /** The one metrics subscription's frames, by deployment id, so a running
   *  row can state what its engine is doing without subscribing itself. */
  live?: ReadonlyMap<string, MetricsDeploymentFrame>
}

/** Rows a heading shows before "Show all", so the next answer is on the page
 *  too. Not under a verdict heading: there the fold does that job. */
const FIRST_ROWS = 8

export interface ListCaptionProps {
  capacity: Resource<CapacityReport>
  cap: CapacityIndex
  problems: { name: string; message: string }[]
  hits: ModelSearchResponse | null
}

export function emptyNote(query: string, searching: boolean, view: ListView): string {
  const q = describeQuery(query)
  if (q) return `Nothing here matches ${q}.${searching ? ' Asking Hugging Face…' : ''}`
  if (view === 'cluster') return 'No model is running or downloaded on this cluster yet.'
  if (view === 'providers') return 'No provider has published a model yet.'
  return 'Nothing is running, cached, curated, or published by a provider yet.'
}

/** What sits above the rows: where the verdicts came from, and which feeds
 *  failed. Its own component so the hub view can show it too. */
export function ListCaption({ capacity, cap, problems, hits }: ListCaptionProps) {
  return (
    <>
      {/* Where the verdicts came from, said once at the top rather than
          repeated on every row.

          Read off the REPORT, never off anything this screen holds. There
          are no fields here any more, but the rule is older than that and
          is the reason there are none: a caption built from what was asked
          names a context the verdicts beneath it were not taken at, for as
          long as the answer takes to arrive.

          `context` is null when nobody named one, which is the default
          path. The gate then chose per model -- so the caption says which
          machine and which budget, and each row carries its own number. */}
      <p className="unit" style={{ margin: '0 0 var(--space-6)' }}>
        {capacity.data && cap.basis
          ? `Fit on ${machinesPhrase(capacity.data)}, ` +
            (capacity.data.context
              ? `at ${capacity.data.context.toLocaleString()} context and ` +
                `${capacity.data.concurrency} ` +
                `${capacity.data.concurrency === 1 ? 'sequence' : 'sequences'}, `
              : 'each at the largest context it can hold up to its own window, ') +
            budgetClause({
              hostMemory: capacity.data.budget_basis === 'host_memory',
              localServing: capacity.data.local_serving !== false,
              live: cap.basis === 'live',
              oneNode: false,
            }) +
            '. ' +
            `The first ${AUTO_CHECK} rows with no verdict are checked as the ` +
            'list settles; the rest say “not checked” rather than guessing.'
          : 'No capacity answer yet, so nothing here is banded by fit.'}
      </p>

      {/* A feed failing greys nothing and empties nothing. It says which
          feed, and why, in that server's own words. */}
      {problems.map((p) => (
        <p
          key={p.name}
          className="label"
          style={{
            fontWeight: 400,
            color: 'var(--warn)',
            whiteSpace: 'pre-wrap',
            margin: '0 0 var(--space-6)',
          }}
        >
          {p.name}: {p.message}
        </p>
      ))}

      {hits ? (
        <>
          {Object.entries(hits.sources)
            .filter(([, v]) => !v.ok && v.note)
            .map(([name, v]) => (
              <p
                key={name}
                className="label"
                style={{
                  fontWeight: 400,
                  color: 'var(--warn)',
                  whiteSpace: 'pre-wrap',
                  margin: '0 0 var(--space-6)',
                }}
              >
                {name}: {v.note}
              </p>
            ))}
          {hits.notes.map((n) => (
            <p key={n} className="unit" style={{ margin: '0 0 var(--space-6)' }}>
              {n}
            </p>
          ))}
        </>
      ) : null}
    </>
  )
}

/** The list: one section per answer to the sort's question, one row per model,
 *  four columns.
 *
 *  Rows are real `<button type="button">`s, so Enter, Space and the focus
 *  ring come from the platform rather than from per-row key handling.
 *
 *  Every fact on a row is read, not derived: the word is the fit gate's
 *  verdict, the memory is what the gate sized, and a row with no verdict draws
 *  a hollow lamp and says so rather than guessing from the model's name. */
export function ModelRows({
  groups,
  pinnedGroup = null,
  hubOnlyGroup,
  pins,
  onTogglePin,
  view,
  words,
  narrowed,
  selectedId,
  onOpen,
  loading,
  fatal,
  emptyNote,
  waysOut,
  onWayOut,
  wontCount,
  showWont,
  onShowWont,
  caption,
  live,
}: ModelRowsProps) {
  useAvatars()
  // Which folding headings somebody opened. A search or a filter forces them
  // open without touching this, so clearing it puts each back as it was -- a
  // match inside a closed heading has to show.
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set<string>())
  // The only heading there is stays open too: one closed line is an empty page.
  // Not the price sheet, which is several hundred rows nobody asked for.
  const alone = groups.length === 1 && !pinnedGroup && !hubOnlyGroup && groups[0]?.band !== 'unserved'
  const toggle = (key: string) =>
    setOpened((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })

  // The button goes, so the focus moves to the first row it brought.
  const showAll = (key: string, section: HTMLElement | null) => {
    toggle(key)
    requestAnimationFrame(() =>
      section?.querySelectorAll<HTMLElement>('.mdl-row')[FIRST_ROWS]?.focus(),
    )
  }

  const empty = !groups.length && !hubOnlyGroup && !pinnedGroup
  const pinProps = (id: string) =>
    onTogglePin ? { pinned: pins?.has(id) === true, onTogglePin } : {}

  return (
    <div className="mdl-list">
      {caption}

      {fatal ? (
        <p className="label mdl-fatal">{fatal.message}</p>
      ) : empty ? (
        <div>
          <p className="unit">{loading ? 'Loading…' : emptyNote}</p>
          {loading ? null : <WaysOut ways={waysOut} onPick={onWayOut} />}
        </div>
      ) : (
        <div className="mdl-table">
          <div className="mdl-row-grid mdl-thead" aria-hidden="true">
            <span>Model</span>
            <span>What it’s for</span>
            <span className="mdl-num">Speed</span>
            <span className="mdl-num">Memory per machine</span>
          </div>

          {[...(pinnedGroup ? [pinnedGroup] : []), ...groups, ...(hubOnlyGroup ? [hubOnlyGroup] : [])].map((g) => {
            const collapsible = g.folds && !narrowed && !alone
            const open = !collapsible || opened.has(g.key)
            const short =
              groups.includes(g) && groups.length > 1 && g.band === null && !g.folds &&
              !narrowed && !opened.has(g.key) && g.rows.length > FIRST_ROWS
            return (
              <section key={g.key} className={g === hubOnlyGroup ? 'mdl-hubgroup' : undefined}>
                <GroupHead group={g} collapsible={collapsible} open={open} onToggle={() => toggle(g.key)} />
                {open
                  ? (short ? g.rows.slice(0, FIRST_ROWS) : g.rows).map((row) => (
                      <Row
                        key={row.key}
                        row={row}
                        live={live}
                        words={words}
                        sayVerdict={g.band === null}
                        selected={row.model_id === selectedId}
                        onOpen={onOpen}
                        {...pinProps(row.model_id)}
                      />
                    ))
                  : null}
                {short ? (
                  <button type="button" className="mdl-textbtn mdl-more"
                    onClick={(e) => showAll(g.key, e.currentTarget.closest('section'))}
                  >
                    Show all {g.rows.length.toLocaleString()}
                    <span className="sr-only"> under {g.title}</span>
                  </button>
                ) : null}
              </section>
            )
          })}
        </div>
      )}

      {view === 'fits' && wontCount > 0 ? (
        <p className="unit mdl-wont">
          {wontCount.toLocaleString()} more need more memory than all nodes have together.{' '}
          <button type="button" className="mdl-textbtn" onClick={() => onShowWont(!showWont)}>
            {showWont ? 'Hide them' : 'Show them'}
          </button>
        </p>
      ) : null}
    </div>
  )
}

/** The steps that lead somewhere from an empty list. */
export function WaysOut({ ways, onPick }: { ways: WayOut[]; onPick(w: WayOut): void }) {
  if (!ways.length) return null
  return (
    <ul className="mdl-ways">
      {ways.map((w) => (
        <li key={w.label}>
          <button type="button" className="mdl-textbtn" onClick={() => onPick(w)}>
            {w.label}
          </button>
        </li>
      ))}
    </ul>
  )
}

/** A heading: a plain line, or a disclosure when it folds. The count is on it
 *  because a heading that does not say its size reads as a short one. */
function GroupHead({
  group,
  collapsible,
  open,
  onToggle,
}: {
  group: Group
  collapsible: boolean
  open: boolean
  onToggle: () => void
}) {
  const word = group.band && bandWord(group.band, false)
  const count = group.rows.length.toLocaleString()
  const body = (
    <>
      <span className="mdl-group-title">
        {collapsible ? (
          <Icon name={open ? 'chevron-down' : 'chevron-right'} size={12} decorative />
        ) : null}
        {word ? (
          <span aria-hidden="true" className="mdl-group-lamp">
            <Lamp signal={word.signal} hollow={word.signal === 'idle'} label={word.label} />
          </span>
        ) : null}
        {group.title}
        {group.note ? <span className="mdl-group-note">· {group.note}</span> : null}
      </span>
      <span className="unit">{count}</span>
    </>
  )
  if (!collapsible) return <div className="mdl-group-head">{body}</div>
  return (
    <button type="button" className="mdl-group-head mdl-group-toggle" aria-expanded={open} onClick={onToggle}>
      {body}
    </button>
  )
}

function Row({
  row,
  words,
  sayVerdict = false,
  selected,
  onOpen,
  pinned,
  onTogglePin,
  live,
}: {
  row: ModelRow
  live?: ReadonlyMap<string, MetricsDeploymentFrame>
  words: string
  /** The heading above does not say it, so the row does. */
  sayVerdict?: boolean
  selected: boolean
  onOpen: (row: ModelRow) => void
  pinned?: boolean
  onTogglePin?: (modelId: string) => void
}) {
  const word = rowWord(row)
  // "Running here" is not yet true of one that is still loading.
  const settling = band(row) === 'running' && !serving(row)
  const frame = liveFrame(row, live)
  const speed = speedText(row, frame)
  const memory = memoryUse(row)
  // The publisher moves to the muted line: the mark beside the name already
  // says who, and at the split's default width the full id leaves the repo
  // name -- the part that tells two Qwen rows apart -- three characters.
  const owner = ownerOf(row.model_id)
  const name = repoOf(row.model_id) || row.model_id
  const facts = [owner, formatParams(row.total_params), ...rowFacts(row)].filter(Boolean).join(' · ')
  // Its own line: appended to the facts above, the ellipsis ate every live
  // figure at the split's default width.
  const liveLine = liveFacts(frame).join(' · ')
  const button = (
    <button
      type="button"
      className="mdl-row mdl-row-grid"
      aria-current={selected ? 'true' : undefined}
      onClick={() => onOpen(row)}
    >
      <span className="mdl-cell-model">
        <span className="mdl-cell-name">
          <OwnerMark owner={owner} variant="inline" reserve />
          <span className="mono mdl-id" title={row.model_id}>
            <Hits text={name} hits={hitRanges(name, words)} />
          </span>
        </span>
        <span className="unit mdl-facts">
          {sayVerdict || row.checking || settling ? (
            <span className="mdl-cell-verdict">
              <Lamp signal={word.signal} hollow={word.signal === 'idle'} label={word.label} />
              {word.label}
            </span>
          ) : null}
          <span className="mdl-ellipsis">{facts}</span>
        </span>
        {liveLine ? <span className="unit mdl-ellipsis mdl-facts">{liveLine}</span> : null}
      </span>
      <span className={row.kind ? 'unit' : 'unit mdl-unknown'}>{kindLabel(row.kind)}</span>
      {/* The column headings are for the eye, and a narrow list has none. */}
      <span className={speed ? 'unit mdl-num' : 'unit mdl-num mdl-none'}>
        <span className="sr-only">Speed: </span>
        {speed ?? '—'}
      </span>
      <span className={memory ? 'unit mdl-num mdl-cell-mem' : 'unit mdl-num mdl-cell-mem mdl-none'} title={memory?.title}>
        <span>
          <span className="sr-only">Memory per machine: </span>
          {memory?.text ?? '—'}
        </span>
        {memory?.share != null ? (
          <ProportionBar value={memory.share} tone={memory.over ? 'warn' : 'ink'} label={memory.title} />
        ) : null}
      </span>
    </button>
  )
  if (!onTogglePin) return button
  // A sibling of the row button, never inside it: a button may not hold one.
  return (
    <div className="mdl-row-wrap">
      {button}
      <button
        type="button"
        className="mdl-pin"
        aria-label={`${pinned ? 'Unpin' : 'Pin'} ${row.model_id}`}
        aria-pressed={pinned === true}
        onClick={() => onTogglePin(row.model_id)}
      >
        <Icon name="pin" size={14} decorative />
      </button>
    </div>
  )
}

function liveFrame(
  row: ModelRow,
  live: ReadonlyMap<string, MetricsDeploymentFrame> | undefined,
): MetricsDeploymentFrame | undefined {
  const d = row.deployments.find((x) => !TERMINAL.has(x.state) && live?.has(x.deployment_id))
  return d && live?.get(d.deployment_id)
}

/** What a running row's engine is doing now, from the metrics frame: kv cache
 *  in use, recent first token, requests running. A part with no reading is
 *  left out rather than drawn as a zero. */
function liveFacts(m: MetricsDeploymentFrame | undefined): string[] {
  const parts: string[] = []
  if (m?.load?.kv_cache_usage != null) parts.push(`kv ${Math.round(m.load.kv_cache_usage * 100)}%`)
  if (m?.ttft_ms != null) parts.push(`first token ${Math.round(m.ttft_ms)} ms`)
  if (m?.load?.requests_running != null) parts.push(`${m.load.requests_running} running`)
  return parts
}
