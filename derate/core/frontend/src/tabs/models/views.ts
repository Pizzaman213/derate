// Which rows the list draws, decided in one place. The list, every view's
// count and every number in the Filters menu go through `visibleRows`, so a
// count cannot promise models the list then does not show. Pure, so
// `query.check.mjs` can hold it to that.

import type { ModelKind, Profile } from '../../api/types'
import { profilesShown } from './profiles'
import { joinBar, modelCount, parseQuery, passes, splitBar, withoutChip, type FilterContext, type QueryFilter } from './query'
import { band, fitsNow, machines, matches, type Band, type ModelRow } from './rows'

/** The ways to look at one list. Views, not sources: every row is still
 *  the one merged row `GET /api/models` folded, and a view only decides which
 *  of them this screen is about right now. `profiles` is the exception: it
 *  lists saved launch setups across every model, from `GET /api/profiles`. */
export type ListView = 'fits' | 'cluster' | 'hub' | 'providers' | 'profiles'

export const LIST_VIEWS: { id: ListView; label: string }[] = [
  { id: 'fits', label: 'Fits here' },
  { id: 'cluster', label: 'On this cluster' },
  { id: 'hub', label: 'Hugging Face' },
  { id: 'providers', label: 'Providers' },
  { id: 'profiles', label: 'Profiles' },
]

export function isListView(value: string | null): value is ListView {
  return LIST_VIEWS.some((v) => v.id === value)
}

/** The rows that are here without a search: a hub hit belongs to the words that
 *  found it, so nothing counted without them may include one. */
export function withoutHits(rows: ModelRow[]): ModelRow[] {
  return rows.filter((r) => r.where.some((w) => w !== 'hub'))
}

/** How many the view picker says each view holds. "Fits here" counts what would
 *  run now, not every row the view lists: the unchecked ones are in it, and
 *  nobody has said they fit. */
export function viewCount(rows: ModelRow[], view: ListView, s: ListScope): number {
  const { here } = visibleRows(withoutHits(rows), [], { ...s, view, words: '', showWont: false })
  return view === 'fits' ? here.filter(fitsNow).length : here.length
}

/** How many rows each view holds, and how many of "Fits here" are unjudged.
 *  `hub` is null until the hub has answered: that is not an answer of none. */
export type ListCounts = Record<Exclude<ListView, 'hub'> | 'unchecked', number> & { hub: number | null }

/** A view as the picker names it, with what it holds. */
export function viewLabel(view: { id: ListView; label: string }, counts: ListCounts): string {
  const n = counts[view.id]
  if (n == null) return view.label
  const unjudged = view.id === 'fits' && counts.unchecked ? ` (${counts.unchecked.toLocaleString()} not checked)` : ''
  return `${view.label} · ${n.toLocaleString()}${unjudged}`
}

/** The rows "Fits here" lists and nobody has judged, which its count leaves out
 *  and the picker says beside it. */
export function uncheckedCount(rows: ModelRow[], s: ListScope): number {
  const { here } = visibleRows(withoutHits(rows), [], { ...s, view: 'fits', words: '', showWont: false })
  return here.filter((r) => !FITS_BANDS[band(r)]).length
}

/** What the hub itself answered, and the Hugging Face view's own two controls. */
export interface HubScope {
  ids: ReadonlySet<string>
  kind: ModelKind | 'all'
  onlyFits: boolean
}

/** Everything that decides the list except the filters. */
export interface ListScope extends Required<FilterContext> {
  view: ListView
  words: string
  /** Widens `fits` to what this cluster cannot hold. */
  showWont: boolean
  hub: HubScope
  /** Every saved setup. The profiles view lists these and not the rows. */
  profiles: Profile[]
}

const FITS_BANDS: Partial<Record<Band, true>> = { running: true, fits: true, degraded: true, smaller: true, notnow: true }

/** Not running, not on disk, not curated: the row exists because a search
 *  found it, so nothing on this cluster has touched it yet. */
function hubOnly(row: ModelRow): boolean {
  return !row.where.some((w) => w === 'running' || w === 'ondisk' || w === 'catalog')
}

function inView(row: ModelRow, s: ListScope): boolean {
  switch (s.view) {
    case 'fits': {
      if (row.remoteOnly || row.unservedOnly) return false
      const b = band(row)
      if (FITS_BANDS[b]) return true
      if (b === 'wont') return s.showWont
      // An unchecked row is worth a place only while somebody is asking about
      // it, or when it is a model this cluster already chose to keep.
      return row.checking || row.where.includes('catalog') || row.where.includes('ondisk')
    }
    case 'cluster':
      // A folder can hold a config and no model, and that is not a model here.
      return machines(row).length > 0
    case 'hub':
      return (
        s.hub.ids.has(row.model_id) &&
        (s.hub.kind === 'all' || row.kind === s.hub.kind) &&
        (!s.hub.onlyFits || fitsNow(row))
      )
    case 'providers': {
      const b = band(row)
      return (
        b === 'elsewhere' ||
        b === 'unserved' ||
        row.where.includes('provider') ||
        row.where.includes('offered')
      )
    }
    case 'profiles':
      return false
  }
}

/** The rows the query keeps, before any view.
 *
 *  A row the hub returned is kept whatever the words now say: the gateway
 *  already narrowed those hits to the words IT was given, and while the next
 *  search is in flight the answer on screen belongs to the previous words.
 *  Re-filtering would blank the hub's whole contribution for 450ms on every
 *  keystroke. */
export function queriedRows(
  rows: ModelRow[],
  filters: QueryFilter[],
  s: Pick<ListScope, 'words' | 'pins' | 'whole'>,
): ModelRow[] {
  return rows.filter(
    (r) =>
      (!s.words || r.where.includes('hub') || matches(r, s.words)) &&
      passes(r, filters, s),
  )
}

/** What the list draws. `found` is what a search on the fits view reached on
 *  Hugging Face, kept apart because `here` says what fits and those rows say
 *  what the hub has that might. */
export function visibleRows(
  rows: ModelRow[],
  filters: QueryFilter[],
  s: ListScope,
): { here: ModelRow[]; found: ModelRow[] } {
  const here: ModelRow[] = []
  const found: ModelRow[] = []
  for (const r of queriedRows(rows, filters, s)) {
    if (s.view === 'fits' && s.words && hubOnly(r)) {
      if (!r.remoteOnly && !r.unservedOnly && (band(r) !== 'wont' || s.showWont)) found.push(r)
    } else if (inView(r, s)) {
      here.push(r)
    }
  }
  return { here, found }
}

/** The models nobody has judged that the list would show if they fit. Asked
 *  with "fits" taken off, or the filter that needs a verdict would hide every
 *  row still waiting for one, and none would ever be checked. */
export function unjudged(rows: ModelRow[], filters: QueryFilter[], s: ListScope): ModelRow[] {
  const { here, found } = visibleRows(
    rows,
    filters.filter((f) => f.key !== 'fits'),
    { ...s, hub: { ...s.hub, onlyFits: false } },
  )
  // A provider's rows have no verdict coming, and there can be hundreds.
  return [...here, ...found].filter((r) => r.verdict == null && !r.remoteOnly && !r.unservedOnly)
}

export function countShown(rows: ModelRow[], filters: QueryFilter[], s: ListScope): number {
  if (s.view === 'profiles') return profilesShown(s.profiles, rows, s.words, filters, s).length
  const { here, found } = visibleRows(rows, filters, s)
  return here.length + found.length
}

/** How many models the list would show for a whole query, in this view or
 *  another. Null when the answer is the hub's: other words, or going to or from
 *  its own view, sends it a new question, and what it found for the last one is
 *  no count of that. Null for a link too, which opens one model. */
export function countQuery(
  rows: ModelRow[],
  query: string,
  s: ListScope,
  view: ListView = s.view,
): number | null {
  const p = parseQuery(query)
  if (p.link) return null
  // Saved setups are all here, whatever the words.
  const asksHub = view !== 'profiles' && (p.words !== '' || view === 'hub')
  if (asksHub && (p.words !== s.words || (view === 'hub') !== (s.view === 'hub'))) return null
  return countShown(asksHub ? rows : withoutHits(rows), p.filters, { ...s, view, words: p.words })
}

/** One step that takes an empty list somewhere. */
export type WayOut =
  | { label: string; query: string }
  | { label: string; view: ListView }
  | { label: string; hub: { kind?: 'all'; onlyFits?: false } }

/** What to change when nothing matches: each single thing that could come off,
 *  then the other views that do have it, each with what it would show. Where
 *  only the hub can say what that is, the step has no number. */
export function waysOut(rows: ModelRow[], query: string, s: ListScope): WayOut[] {
  const see = (n: number, view: ListView) =>
    `see ${view === 'profiles' ? `${n} saved ${n === 1 ? 'profile' : 'profiles'}` : modelCount(n)}`
  const { tokens, chips, text } = splitBar(`${query} `)
  const words = text.trim()
  const tries = [
    ...chips.map((c) => ({ off: c.label, query: withoutChip(`${query} `, c.key).trim() })),
    ...(words ? [{ off: `“${words}”`, query: joinBar(tokens, '').trim() }] : []),
  ]
  const out: WayOut[] = []
  for (const t of tries) {
    const n = countQuery(rows, t.query, s)
    if (n) out.push({ label: `Remove ${t.off} to ${see(n, s.view)}`, query: t.query })
  }
  if (s.view === 'hub') {
    const { filters } = parseQuery(query)
    const n = s.hub.onlyFits && countShown(rows, filters, { ...s, hub: { ...s.hub, onlyFits: false } })
    if (n) out.push({ label: `Include what doesn’t fit to see ${modelCount(n)}`, hub: { onlyFits: false } })
    // A new question for the hub, so a try, and only when nothing here is surer.
    if (s.hub.kind !== 'all' && !out.length)
      out.push({ label: 'Look at every kind of model', hub: { kind: 'all' } })
  }
  const all = out.length || !tries.length ? null : countQuery(rows, '', s)
  if (all) out.push({ label: `Clear everything to ${see(all, s.view)}`, query: '' })
  // Models this cluster knows, whatever the hub would add to them.
  const p = parseQuery(query)
  const known = withoutHits(rows).filter((r) => !p.words || matches(r, p.words))
  for (const v of LIST_VIEWS) {
    if (v.id === s.view || v.id === 'hub') continue
    const n = countQuery(rows, query, s, v.id)
    if (n) out.push({ label: `S${see(n, v.id).slice(1)} in ${v.label}`, view: v.id })
    else if (n == null && countShown(known, p.filters, { ...s, view: v.id, words: p.words }))
      out.push({ label: `Look in ${v.label}`, view: v.id })
  }
  if (!out.length && query.trim()) out.push({ label: 'Clear the search', query: '' })
  return out
}
