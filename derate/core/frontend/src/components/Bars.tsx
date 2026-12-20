import { useState, type CSSProperties, type MouseEvent } from 'react'
import { segmentAt } from './segmentAt'

export interface Segment {
  key: string
  label: string
  bytes: number
  /** The term the fit gate named as limiting. Marked, not merely coloured. */
  limiting?: boolean
  /** Drawn as this many equal slices of one weight, and still named once. */
  parts?: number
}

interface SegmentBarProps {
  segments: Segment[]
  /** The line the verdict is measured against, and the ONLY one the overrun
   *  test uses. null when nothing measured it -- which draws no fault region
   *  rather than implying everything fits. */
  usable: number | null
  /** A second line drawn behind, for context only: the static ceiling when
   *  `usable` is the live figure. Never used for the overrun test. Two rules
   *  of equal weight read as a range, and repainting past both would put
   *  three colour regions in a bar whose whole thesis is that colour reports
   *  state rather than category. */
  ceiling?: number | null
  height?: number
  /** Given, pointing anywhere on the bar labels the segment under it at once
   *  (its term, its size, and "limiting" when it is), and the bar's
   *  accessible name lists every term with its size. Without it, each
   *  segment has a plain `title`. */
  format?: (bytes: number) => string
}

/** Two lines within this share of the span are the same line, visually. */
const COINCIDENT = 0.01

/** How near, in px, the pointer must be to the budget or ceiling line for the
 *  hover label to name the line rather than the segment under it. */
const LINE_REACH = 2

/** Each segment's start and paint, from one function, so a bar and a key
 *  given the same `usable` paint every term alike. A segment whose end passes
 *  `usable` is fault as a whole; `usable: null` paints no fault at all. */
function paint(
  segments: Segment[],
  usable: number | null,
): { s: Segment; left: number; beyond: boolean; style: CSSProperties }[] {
  const total = segments.reduce((a, s) => a + s.bytes, 0)
  const overruns = usable != null && total > usable
  let run = 0
  return segments.map((s, i) => {
    const left = run
    run += s.bytes
    const beyond = overruns && run > (usable as number)
    return {
      s,
      left,
      beyond,
      style: {
        backgroundColor: beyond ? 'var(--fault)' : 'var(--ink)',
        backgroundImage:
          s.parts && s.parts > 1
            ? `repeating-linear-gradient(to right, transparent 0 calc(${100 / s.parts}% - 1px), var(--panel) calc(${100 / s.parts}% - 1px) ${100 / s.parts}%)`
            : undefined,
        opacity: shade(i, segments.length),
        // The term the fit gate named is outlined, not recoloured: colour
        // in this interface reports state, not category.
        outline: s.limiting ? '1.5px solid var(--ink)' : undefined,
        outlineOffset: s.limiting ? '-1.5px' : undefined,
      },
    }
  })
}

/** Every term with its size, the limiting one named. The swatch is the
 *  segment's own paint, so a term is found in the bar by its weight and its
 *  order, never by a new hue. Drawn once beside however many bars share the
 *  same segments; when those bars have different budgets, pass `usable: null`
 *  so the key claims no over-budget state that only some of them have. */
export function SegmentKey({
  segments,
  usable,
  format,
  label,
}: {
  segments: Segment[]
  usable: number | null
  format: (bytes: number) => string
  /** What these figures are, for a screen reader: say whose number it is. */
  label: string
}) {
  return (
    // role="list" survives a caller laying the items out inline with
    // `display: contents`, which drops a bare <ul>'s list semantics.
    <ul className="segkey" role="list" aria-label={label}>
      {paint(segments, usable).map(({ s, style }) => (
        <li key={s.key} className={s.limiting ? 'unit limiting' : 'unit'}>
          <span aria-hidden className="segkey-swatch" style={style} />
          <span className="segkey-term">{s.label}</span>
          <span className="mono">{format(s.bytes)}</span>
          {s.limiting ? <span>limiting</span> : null}
        </li>
      ))}
    </ul>
  )
}

/** The memory breakdown, drawn proportionally against the line the verdict
 *  used. Everything past that line is over budget and is drawn in fault. */
export function SegmentBar({ segments, usable, ceiling, height = 22, format }: SegmentBarProps) {
  const total = segments.reduce((a, s) => a + s.bytes, 0)
  // Scale so the total and both lines are always on screen. When the total
  // overruns, the line sits partway across and the overrun is visible.
  const span = Math.max(total, usable ?? 0, ceiling ?? 0) * 1.02
  const pct = (b: number) => `${(b / span) * 100}%`
  // Suppress a ceiling at or below the live line, or close enough to it that
  // two rules would render as a smudge.
  const showCeiling =
    ceiling != null &&
    usable != null &&
    ceiling > usable &&
    (ceiling - usable) / span > COINCIDENT
  const cells = paint(segments, usable)
  const name = (s: Segment) => `${s.label}${format ? ` ${format(s.bytes)}` : ''}${s.limiting ? ' (limiting)' : ''}`
  // The two lines say what they are, as their titles do on a bar without
  // `format`: the hover surface sits over them, so it has to name them too.
  const lines = format
    ? [
        usable != null ? { at: usable, text: `measured against ${format(usable)}` } : null,
        showCeiling ? { at: ceiling as number, text: `ceiling on idle hardware ${format(ceiling as number)}` } : null,
      ].filter((l): l is { at: number; text: string } => l != null)
    : []
  // Only WHERE the pointer is is state. What it names is worked out on every
  // render from the bar as it is now: free memory is re-read every couple of
  // seconds, and a label resolved at the last mouse move would keep showing
  // a number the bar beside it no longer says.
  const [pointer, setPointer] = useState<{ x: number; width: number } | null>(null)
  const point = (e: MouseEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect()
    setPointer({ x: e.clientX - r.left, width: r.width })
  }
  const hot = (() => {
    if (!format || !pointer) return null
    const { x, width } = pointer
    const named = segmentAt(cells.map(({ s, left }) => ({ left, bytes: s.bytes })), span, width, x).flatMap(
      (i) => cells[i] ?? [],
    )
    const line = lines.find((l) => Math.abs((l.at / span) * width - x) <= LINE_REACH)
    const parts = named.map(
      (c) =>
        `${c.s.label} ${format(c.s.bytes)}${c.s.limiting ? ' · limiting' : ''}${c.beyond ? ' · over budget' : ''}`,
    )
    // A line and the term under it are both named, so neither hides the other.
    if (line) parts.push(line.text)
    if (!parts.length) return null
    const first = named[0]
    const last = named[named.length - 1]
    const at = line ? line.at : first && last ? (first.left + last.left + last.s.bytes) / 2 : 0
    return { at, text: parts.join(' · ') }
  })()

  return (
    <div>
      <div
        role={format ? 'img' : undefined}
        aria-label={
          format
            ? [
                ...cells.map(({ s, beyond }) => `${name(s)}${beyond ? ' (over budget)' : ''}`),
                ...lines.map((l) => l.text),
              ].join(', ')
            : undefined
        }
        style={{
          position: 'relative',
          height,
          background: 'var(--panel-recessed)',
          border: '1px solid var(--rule)',
        }}
      >
        {cells.map(({ s, left, style }) => (
          <div
            key={s.key}
            // With `format` the label below answers at once; a native title
            // as well would put a second, slower copy on top of it.
            title={format ? undefined : name(s)}
            style={{
              position: 'absolute',
              left: pct(left),
              width: pct(s.bytes),
              top: 0,
              bottom: 0,
              borderRight: '1px solid var(--panel)',
              ...style,
            }}
          />
        ))}
        {/* The static ceiling, behind the blocks: a hairline the segments
            paint over reads as "the old ceiling, now covered", which is what
            it is. Weight and dash separate the two lines, never hue. */}
        {showCeiling ? (
          <div
            style={{
              position: 'absolute',
              left: pct(ceiling as number),
              top: 0,
              bottom: 0,
              width: 0,
              borderLeft: '1px dashed var(--ink-muted)',
              zIndex: 'var(--z-base)',
            }}
            title="ceiling on idle hardware"
          />
        ) : null}
        {/* The line the verdict actually used. */}
        {usable != null ? (
          <div
            style={{
              position: 'absolute',
              left: pct(usable),
              top: 'calc(-1 * var(--space-4))',
              bottom: 'calc(-1 * var(--space-4))',
              width: 0,
              borderLeft: '2px solid var(--ink)',
              zIndex: 'var(--z-sticky)',
            }}
            title="the memory this verdict was measured against"
          />
        ) : null}
        {/* One pointer surface over the whole bar, taller than it, so a thin
            bar is easy to point at and the nearest term is named. */}
        {format ? <div className="segbar-hit" onMouseMove={point} onMouseLeave={() => setPointer(null)} /> : null}
        {hot ? (
          // Anchored at what it names and shifted by the same share of its
          // own width, so a label at either end of the bar stays inside it.
          <div
            className="segbar-tip"
            aria-hidden
            style={{ left: pct(hot.at), transform: `translateX(-${pct(hot.at)})` }}
          >
            {hot.text}
          </div>
        ) : null}
      </div>
    </div>
  )
}

/** Segments are one colour at descending weight. Memory terms are not
 *  categories that deserve colour; colour is reserved for state. */
function shade(i: number, n: number): number {
  if (n <= 1) return 0.85
  return 0.85 - (i / (n - 1)) * 0.55
}

interface ProportionProps {
  /** 0..1, or null when there is no reading -- a null renders a dashed
   *  outline with NO fill, visually distinct from a genuine 0% (empty but
   *  solid track). A missing value must never be pixel-identical to zero. */
  value: number | null
  width?: number | string
  height?: number
  tone?: 'ink' | 'live' | 'warn' | 'fault' | 'muted'
  label: string
}

/** A single proportion. Used for a node's memory fill and a routing share, so
 *  an unequal split is visible rather than mysterious. */
export function ProportionBar({
  value,
  width = '100%',
  height = 4,
  tone = 'ink',
  label,
}: ProportionProps) {
  const color =
    tone === 'ink'
      ? 'var(--ink)'
      : tone === 'muted'
        ? 'var(--ink-muted)'
        : `var(--${tone})`
  return (
    <div
      role="img"
      aria-label={label}
      title={label}
      style={{
        width,
        height,
        background: value == null ? 'transparent' : 'var(--panel-recessed)',
        border: value == null ? '1px dashed var(--rule)' : '1px solid var(--rule)',
        position: 'relative',
      }}
    >
      {value != null ? (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            right: `${(1 - Math.max(0, Math.min(1, value))) * 100}%`,
            background: color,
          }}
        />
      ) : null}
    </div>
  )
}
