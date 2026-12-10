// Which segments of a SegmentBar the pointer means. Pure, so
// segmentAt.check.mjs can drive it without a browser.

/** How near, in px, the pointer must be to a segment to name it. A 147 MiB
 *  term on a 120 GiB card is under a pixel wide; it still has to be found. */
export const REACH = 4

/** The pointer's resolution: browsers report it in whole CSS pixels, so a
 *  sliver narrower than this can lie between every position it can take. */
const PIXEL = 1

/** The segments the pointer means, in bar order, at `x` px across a bar
 *  `width` px wide whose segments start at `left` bytes and are `bytes` long
 *  on a scale of `span` bytes:
 *
 *  - every sliver (under REACH px) less than a pixel from the pointer,
 *    together -- slivers side by side cannot each own a whole-pixel pointer
 *    position, so naming one by nearest middle hid the others for good -- and
 *    with them a wide segment the pointer is inside;
 *  - else the wide segment the pointer is on;
 *  - else the one segment within REACH px whose middle is nearest;
 *  - else none.
 *
 *  A zero-byte segment is never named: there is nothing there to point at. */
export function segmentAt(
  cells: { left: number; bytes: number }[],
  span: number,
  width: number,
  x: number,
): number[] {
  if (!(span > 0) || !(width > 0)) return []
  const geo = cells.flatMap(({ left, bytes }, i) => {
    if (!(bytes > 0)) return []
    const a = (left / span) * width
    const b = ((left + bytes) / span) * width
    const gap = x < a ? a - x : x > b ? x - b : 0
    return [{ i, gap, wide: b - a >= REACH, mid: Math.abs(x - (a + b) / 2) }]
  })
  const on = geo.filter((g) => g.wide && g.gap === 0).map((g) => g.i)
  const slivers = geo.filter((g) => !g.wide && g.gap < PIXEL).map((g) => g.i)
  if (slivers.length) return [...on, ...slivers].sort((p, q) => p - q)
  if (on.length) return on
  const near = geo.filter((g) => g.gap <= REACH).sort((p, q) => p.mid - q.mid)[0]
  return near ? [near.i] : []
}
