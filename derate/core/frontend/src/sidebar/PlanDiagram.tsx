import type { ParallelismPlan } from '../api/types'
import { fmt } from '../format'

/** A plan drawn as boxes: one per node, joined by an edge that carries the
 *  MEASURED link figure -- the number the planner decided on. DOM, not SVG, so
 *  it takes the tokens like everything else; the degree sits on each box. */
export function PlanDiagram({ plan }: { plan: ParallelismPlan }) {
  const degrees = [
    plan.tensor_parallel > 1 ? `TP${plan.tensor_parallel}` : null,
    plan.pipeline_parallel > 1 ? `PP${plan.pipeline_parallel}` : null,
    plan.expert_parallel > 1 ? `EP${plan.expert_parallel}` : null,
  ]
    .filter(Boolean)
    .join(' ')
  return (
    <div
      role="img"
      aria-label={`${plan.node_ids.length} node${plan.node_ids.length === 1 ? '' : 's'}${degrees ? `, ${degrees}` : ''}, link ${fmt(plan.measured_link_gbps, 1)} gigabytes per second`}
      style={{ display: 'flex', alignItems: 'center', gap: 0, margin: 'var(--space-6) 0' }}
    >
      {plan.node_ids.map((id, i) => (
        <div key={id} style={{ display: 'flex', alignItems: 'center', minWidth: 0, flex: i === 0 ? '0 1 auto' : '1 1 0' }}>
          {i > 0 ? (
            <div style={{ flex: 1, display: 'grid', justifyItems: 'center', minWidth: 'var(--space-24)' }}>
              <span className="unit mono">{fmt(plan.measured_link_gbps, 1)} GB/s</span>
              <div style={{ height: 0, width: '100%', borderTop: '1px solid var(--ink)' }} />
            </div>
          ) : null}
          <div
            className="unit"
            title={id}
            style={{
              border: '1px solid var(--ink)',
              borderRadius: 'var(--radius-sm)',
              padding: 'var(--space-2) var(--space-6)',
              maxWidth: '100%',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              flex: '0 1 auto',
            }}
          >
            {id}
            {degrees ? <span className="mono"> · {degrees}</span> : null}
          </div>
        </div>
      ))}
    </div>
  )
}
