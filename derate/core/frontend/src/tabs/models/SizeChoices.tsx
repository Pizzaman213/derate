import { ProportionBar } from '../../components/Bars'
import { sizeLabel } from '../../format'
import { useRouter } from '../../state/router'
import { balancedOf, boxOf, choiceOf, ofWhat, requestsAtOnce } from './sizes'
import type { ModelSession } from './useModelSession'

/** The sizes the planner offers on this plan, one box each: click one and the
 *  verdict above is for it. The numbers are `/api/plan`'s (`fit/sizing.py`);
 *  an exact one is typed under Advanced › Size. */
export function SizeChoices({ s }: { s: ModelSession }) {
  const { route, navigate } = useRouter()
  const { result, sizeOwner } = s
  const sizes = result?.sizes ?? []
  if (!result || !sizes.length) return null
  const context = route.context ?? result.context
  const concurrency = route.concurrency ?? result.concurrency
  // Nothing named is Balanced, whatever the plan still on screen was taken at.
  const picked = sizeOwner === 'planner' ? balancedOf(sizes) : context && concurrency ? choiceOf(sizes, context, concurrency) : null
  const each = result.plan.node_ids.length > 1 ? ' on each node' : ''
  return (
    <section className="mdl-stack">
      <span className="label">Size</span>
      <div className="mdl-picks" role="group" aria-label="Size">
        {sizes.map((c) => ({ c, ...boxOf(c, sizes), share: c.total_bytes / c.usable_bytes })).map(({ c, title, about, share }) => (
          <button
            key={c.names.join()}
            type="button"
            className="mdl-pick"
            aria-pressed={c === picked}
            // Balanced is what derate chooses, so picking it hands the choice back.
            onClick={() =>
              navigate(
                c.names.includes('balanced') ? { context: null, concurrency: null } : { context: c.context, concurrency: c.concurrency },
                { replace: true },
              )
            }
          >
            <span className="label">{title}</span>
            <span className="unit">{about}</span>
            <span>{requestsAtOnce(c.concurrency)}</span>
            <span>{`${c.context.toLocaleString()} tokens each`}</span>
            <ProportionBar value={share} height={6} label={`${Math.round(share * 100)}% of the memory`} />
            <span className="unit">{`${sizeLabel(c.total_bytes)} of the ${sizeLabel(c.usable_bytes)} ${ofWhat(result.fit_live != null)}${each}`}</span>
          </button>
        ))}
      </div>
    </section>
  )
}
