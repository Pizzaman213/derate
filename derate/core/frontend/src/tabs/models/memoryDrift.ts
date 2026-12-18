// Whether a verdict is still about the machine as it is, and what it leaves there.
// Pure, so `sizes.check.mjs` can hold the readings still.

import type { FitResult, PlanResponse } from '../../api/types'

/** How far free memory moves before a verdict is taken again. Under it, the
 *  answer is the same one; every program's ordinary churn is under it. */
export const DRIFT_BYTES = 0.5 * 2 ** 30

/** What the planned machines can hand one rank now: the least of them, as the
 *  gate takes it. Null when any is unread, which is not a change. */
export function freeNow(planned: { allocatable: number | null; gpus: { ticked: boolean; allocatable: number | null }[] }[]): number | null {
  const each = planned.map((row) => {
    const cards = row.gpus.filter((g) => g.ticked).map((g) => g.allocatable)
    return cards.length && cards.every((c) => c != null) ? Math.min(...(cards as number[])) : row.allocatable
  })
  return each.length && each.every((v) => v != null) ? Math.min(...(each as number[])) : null
}

/** Whether the verdict and the machine agree, so a later move is a new one. */
export function settled(result: Pick<PlanResponse, 'fit_live'> | null, free: number | null): boolean {
  const judged = result?.fit_live?.usable_per_node
  return judged != null && free != null && Math.abs(free - judged) <= DRIFT_BYTES
}

/** How long a re-plan that did not settle it waits before the next. */
export const ASK_AGAIN_MS = 15_000

/** How long until the plan is due again: 0 is now, null is not at all.
 *  `askedAt` is when it was last asked, null once the two have agreed. A wait
 *  rather than never: an answer can be overtaken by memory moving back, and the
 *  page would then offer Serve on memory that has gone. */
export function askIn(result: Pick<PlanResponse, 'fit_live'> | null, free: number | null, askedAt: number | null, now: number): number | null {
  if (result?.fit_live?.usable_per_node == null || free == null || settled(result, free)) return null
  return askedAt == null ? 0 : Math.max(0, askedAt + ASK_AGAIN_MS - now)
}

/** What a planned machine has left once this plan is on it, from the gate's own
 *  headroom, so a row cannot say "short" under a verdict that says "Fits".
 *  `judged` is that machine's figure in the memory report the plan was taken
 *  with; the binding machine's is the gate's budget itself. */
export function leftOn(fit: Pick<FitResult, 'headroom' | 'usable_per_node'>, judged: number | null): number {
  return judged == null ? fit.headroom : fit.headroom + Math.max(0, judged - fit.usable_per_node)
}
