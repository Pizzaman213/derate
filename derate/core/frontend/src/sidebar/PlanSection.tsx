import { useState } from 'react'
import { useSelection } from '../state/selection'
import { useCluster } from '../state/resources'
import { Disclosure } from '../components/Panel'
import { Verbatim, VerbatimList } from '../components/Verbatim'
import { fmt, planShortFromDegrees } from '../format'
import { PlanDiagram } from './PlanDiagram'
import { runners } from '../tabs/models/rows'

// Ported from mockups-next/js/sidebar.js `sidebar()`'s plan block. The
// mockup's `#whyBox` is hand-written markup keyed on a fixture's `span`/`solo`
// shape; the real deployment carries its own `plan.reason` and
// `plan.rejected`, one sentence each from the planner, so that markup does
// not survive the port -- this renders those two fields verbatim instead.
export function PlanSection() {
  const { selDep } = useSelection()
  const cluster = useCluster()
  const [open, setOpen] = useState(false)

  // The ledger keeps every attempt, so one served name can match several rows.
  // This block says "Nothing is being served" when it finds none, so the one
  // it wants is a live one -- a failed attempt's plan is not what the cluster
  // is running, and showing it here would attribute machines to nobody.
  const named = selDep
    ? (cluster.data?.deployments.filter((d) => d.served_name === selDep) ?? [])
    : []
  const dep = runners(named)[0] ?? null

  if (!dep) {
    return (
      <section>
        <h2>Plan</h2>
        <p className="unit">Nothing is being served.</p>
      </section>
    )
  }

  const plan = dep.plan
  // A one-machine plan has no split to explain and no link to measure: the
  // section would only restate "single node". It appears when the model is
  // actually spread across machines.
  if (plan.node_ids.length <= 1) return null
  // A plan "spans" when it placed the model across more than one node --
  // exactly the case a measured link figure describes. A single-node plan
  // has no inter-node link to report, so the field is dashed rather than
  // showing a stale or unrelated number.
  const spanning = plan.node_ids.length > 1

  return (
    <section>
      <h2>Plan · {dep.served_name}</h2>
      <div className="row">
        <span className="label">{planShortFromDegrees(plan)}</span>
        <span className="mono">{spanning ? `${fmt(plan.measured_link_gbps, 1)} GB/s` : '—'}</span>
      </div>

      <PlanDiagram plan={plan} />

      {/* The planner's sentence is the product, so it is shown by default and
          verbatim; only the rejected alternatives -- the long part -- fold. */}
      <Verbatim text={plan.reason} size="label" />

      {plan.rejected.length > 0 ? (
        <Disclosure summary={`rejected (${plan.rejected.length})`} open={open} onToggle={() => setOpen((o) => !o)}>
          <VerbatimList items={plan.rejected} />
        </Disclosure>
      ) : null}
    </section>
  )
}
