// The apps on the Cluster tab's canvas: one block per app, wired from API
// Output because each is a CLIENT of /v1 -- it calls the cluster with a key of
// its own -- never a target the router sends to. These are the sentences its
// block and its wire say, pure and React-free so clients.check.mjs can pin
// them. The figures come from the app key's usage rollups (`usage` on the
// topology's app entry); `null` there means usage is not recorded, which is a
// different answer from zero.

import type { AppUsage, TopologyApp } from '../../api/appsTypes'
import type { Topology } from '../../api/types'
import { agoText, count } from '../keys/rows'

const hours = (s: number) => `${Math.round(s / 3600)}h`

/** The day's traffic: "24h: 1,204 req · 3,100,220 in / 412,009 out". */
export function usageLine(u: AppUsage | null): string {
  if (u === null) return 'usage not recorded (telemetry off)'
  return `${hours(u.window_s)}: ${count(u.requests)} req · ${count(u.tokens_in)} in / ${count(u.tokens_out)} out`
}

/** The wire's label: tokens in the recent window, "12,400 tok · 2h"; null
 *  when usage is not recorded, so the wire does not claim a zero. */
export function clientWireLabel(u: AppUsage | null): string | null {
  if (u === null) return null
  return `${count(u.recent_tokens)} tok · ${hours(u.recent_s)}`
}

/** The rate the wire's particles run at: the recent window's tokens over
 *  its length -- measured, averaged, never made up. 0 when unknown, so an
 *  app with no recorded usage draws a still wire like a model with none. */
export function clientTokensPerSec(u: AppUsage | null): number {
  return u === null || u.recent_s <= 0 ? 0 : u.recent_tokens / u.recent_s
}

/** "last call 4m ago", or "never called". */
export function lastCallText(lastUsedAt: number | null, now: number): string {
  return lastUsedAt === null ? 'never called' : `last call ${agoText(lastUsedAt, now)}`
}

/** Every app on every node's topology entry (in practice the coordinator's),
 *  once each, in the order the topology lists them, with the machine's names
 *  (address, hostname) for Open's other-host rule. */
export function appsOf(t: Pick<Topology, 'nodes'>): { app: TopologyApp; node: string; hosts: string[] }[] {
  const seen = new Set<string>()
  const out: { app: TopologyApp; node: string; hosts: string[] }[] = []
  for (const n of t.nodes) {
    for (const app of n.apps ?? []) {
      if (seen.has(app.id)) continue
      seen.add(app.id)
      out.push({ app, node: n.node_id, hosts: [n.address, n.hostname].filter((h): h is string => !!h) })
    }
  }
  return out
}
