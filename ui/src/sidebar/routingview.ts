/** What the routing section draws, with no DOM in it. */

import type { RouteTarget } from '../api/types'

/** Each target's SHARE of completed requests, 0..1, or `null` when nothing has
 *  completed anywhere yet. Observed, not configured: the configured number is
 *  `target.weight`, and putting both on one row is the point -- a policy that
 *  says 50/50 while traffic goes 90/10 is the thing to see. */
export function observedShares(targets: RouteTarget[]): Map<string, number | null> {
  const done = (t: RouteTarget) => t.counters?.completed ?? 0
  const total = targets.reduce((n, t) => n + done(t), 0)
  return new Map(targets.map((t) => [t.target_id, total > 0 ? done(t) / total : null]))
}

/** One line replaces the whole section when there is nothing to route. */
export function isSingleTarget(targets: RouteTarget[]): boolean {
  return targets.length <= 1
}

/** `mean_duration_s` -- a mean, and labelled one. The wire carries no p50 per
 *  target, and calling a mean a median is the sort of thing this rail does not
 *  do. */
export function meanLabel(t: RouteTarget): string | null {
  const s = t.counters?.mean_duration_s
  return s == null ? null : s < 1 ? `${Math.round(s * 1000)} ms mean` : `${s.toFixed(1)} s mean`
}
