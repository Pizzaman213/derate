// Which memory terms the pointer names on a SegmentBar, checked against
// `segmentAt.ts` itself.
//
//   node src/components/segmentAt.check.mjs
//
// The Models tab's per-card bar is 8 px tall and a few hundred wide, and a
// real plan has terms that are slivers on it: 147 MiB of activations next to
// 1 GiB of overhead on a 120 GiB card is under a pixel beside four. Hovering
// has to be able to name every term, never a term the pointer is not near,
// and never something that is not there. A wrong name here is a false
// statement about where the memory goes, so it is checked rather than
// eyeballed.

import { load, report } from '../check/harness.mjs'

const { segmentAt, REACH } = await load(import.meta.url, './segmentAt.ts')
const { check, done } = report()

const G = 2 ** 30
/** Segments as SegmentBar lays them out: each starts where the last ended. */
const lay = (gibs) => {
  let run = 0
  return gibs.map((g) => {
    const c = { left: run, bytes: g * G }
    run += g * G
    return c
  })
}
const px = (bytes, span, width) => (bytes / span) * width
const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i])
/** Every term named at some whole-pixel pointer position, at a sub-pixel
 *  offset of the bar -- a browser reports the pointer in whole CSS pixels,
 *  and the bar's left edge lands wherever layout puts it. */
const reachable = (cells, span, width, offset) => {
  const named = new Set()
  for (let x = -REACH; x <= width + REACH; x++) for (const i of segmentAt(cells, span, width, x + offset)) named.add(i)
  return named
}

// The plan from the report: 60.8 GiB weights, 18.1 GiB kv cache, 147 MiB
// activations, 1.0 GiB overhead, on a card drawn to 119.7 GiB * 1.02.
const plan = lay([60.8, 18.1, 147 / 1024, 1.0])
const span = 119.7 * G * 1.02
const W = 520
const mid = (i) => px(plan[i].left + plan[i].bytes / 2, span, W)
const end = (i) => px(plan[i].left + plan[i].bytes, span, W)

check(same(segmentAt(plan, span, W, mid(0)), [0]), 'the middle of weights names weights')
check(same(segmentAt(plan, span, W, mid(1)), [1]), 'the middle of kv cache names kv cache')
check(px(plan[2].bytes, span, W) < 1, 'activations really is a sliver here (under 1 px)')
check(segmentAt(plan, span, W, mid(2)).includes(2), 'pointing at the activations sliver names activations')
check(!segmentAt(plan, span, W, mid(2)).includes(1), '...and not kv cache')
check(same(segmentAt(plan, span, W, mid(3) + 1), [3]), 'inside the 1 GiB overhead names overhead')
check(same(segmentAt(plan, span, W, end(3) + REACH / 2), [3]), 'just past the last term still names it')
check(segmentAt(plan, span, W, end(3) + REACH + 1).length === 0, 'past reach of every term names nothing')
check(segmentAt(plan, span, W, W - 1).length === 0, 'the empty end of the bar names nothing')

// Whole-pixel pointers: the first cut named kv cache on one side of the
// sliver and overhead on the other, and activations never.
for (const offset of [0, 0.25, 0.5, 0.75]) {
  const named = reachable(plan, span, W, offset)
  check([0, 1, 2, 3].every((i) => named.has(i)), `every term can be named at whole pixels (offset ${offset})`)
}

// Inside a wide term, a sliver may share at most the last pixel, never more.
check(same(segmentAt(plan, span, W, end(1) - 1.5), [1]), '1.5 px inside kv cache is kv cache alone')
check(same(segmentAt(plan, span, W, end(1) - 3), [1]), '3 px inside kv cache is kv cache')

// Slivers side by side: the breaker found three in a row always lost the
// middle one, and a VLM layout where `replicated` could never be named.
// Slivers within a pixel of the pointer are named together instead.
for (const [what, gibs, cardGib, width] of [
  ['three slivers in a row', [30.4, 4.5, 0.05, 0.06, 0.07, 1.0], 128, 400],
  ['a VLM with a zero term between slivers', [20, 30, 0.13, 0, 0.08, 1.0], 192, 474],
  ['twin slivers', [50, 0.05, 0.05, 50], 100, 400],
]) {
  const cells = lay(gibs)
  const sp = cardGib * G * 1.02
  for (const offset of [0, 0.25, 0.5, 0.75]) {
    const named = reachable(cells, sp, width, offset)
    const missing = gibs.map((g, i) => (g > 0 && !named.has(i) ? i : null)).filter((i) => i != null)
    check(missing.length === 0, `${what}: every term can be named (offset ${offset}; never: ${missing.join(',') || 'none'})`)
  }
}

// Nothing to point at.
check(!segmentAt(lay([0, 10]), 20 * G, 200, 0).includes(0), 'a zero-byte term is never named')
check(segmentAt([], G, 200, 10).length === 0, 'no segments names nothing')
check(segmentAt(plan, 0, W, 10).length === 0, 'a zero span names nothing rather than dividing by zero')
check(segmentAt(plan, span, 0, 0).length === 0, 'a bar with no width names nothing')

done()
