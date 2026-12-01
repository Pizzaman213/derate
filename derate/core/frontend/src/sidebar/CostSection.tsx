import type { RouteTarget, TopologyDeployment } from '../api/types'
import type { SafeMetricsFrame } from '../state/useMetrics'
import { useSelection } from '../state/selection'
import { useRouting, useSettings, useTopology } from '../state/resources'
import { useMetrics } from '../state/metrics'
import { compareToRemote, tokensPerJoule, usdPerMtok } from './cost'

// Ported from mockups-next/js/sidebar.js `sidebar()`'s cost block. The mockup
// computes local cost client-side from watts/tok-s/rate because that is the
// only way its fixture can show the provenance line ("from N W at N tok/s");
// the real RouteTarget.cost_per_mtok is computed the same way server-side,
// but from a settings-poll snapshot rather than the live frame, so this keeps
// the same client-side arithmetic against the live metrics stream instead of
// trusting the wire's own number here.
function targetLabel(t: RouteTarget): string {
  if (t.kind === 'local' && t.node_ids && t.node_ids.length > 0) return t.node_ids.join(' + ')
  return t.target_id
}

export function CostSection() {
  const { selDep } = useSelection()
  const routing = useRouting()
  const settings = useSettings()
  const topology = useTopology()
  const { frame } = useMetrics()

  const cfg = selDep ? (routing.data?.find((c) => c.served_name === selDep) ?? null) : null

  if (!cfg) {
    return (
      <section>
        <h2>Cost per Mtok</h2>
        <p className="unit">Nothing is being served.</p>
      </section>
    )
  }

  const rate = settings.data?.electricity_rate_usd_per_kwh ?? 0
  const rateSet = rate > 0

  // The one local target's cost, computed once so the remote rows can say how
  // they compare to it.
  const local = cfg.targets.find((t) => t.kind === 'local')
  const localUsd = local ? localCostOf(local, rate, topology.data?.deployments ?? [], frame) : null
  const remotes = cfg.targets
    .filter((t) => t.kind === 'remote')
    .map((t) => ({ label: targetLabel(t), usd: t.cost_per_mtok ?? null }))
  const cmp = compareToRemote(localUsd, remotes)

  // The electricity rate is set in Settings, not here. Without one a local
  // target has no cost to state, so only providers' published prices show --
  // and when there is nothing to show the section does not appear.
  const visible = rateSet
    ? cfg.targets
    : cfg.targets.filter((t) => t.kind === 'remote' && t.cost_per_mtok != null)
  if (visible.length === 0) return null

  return (
    <section>
      <h2>Cost per Mtok · {cfg.served_name}</h2>
      <div style={{ display: 'grid', gap: 'var(--space-2)' }}>
        {visible.map((t) => (
          <CostRow
            key={t.target_id}
            target={t}
            rate={rate}
            topologyDeployments={topology.data?.deployments ?? []}
            frame={frame}
          />
        ))}
      </div>
      {cmp ? (
        <div className="unit" style={{ marginTop: 'var(--space-6)' }}>
          {cmp.deltaUsd >= 0
            ? `local is $${cmp.deltaUsd.toFixed(3)}/Mtok cheaper than ${cmp.label}`
            : `${cmp.label} is $${Math.abs(cmp.deltaUsd).toFixed(3)}/Mtok cheaper than local`}
        </div>
      ) : null}
    </section>
  )
}

function localCostOf(
  t: RouteTarget,
  rate: number,
  deps: TopologyDeployment[],
  frame: SafeMetricsFrame | null,
): number | null {
  const { watts, tps } = liveFigures(t, deps, frame)
  return usdPerMtok(watts ?? 0, tps ?? 0, rate)
}

function liveFigures(t: RouteTarget, deps: TopologyDeployment[], frame: SafeMetricsFrame | null) {
  const ids = t.node_ids ?? []
  const known = ids.filter((id) => frame?.nodes.find((n) => n.node_id === id)?.power_w != null)
  const watts = known.length === 0 ? null : known.reduce((sum, id) => sum + (frame?.nodes.find((n) => n.node_id === id)?.power_w ?? 0), 0)
  const tps =
    frame?.deployments.find((d) => d.deployment_id === t.target_id)?.tokens_per_sec ??
    deps.find((d) => d.deployment_id === t.target_id)?.tokens_per_sec ??
    null
  return { watts, tps }
}

function CostRow({
  target: t,
  rate,
  topologyDeployments,
  frame,
}: {
  target: RouteTarget
  rate: number
  topologyDeployments: TopologyDeployment[]
  frame: SafeMetricsFrame | null
}) {
  const label = targetLabel(t)

  if (t.kind === 'remote') {
    return (
      <div>
        <div className="row">
          <span>{label}</span>
          <span className="mono">{t.cost_per_mtok != null ? `$${t.cost_per_mtok.toFixed(3)}` : '—'}</span>
        </div>
        <div className="unit" style={{ margin: 'calc(-1 * var(--space-4)) 0 var(--space-6)' }}>published by the provider</div>
      </div>
    )
  }

  const { watts, tps } = liveFigures(t, topologyDeployments, frame)
  const usd = usdPerMtok(watts ?? 0, tps ?? 0, rate)

  if (usd == null || watts == null || tps == null) {
    return (
      <div>
        <div className="row">
          <span>{label}</span>
          <span className="mono">—</span>
        </div>
      </div>
    )
  }

  return (
    <div>
      <div className="row">
        <span>{label}</span>
        <span className="mono">${usd.toFixed(3)}</span>
      </div>
      <div className="unit" style={{ margin: 'calc(-1 * var(--space-4)) 0 var(--space-6)' }}>
        {tps.toFixed(0)} tok/s · {Math.round(watts)} W · {tokensPerJoule(watts, tps)?.toFixed(2)} tok/J · ${rate.toFixed(2)}/kWh
      </div>
    </div>
  )
}
