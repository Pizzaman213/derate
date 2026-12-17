// What the Cluster tab's list says about a block: pure and React-free, so
// clusterList.check.mjs can pin it. The blocks are doc.ts's own, the same ones
// the canvas draws, so the two views cannot disagree about what exists.

import type { RouteTarget } from '../../api/types'
import { takes, type BalancerTarget, type MachineRow, type ProviderRow, type Signal } from './doc'

export interface Lit {
  value: Signal
  label: string
}

export function machineSignal(b: { title: string; signal: Signal }): Lit {
  const word = b.signal === 'live' ? 'healthy' : b.signal === 'warn' ? 'degraded' : 'unreachable'
  return { value: b.signal, label: `${b.title} is ${word}` }
}

export function modelSignal(r: Pick<MachineRow, 'title' | 'signal'>): Lit {
  const word = r.signal === 'live' ? 'admitting' : r.signal === 'warn' ? 'not admitting' : 'failed'
  return { value: r.signal, label: `${r.title}: ${word}` }
}

/** What else a model's line says after its served name. */
export function modelLine(r: Pick<MachineRow, 'title' | 'served' | 'rank' | 'span' | 'mtp' | 'pending'>): string {
  return [
    r.served === r.title ? null : r.served,
    r.span,
    r.rank ? `rank ${r.rank.k} of ${r.rank.n}` : null,
    r.mtp,
    r.pending === 'relaunch' ? 'relaunch pending' : r.pending === 'stop' ? 'stops on Save' : null,
  ]
    .filter(Boolean)
    .join(' · ')
}

/** Whether a set of targets is answering: green only when every one the router
 *  knows admits, amber when some do, red when none does, and no claim at all
 *  when the router holds none. Red and not amber for none: one target that is
 *  closed still leaves the others, a name with none open answers nobody. */
export function targetsSignal(name: string, targets: readonly (RouteTarget | null)[]): Lit {
  const known = targets.filter((t): t is RouteTarget => t != null)
  const up = known.filter(takes).length
  if (known.length === 0) return { value: 'idle', label: `${name}: no target yet` }
  if (up === known.length) return { value: 'live', label: `${name}: every target admitting` }
  return up > 0
    ? { value: 'warn', label: `${name}: ${up} of ${known.length} targets admitting` }
    : { value: 'fault', label: `${name}: no target admitting` }
}

/** A load balancer that is not answering under its name yet, or will not be
 *  after Save; null when there is nothing to say. */
export function splitState(b: { removing?: boolean; draft: boolean }): string | null {
  return b.removing ? 'removed on Save' : b.draft ? 'not served yet' : null
}

export function modelCount(n: number): string {
  return n === 1 ? '1 model' : `${n} models`
}

/** "1 local · 2 cloud targets". */
export function targetCount(targets: readonly Pick<BalancerTarget, 'kind'>[]): string {
  if (targets.length === 0) return 'no targets'
  const local = targets.filter((t) => t.kind === 'local').length
  const cloud = targets.length - local
  const parts = [local ? `${local} local` : null, cloud ? `${cloud} cloud` : null].filter(Boolean)
  return `${parts.join(' · ')} target${targets.length === 1 ? '' : 's'}`
}

/** One target's own line: its share, then why it is not taking requests, in
 *  the router's words. */
export function targetLine(t: BalancerTarget, share: number | undefined): string {
  const state =
    t.live === null
      ? 'not routed yet'
      : takes(t.live)
        ? 'admitting'
        : t.live.admission_blocks?.length
          ? `not admitting: ${t.live.admission_blocks.join(', ')}`
          : t.live.healthy
            ? 'not admitting'
            : 'unhealthy'
  return [share != null ? `${share}% share` : null, state, t.pending === 'remove' ? 'removed on Save' : null].filter(Boolean).join(' · ')
}

/** A provider's rows, as the router sees them: a model it does not route yet
 *  is counted in none of the figures. */
export function providerTargets(rows: readonly ProviderRow[], routing: readonly { targets: RouteTarget[] }[]): (RouteTarget | null)[] {
  const all = new Map(routing.flatMap((r) => r.targets).map((t) => [t.target_id, t]))
  return rows.map((r) => all.get(r.target_id) ?? null)
}
