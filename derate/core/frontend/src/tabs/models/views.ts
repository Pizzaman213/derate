// Which rows the list draws, decided in one place. The list, every view's
// count and every number in the Filters menu go through `visibleRows`, so a
// count cannot promise models the list then does not show. Pure, so
// `query.check.mjs` can hold it to that.

import type { ModelKind } from '../../api/types'
import { passes, type QueryFilter } from './query'
import { band, fitsNow, matches, type Band, type ModelRow } from './rows'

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

/** What the hub itself answered, and the Hugging Face view's own two controls. */
export interface HubScope {
  ids: ReadonlySet<string>
  kind: ModelKind | 'all'
  onlyFits: boolean
}

/** Everything that decides the list except the filters. */
export interface ListScope {
  view: ListView
  words: string
  /** Widens `fits` to what this cluster cannot hold. */
  showWont: boolean
  pins: ReadonlySet<string>
  hub: HubScope
}

const FITS_BANDS: Partial<Record<Band, true>> = { running: true, fits: true, degraded: true, notnow: true }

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
      return row.where.includes('running') || row.where.includes('ondisk')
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
  s: Pick<ListScope, 'words' | 'pins'>,
): ModelRow[] {
  return rows.filter(
    (r) =>
      (!s.words || r.where.includes('hub') || matches(r, s.words)) &&
      passes(r, filters, { pins: s.pins }),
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

export function countShown(rows: ModelRow[], filters: QueryFilter[], s: ListScope): number {
  const { here, found } = visibleRows(rows, filters, s)
  return here.length + found.length
}
