// The apps on the Cluster tab's canvas: one block per app, wired from API
// Output because each is a CLIENT of /v1 -- it calls the cluster with a key of
// its own -- never a target the router sends to. These are the sentences its
// block and its wire say, pure and React-free so clients.check.mjs can pin
// them. The block's day of traffic comes from the app key's usage rollups
// (`usage` on the topology's app entry; `null` there means usage is not
// recorded, a different answer from zero). The wire's rate is live: the
// metrics frame's `keys`, the gateway's own count for that key.

import type { AppUsage, TopologyApp } from '../../api/appsTypes'
import type { MetricsKeyFrame, Topology } from '../../api/types'
import { fmtUnit } from '../../format'
import { agoText, count } from '../keys/rows'

const hours = (s: number) => `${Math.round(s / 3600)}h`

/** The day's traffic: "24h: 1,204 req · 3,100,220 in / 412,009 out". */
export function usageLine(u: AppUsage | null): string {
  if (u === null) return 'usage not recorded (telemetry off)'
  return `${hours(u.window_s)}: ${count(u.requests)} req · ${count(u.tokens_in)} in / ${count(u.tokens_out)} out`
}

/** The live rate the app's key is drawing, from the metrics frame's
 *  `keys`: the gateway's own count over its rate window. 0 when the key drew
 *  nothing in it (the frame lists only keys that did) or the app has no key
 *  -- a still wire, never an invented rate. The caller greys or stills it
 *  while the stream is down. */
export function clientTokensPerSec(
  keys: readonly MetricsKeyFrame[] | null | undefined,
  keyId: string | null | undefined,
): number {
  if (!keyId) return 0
  const tps = keys?.find((k) => k.key_id === keyId)?.tokens_per_sec
  return tps != null && Number.isFinite(tps) && tps > 0 ? tps : 0
}

/** The wire's label: the live rate while the app is drawing tokens,
 *  "42.0 tok/s", and nothing at all while it is idle. */
export function clientWireLabel(tps: number): string | null {
  return tps > 0 ? fmtUnit(tps, 1, 'tok/s') : null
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
