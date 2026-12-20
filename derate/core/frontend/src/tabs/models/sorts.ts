// The seven questions the list can answer, and the answers it files every
// model under. Each sort is a plain question, its headings are the answers, and
// a model is under exactly one of them. Pure, so `sorts.check.mjs` can hold it
// to that.
//
// Grouping is how the list sorts: a heading says WHY these models are together,
// where a bare order leaves you to work it out from the numbers.

import { KINDS, kindLabel } from './kinds'
import { ownerOf } from './owner'
import { writesText } from './rowView'
import {
  band,
  BAND_ORDER,
  BAND_TITLE,
  bandSubtitle,
  fitsNow,
  isCollapsibleBand,
  machines,
  nameMatches,
  serving,
  type Band,
  type ModelRow,
} from './rows'

export type Sort = 'fits' | 'do' | 'kind' | 'where' | 'size' | 'speed' | 'maker'

export const SORTS: { id: Sort; label: string }[] = [
  { id: 'fits', label: 'Does it fit?' },
  { id: 'do', label: 'What can I do with it?' },
  { id: 'kind', label: 'What is it for?' },
  { id: 'where', label: 'Where is it?' },
  { id: 'size', label: 'How big is it?' },
  { id: 'speed', label: 'How fast is it?' },
  { id: 'maker', label: 'Who made it?' },
]

/** The orders Hugging Face lists in itself. The Hugging Face view offers these
 *  instead: it shows one page of the hub's listing, and only the hub can say
 *  what comes first in all of it. */
export type HubSort = 'trending' | 'downloads' | 'updated'

export const HUB_SORTS: { id: HubSort; label: string }[] = [
  { id: 'trending', label: 'Trending' },
  { id: 'downloads', label: 'Most downloads' },
  { id: 'updated', label: 'Recently updated' },
]

/** Below this the fit gate calls a model slow: `DEGRADED_TPS_THRESHOLD` in
 *  `backend/contracts/constants.py`, which `sorts.check.mjs` compares it with. */
export const SLOW_BELOW_TPS = 10

export interface Group {
  /** Stable across polls, so an opened heading stays open. */
  key: string
  title: string
  /** Muted, after the title. */
  note: string | null
  /** Set when the heading is the verdict, which then draws its lamp. Null means
   *  the rows have to say their own. */
  band: Band | null
  /** Starts closed: the models under it have no answer to the question yet. */
  folds: boolean
  rows: ModelRow[]
}

/** One heading, and where it comes among the others. */
type Heading = Omit<Group, 'rows' | 'note'> & { note?: string; rank: number }

const GIB = 2 ** 30
/** Upper bound of each size heading, in GiB per machine. */
const SIZES: [number, string][] = [
  [8, 'Up to 8 GiB'],
  [32, '8 to 32 GiB'],
  [64, '32 to 64 GiB'],
  [Infinity, 'More than 64 GiB'],
]

function bandHeading(b: Band): Heading {
  return { key: b, title: BAND_TITLE[b], band: b, folds: isCollapsibleBand(b), rank: BAND_ORDER.indexOf(b) }
}

const said = (rank: number, title: string, extra: Partial<Heading> = {}): Heading => ({
  key: title,
  title,
  band: null,
  folds: false,
  rank,
  ...extra,
})

/** Sized at a format the model may not exist in, so neither its memory nor its
 *  speed is the published model's. */
const SMALLER = { note: 'too big as published' }

function headingFor(row: ModelRow, sort: Sort): Heading {
  const b = band(row)
  // Nothing on this cluster has these, so no question about this cluster is
  // about them. Last in every sort, under what they are.
  if (b === 'elsewhere' || b === 'unserved') return { ...bandHeading(b), rank: 1000 + BAND_ORDER.indexOf(b) }
  switch (sort) {
    case 'fits':
      return bandHeading(b)
    case 'do':
      if (b === 'running')
        return serving(row)
          ? said(0, 'Use now', { note: 'running' })
          : said(1, 'Starting or stopping')
      // Not "ready to start": the gate answers for memory, and whether an
      // engine can load the model is on its own page.
      if (fitsNow(row))
        return row.weightsOn.length
          ? said(2, 'Downloaded, and it fits')
          : said(3, 'Download first', { note: 'it fits' })
      if (b === 'smaller') return said(4, 'Find a smaller version', SMALLER)
      if (b === 'notnow') return said(5, 'Free some memory first', { note: 'fits once a machine is freed' })
      if (b === 'unchecked') return said(6, 'Check first', { note: 'open one to see if it fits', folds: true })
      return said(7, 'Won’t run here', { note: 'too big for this cluster' })
    case 'kind': {
      const at = KINDS.findIndex((k) => k.id === row.kind)
      return said(at < 0 ? KINDS.length : at, kindLabel(row.kind))
    }
    case 'where': {
      const on = machines(row)
      if (!on[0]) return said(2, 'Not downloaded')
      return on.length > 1 ? said(0, 'On several machines') : said(1, `Only on ${on[0]}`)
    }
    case 'size': {
      // Its own memory is already out of the budget it would be judged on.
      if (b === 'running') return said(0, 'Running or starting', { note: 'open one for what it uses' })
      if (!row.verdict || row.needBytes == null)
        return said(9, 'Not worked out yet', { note: 'the size on disk is shown', folds: true })
      if (b === 'smaller') return said(7, 'Only in a smaller format', SMALLER)
      // A need worked out for a smaller format is not how big this one is.
      if (b === 'notnow' || (row.headroom != null && row.headroom < 0))
        return row.basis === 'live'
          ? said(8, 'Bigger than what’s free')
          : said(8, 'Bigger than an idle machine can hold')
      const at = SIZES.findIndex(([top]) => row.needBytes! <= top * GIB)
      return said(1 + at, SIZES[at]![1], { note: 'of memory, per machine' })
    }
    case 'speed':
      if (!writesText(row)) return said(4, 'Doesn’t write text', { note: 'so it has no tok/s' })
      // Its own figure is live and moves with every poll. A heading taken from
      // it would be false a second later.
      if (b === 'running') return said(0, 'Running or starting', { note: 'measured while it writes' })
      if (row.requantized)
        return said(3, 'Speed of a smaller format', { note: 'too big right now as published' })
      if (row.predicted_decode_tps == null) return said(5, 'No speed yet', { folds: true })
      return row.predicted_decode_tps < SLOW_BELOW_TPS
        ? said(2, 'Slow', { note: `estimated under ${SLOW_BELOW_TPS} tok/s` })
        : said(1, 'Fast', { note: `estimated ${SLOW_BELOW_TPS} tok/s or more` })
    case 'maker': {
      const owner = ownerOf(row.model_id)
      // One publisher, however a provider's list spells it.
      return owner ? said(0, owner, { key: owner.toLowerCase() }) : said(1, 'No publisher named')
    }
  }
}

/** Nulls last; otherwise descending. */
function byKey(a: number | null, b: number | null): number {
  if (a == null && b == null) return 0
  if (a == null) return 1
  if (b == null) return -1
  return b - a
}

function time(iso: string | null): number | null {
  const t = iso ? Date.parse(iso) : NaN
  return Number.isNaN(t) ? null : t
}

/** Order under one heading. */
function compare(a: ModelRow, b: ModelRow, sort: Sort | HubSort): number {
  switch (sort) {
    case 'trending':
      return byKey(a.trendingScore, b.trendingScore)
    case 'downloads':
      return byKey(a.downloads, b.downloads)
    case 'updated':
      return byKey(time(a.lastModified), time(b.lastModified))
    case 'size':
      // Smallest first, and memory against memory only: a size on disk is
      // another quantity, so it orders the models that have nothing else.
      return (
        -byKey(a.needBytes, b.needBytes) ||
        (a.needBytes == null && b.needBytes == null ? -byKey(a.bytesOnDisk, b.bytesOnDisk) : 0)
      )
    case 'speed':
      return byKey(a.predicted_decode_tps, b.predicted_decode_tps)
    case 'fits':
      // On disk beats something that has to be pulled first.
      return (a.weightsOn.length ? 0 : 1) - (b.weightsOn.length ? 0 : 1)
    default:
      // The heading is not the verdict here, so the verdict orders the rows.
      return BAND_ORDER.indexOf(band(a)) - BAND_ORDER.indexOf(band(b))
  }
}

/** Rows into the headings of one sort. Under a search, the rows whose name
 *  matched lead their heading. A hub order keeps the verdict headings. */
export function groupRows(rows: ModelRow[], sort: Sort | HubSort, words = ''): Group[] {
  const question: Sort = SORTS.some((s) => s.id === sort) ? (sort as Sort) : 'fits'
  const named = (r: ModelRow) => (words && !nameMatches(r, words) ? 1 : 0)
  const groups = new Map<string, { heading: Heading; rows: ModelRow[] }>()
  for (const r of rows) {
    const heading = headingFor(r, question)
    const g = groups.get(heading.key)
    if (g) g.rows.push(r)
    else groups.set(heading.key, { heading, rows: [r] })
  }
  return [...groups.values()]
    .sort(
      (a, b) =>
        a.heading.rank - b.heading.rank ||
        a.heading.title.localeCompare(b.heading.title, undefined, { sensitivity: 'base' }),
    )
    .map(({ heading: { rank: _rank, ...h }, rows: list }) => ({
      ...h,
      // "On disk" only when every one of them is.
      title: h.band === 'unchecked' && list.some((x) => !x.weightsOn.length) ? 'Not checked' : h.title,
      note: h.note ?? (h.band === 'unserved' ? bandSubtitle(list) : null),
      rows: [...list].sort(
        (x, y) => named(x) - named(y) || compare(x, y, sort) || x.label.localeCompare(y.label),
      ),
    }))
}
