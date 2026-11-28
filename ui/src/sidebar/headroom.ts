/** What a node card says about the room it has left, with no DOM in it.
 *
 *  Pure so `headroom.check.mjs` can bundle it (`platform: 'neutral'`). Every
 *  number here is arithmetic over two wire values -- the live used share and
 *  the profile's addressable bytes -- or a row the capacity walk already
 *  computed. Nothing is estimated: a node with no reading says so.
 */

const GiB = 1024 ** 3

export interface Headroom {
  usedPct: number
  freeBytes: number
}

export function headroom(usedPct: number | null, totalBytes: number): Headroom | null {
  if (usedPct == null || !Number.isFinite(usedPct) || !(totalBytes > 0)) return null
  const used = Math.min(100, Math.max(0, usedPct))
  return { usedPct: used, freeBytes: totalBytes * (1 - used / 100) }
}

export function gibLabel(bytes: number): string {
  const g = bytes / GiB
  return `${g >= 100 ? g.toFixed(0) : g.toFixed(1)} GiB`
}

/** The slice of a capacity row this reads. */
export interface FitRow {
  model_id: string
  label: string
  total_params: number
  dtype: string | null
  total: number | null
  fits: boolean
}

/** The biggest model the capacity walk says fits whose estimated need is no
 *  more than what is free HERE. `null` when none does -- including when no row
 *  carries a total, which is "not known", never "fits everything". */
export function largestThatFits(rows: FitRow[], freeBytes: number): FitRow | null {
  let best: FitRow | null = null
  for (const r of rows) {
    if (!r.fits || r.total == null || r.total > freeBytes) continue
    if (best == null || r.total_params > best.total_params) best = r
  }
  return best
}

export type FitChip = 'launch-ready' | 'wont-fit'

/** Whether the model the rail is about can go on this node right now. `null`
 *  (no chip) when either side is unknown -- a chip that guesses would be the
 *  one thing on the card the fit gate did not say. */
export function fitChip(row: FitRow | null, freeBytes: number | null): FitChip | null {
  if (!row || row.total == null || freeBytes == null) return null
  return row.fits && row.total <= freeBytes ? 'launch-ready' : 'wont-fit'
}

export function headroomLine(h: Headroom | null, best: FitRow | null): string {
  if (!h) return 'no memory reading'
  const base = `${Math.round(h.usedPct)}% used · ${gibLabel(h.freeBytes)} free`
  return best ? `${base} · fits ${best.label}${best.dtype ? ` at ${best.dtype}` : ''}` : base
}
