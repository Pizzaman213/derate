/** Reading a series at a moment, for the sparklines' scrub. No DOM. */

export interface Pt {
  t: number
  v: number | null
}

/** The point nearest `frac` (0 = oldest, 1 = newest) along the series' own
 *  time span -- by TIME, not by index, because a gap in the archive must not
 *  squeeze the axis. `null` for fewer than one real point. */
export function pointAt(points: Pt[], frac: number): Pt | null {
  const real = points.filter((p) => p.v != null)
  if (real.length === 0) return null
  const t0 = real[0]!.t
  const t1 = real[real.length - 1]!.t
  const target = t0 + Math.min(1, Math.max(0, frac)) * (t1 - t0)
  return real.reduce((a, b) => (Math.abs(b.t - target) < Math.abs(a.t - target) ? b : a))
}

/** The last real value. What a card shows when nobody is scrubbing. */
export function latest(points: Pt[]): Pt | null {
  for (let i = points.length - 1; i >= 0; i -= 1) if (points[i]!.v != null) return points[i]!
  return null
}
