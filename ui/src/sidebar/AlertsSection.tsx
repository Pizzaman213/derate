import type { AlertsReport } from '../api/types'
import { useAlerts, useCluster, useRouting, useTopology } from '../state/resources'
import { useMetrics } from '../state/metrics'
import { nodeLive } from '../state/live'
import { fromState, nodeName } from '../state/names'
import { alertRows, countLabel, derivedAlertRows } from './alerts'
import { Lamp } from '../components/Lamp'
import { Verbatim } from '../components/Verbatim'

/** What is wrong right now.
 *
 *  First in the rail, above the roster. The rail's README says "the order is
 *  an argument, not a layout preference", and the argument here is that
 *  "something is wrong" outranks "here are the machines".
 *
 *  It renders only when there is something wrong — the same rule
 *  `ActivitySection` follows and for the same reason: a permanent "Nothing is
 *  wrong." line beneath four sections that already describe a settled cluster
 *  makes the rail worse, and the section appearing IS the signal.
 *
 *  Every sentence goes through `Verbatim`. These are the fit gate's and
 *  `admission_block`'s own words, and the rule is that they are never
 *  truncated, re-cased or summarised.
 */
export function AlertsSection() {
  const alerts = useAlerts()
  const cluster = useCluster()
  const topology = useTopology()
  const routing = useRouting()
  const { frame, stale } = useMetrics()

  // The server's rows first (they carry `since` and counts), then the ones the
  // rail can fold from the wire it already reads. Same row shape, same render.
  const rows = [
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

  if (rows.length === 0) return null

  return (
    <section>
      <h2>Wrong now</h2>
      <div style={{ display: 'grid', gap: 'var(--space-12)' }}>
        {rows.map((row) => (
          <div key={row.key} style={{ display: 'grid', gap: 2 }}>
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 6 }}>
              <Lamp signal={row.severity} label={`${row.title}: ${row.severity}`} />
              <span className="label">{row.title}</span>
            </div>
            <Verbatim text={row.detail} size="label" />
            {row.evidence ? <Verbatim text={row.evidence} size="label" /> : null}
            <div className="unit">
              {row.sinceLabel}
              {countLabel(row) ? ` · ${countLabel(row)}` : ''}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}
