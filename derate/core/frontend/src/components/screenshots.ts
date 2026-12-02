// The screenshot viewer's decisions, pure and React-free so screenshots.check.mjs
// can bundle them with `platform: 'neutral'`: which image an index lands on,
// what a key does, and the counter.

/** Wraps both ways: past the last is the first, before the first is the last. */
export function wrapIndex(i: number, n: number): number {
  if (n <= 0) return 0
  return ((i % n) + n) % n
}

/** What a key does in the viewer: step back, step forward, or nothing here
 *  (Escape belongs to the Dialog, Tab to its focus trap). Ignored with a
 *  modifier held, so Alt+Left stays the browser's Back. */
export function keyStep(e: { key: string; altKey?: boolean; ctrlKey?: boolean; metaKey?: boolean }): -1 | 1 | 0 {
  if (e.altKey || e.ctrlKey || e.metaKey) return 0
  if (e.key === 'ArrowLeft') return -1
  if (e.key === 'ArrowRight') return 1
  return 0
}

/** "2 of 5"; empty for a single image, where a counter says nothing. */
export function counter(i: number, n: number): string {
  return n > 1 ? `${wrapIndex(i, n) + 1} of ${n}` : ''
}
