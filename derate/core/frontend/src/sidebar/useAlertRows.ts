import type { AlertsReport } from '../api/types'
import { useAlerts, useCluster, useRouting, useTopology } from '../state/resources'
import { useMetrics } from '../state/metrics'
import { nodeLive } from '../state/live'
import { fromState, nodeName } from '../state/names'
import { alertRows, derivedAlertRows } from './alerts'

/** Everything wrong right now: the server's rows first (they carry `since` and
 *  counts), then the ones the rail can fold from the wire it already reads.
 *  One hook, because the rail lists them and a phone's status button counts
 *  them, and the two must be the same list. */
export function useAlertRows() {
  const alerts = useAlerts()
  const cluster = useCluster()
  const topology = useTopology()
  const routing = useRouting()
  const { frame, stale } = useMetrics()

  return [
    ...alertRows((alerts.data as AlertsReport | null) ?? null, Date.now() / 1000),
    ...derivedAlertRows({
      nodes: (cluster.data?.nodes ?? []).map((n) => ({
        id: n.profile.node_id,
        label: nodeName(fromState(n)),
        memoryUsedPct: nodeLive(n, frame, stale).memory_used_pct,
      })),
      links: (topology.data?.edges ?? []).map((e) => ({ a: e.src, b: e.dst, tuning: e.tuning })),
      deployments: (cluster.data?.deployments ?? []).map((d) => ({
        served_name: d.served_name,
        state: d.state,
        last_error: d.last_error,
      })),
      routing: routing.data ?? [],
    }),
  ]
}
