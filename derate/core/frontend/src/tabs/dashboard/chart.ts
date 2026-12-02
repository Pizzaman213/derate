import type { HistoryEnvelope } from '../../api/types'
import type { TelemetryPoint } from '../../state/useTelemetry'

// The arithmetic behind every chart, kept out of React and out of uPlot so
// that `chart.check.mjs` can run it in node. There is no UI test runner here,
// so the rule is the same as routes.ts: the part that can be
// wrong silently is the part that gets verified.
//
// Three things in this file are the reason it exists at all:
//
//   1. `align` NEVER interpolates. A timestamp one series has and another
//      does not yields a null in the second, and uPlot lifts the pen on a
//      null. This is the same promise `useTelemetry.push` makes about the
//      live ring and `history.nodeSeries` makes about the archive, and it now
//      survives being handed to a third-party renderer.
//
//   2. `yRange` refuses to auto-fit a bounded quantity. The old hand-rolled
//      chart scaled every series to its own min..max, so a memory series that
//      sat between 61% and 63% filled the full height of the box and read as
//      an event. A percentage is drawn against 0..100 because that is what a
//      percentage MEANS; a rate is drawn from zero because the ratio between
//      two moments is the thing a rate chart is read for.
//
//   3. `gapSpans` turns the envelope's known holes into geometry. A flat line
//      has two causes -- the machine was idle, or the rows were never
//      collected -- and until now the difference was a paragraph underneath
//      rather than a mark on the drawing.

/** How a series' vertical axis should be chosen. Inferred from the unit by
 *  `kindFor` so the existing call sites get the fix without being rewritten,
 *  overridable per chart where the unit is not enough. */
export type YKind = 'percent' | 'rate' | 'span'

export interface Bounds {
  mn: number
  mx: number
  /** Real samples behind the line, not points in the window: a window that has
   *  been running ten seconds says ten, and a window that is half holes says
   *  how many rows actually arrived. */
  n: number
  last: number | null
}

export interface Range {
  min: number
  max: number
}

/** uPlot's `AlignedData`: one ascending x column, then one column per series,
 *  every column the same length. */
export type Columns = [number[], ...(number | null)[][]]

export interface GapSpan {
  from: number
  to: number
  reason: string
}

function real(v: number | null | undefined): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

/** Min, max, count and latest across every REAL value. Nulls are skipped here
 *  and only here -- they are still points, they simply have no magnitude to
 *  contribute to an extent. Returns null when nothing was ever measured, which
 *  the caller renders as "no samples yet" rather than as a flat line at zero. */
export function bounds(points: TelemetryPoint[]): Bounds | null {
  let mn = Infinity
  let mx = -Infinity
  let n = 0
  let last: number | null = null
  for (const p of points) {
    const v = real(p.v)
    if (v == null) continue
    if (v < mn) mn = v
    if (v > mx) mx = v
    n += 1
    last = v
  }
  if (n === 0) return null
  return { mn, mx, n, last }
}

/** Merges N series onto one strictly-ascending timestamp column.
 *
 *  uPlot requires a single shared, ascending x and will misdraw rather than
 *  complain if handed anything else, so the ascent is produced here rather
 *  than assumed of the caller. The archive returns rows in whatever order the
 *  query gave them and the live ring appends, so neither is trusted.
 *
 *  A timestamp that one series carries and another does not becomes a null in
 *  the second -- never a carried-forward value and never an interpolation.
 *  "Sampled and had nothing to say" and "never sampled" both draw as the hole
 *  they are; which of the two it was is the envelope's job to say, not the
 *  line's. */
export function align(series: TelemetryPoint[][]): Columns {
  const stamps = new Set<number>()
  const byTime: Map<number, number | null>[] = []
  for (const s of series) {
    const m = new Map<number, number | null>()
    for (const p of s) {
      if (!Number.isFinite(p.t)) continue
      stamps.add(p.t)
      // Last write wins on a duplicate timestamp. Two rows at one instant is
      // not a thing the archive should produce, but a duplicated x makes uPlot
      // draw backwards, so it is collapsed rather than passed through.
      m.set(p.t, real(p.v))
    }
    byTime.push(m)
  }
  const xs = [...stamps].sort((a, b) => a - b)
  const cols = byTime.map((m) => xs.map((t) => (m.has(t) ? m.get(t)! : null)))
  return [xs, ...cols] as Columns
}

/** The default axis rule for a unit. `%` is bounded by definition, `°C` has no
 *  meaningful zero (a chart of core temperature drawn from 0 is 60% empty),
 *  and everything else in this product -- W, tok/s, ms, reqs -- is a rate or a
 *  count, where zero is the only honest floor. */
export function kindFor(unit: string): YKind {
  if (unit === '%') return 'percent'
  if (unit === '°C') return 'span'
  return 'rate'
}

/** The narrowest range a `span` axis is allowed to show, in that axis' own
 *  units. Without a floor, a thermally boring hour of 47.0-47.4 degrees is
 *  stretched to the full height of the box and reads as a thermal event. */
const SPAN_FLOOR = 10

/** Headroom above the top sample so the peak is not welded to the frame. */
const PAD = 0.08

export function yRange(kind: YKind, b: Bounds | null): Range {
  if (kind === 'percent') return { min: 0, max: 100 }
  if (!b) return { min: 0, max: 1 }

  if (kind === 'rate') {
    // A rate that has only ever been zero still needs a height, or uPlot
    // divides by a zero-span scale. One unit, so the flat line sits on the
    // floor where it belongs rather than through the middle of the box.
    if (b.mx <= 0) return { min: 0, max: 1 }
    return { min: 0, max: b.mx * (1 + PAD) }
  }

  const span = b.mx - b.mn
  if (span >= SPAN_FLOOR) {
    const pad = span * PAD
    return { min: b.mn - pad, max: b.mx + pad }
  }
  const mid = (b.mn + b.mx) / 2
  return { min: mid - SPAN_FLOOR / 2, max: mid + SPAN_FLOOR / 2 }
}

/** The envelope's known holes, clipped to what the chart is actually drawing.
 *
 *  A gap wholly outside the window is dropped rather than clamped to its edge:
 *  a marker hard against the frame reads as "the data stops here", which is
 *  the claim `truncated` makes and this one does not. */
export function gapSpans(
  env: Pick<HistoryEnvelope, 'gaps'> | null | undefined,
  x0: number,
  x1: number,
): GapSpan[] {
  if (!env || !env.gaps || x1 <= x0) return []
  const out: GapSpan[] = []
  for (const g of env.gaps) {
    const from = Math.max(g.from_ts, x0)
    const to = Math.min(g.to_ts, x1)
    if (!(to > from)) continue
    out.push({ from, to, reason: g.reason })
  }
  return out.sort((a, b) => a.from - b.from)
}

/** Which gap, if any, an instant falls inside. Drives the hover readout: over
 *  a hole the chart says why the rows are missing instead of showing the
 *  nearest value from the far side of it. */
export function gapAt(spans: GapSpan[], t: number): GapSpan | null {
  for (const s of spans) {
    if (t >= s.from && t <= s.to) return s
  }
  return null
}

/** A lone sample's dot, in CSS px: the chart pack's isolated point is r=3. */
export const DOT_PX = 6

/** The narrowest run, in CSS pixels, that is left to the line. The same as a
 *  dot on purpose: a run just past a smaller threshold was drawn as a 1.5 px
 *  dash, less visible than the single hour beside it that got a dot. */
export const MIN_RUN_PX = DOT_PX

/** Which samples need a dot because a line cannot show them.
 *
 *  A null lifts the pen, which is the rule, and the trace hides its points so
 *  a dense series is a line rather than a string of beads. Taken together, a
 *  sample with no neighbour drew NOTHING: there is no line to draw from it and
 *  its point was off. A run of two or three is no better once a window is
 *  wide: 721 hourly buckets in a 205 px plot is 0.3 px a bucket, so a three-
 *  hour burst of traffic was a line a third of a pixel long. That is how a
 *  usage chart came to say 847 ms in its readout above an empty box.
 *
 *  So every sample in a run (a stretch with no nulls) narrower than `minPx`
 *  is dotted, and the rest are left to the line. An isolated sample is the
 *  zero-width case -- the same rule the chart pack draws by
 *  (`.omp/charts/types/_shared/TrendA.ts::isolated`). A hole is still a hole:
 *  nothing here joins across one.
 *
 *  `pxPerUnit` is pixels per unit of x. A scale that is zero or not finite
 *  (one timestamp, or no width measured yet) counts every run as zero wide,
 *  which dots every sample rather than hiding them.
 *
 *  `skipZero` is for a count, where 0 is the floor the line already draws
 *  rather than a reading: dotting it marks empty hours -- the ones between
 *  unpriced hours on a cost chart, say -- as if something happened in them.
 *  Off by default, because elsewhere a lone 0 (0% acceptance) is a reading. */
export function dotted(
  xs: ArrayLike<number>,
  ys: ArrayLike<number | null | undefined>,
  pxPerUnit: number,
  minPx: number = MIN_RUN_PX,
  skipZero = false,
): number[] {
  const out: number[] = []
  const n = Math.min(xs.length, ys.length)
  let i = 0
  while (i < n) {
    if (real(ys[i]) == null) {
      i += 1
      continue
    }
    let j = i
    while (j + 1 < n && real(ys[j + 1]) != null) j += 1
    const width = (xs[j]! - xs[i]!) * pxPerUnit
    if (!(Number.isFinite(width) && width >= minPx)) {
      for (let k = i; k <= j; k += 1) if (!(skipZero && ys[k] === 0)) out.push(k)
    }
    i = j + 1
  }
  return out
}

/** A cheap content signature for a series, used as a memo key.
 *
 *  The arrays here are rebuilt on every render -- `nodeSeries` and `depSeries`
 *  map fresh over their rows each time -- so array identity says nothing about
 *  whether the DATA moved. Realigning on identity would rebuild the columns
 *  and push a full canvas redraw on every mouse move across the crosshair.
 *
 *  Every value goes into the key (FNV-1a over its text), not just the two
 *  ends. Reading only the ends assumed a window only ever grows at the end or
 *  is replaced wholesale, and the usage poll breaks that: a closed bucket in
 *  the middle fills in or changes once its rollup lands, the y range moved to
 *  the new maximum, and the old trace was drawn under it. A few hundred values
 *  hashed per render is far cheaper than the canvas redraw a stale key avoids.
 *  `chart.check.mjs` pins the cases that must change the key. */
export function seriesKey(points: TelemetryPoint[]): string {
  const n = points.length
  if (n === 0) return '0'
  let h = 0x811c9dc5
  for (const p of points) {
    const s = `${p.t}=${p.v ?? 'x'};`
    for (let i = 0; i < s.length; i += 1) {
      h ^= s.charCodeAt(i)
      h = Math.imul(h, 0x01000193)
    }
  }
  return `${n}:${points[0]!.t}:${points[n - 1]!.t}:${(h >>> 0).toString(36)}`
}
