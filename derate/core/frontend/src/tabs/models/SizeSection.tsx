import { useId } from 'react'
import { SegmentBar, type Segment } from '../../components/Bars'
import { Disclosure } from '../../components/Panel'
import { Verbatim } from '../../components/Verbatim'
import { sizeLabel } from '../../format'
import { useRouter } from '../../state/router'
import { YarnField } from './AdvancedSections'
import { choiceOf, choiceTitle, inWords, ofWhat, OWNER_SAYS, requestsAtOnce, slices } from './sizes'
import type { ModelSession } from './useModelSession'

/** How long a conversation may be and how many run at once.
 *
 *  The choices and the reason are the coordinator's; the bar is the gate's own
 *  charge, the cache divided evenly because that is how it is reserved. The
 *  two boxes stay for an exact number. */
export function SizeSection({ s, open, onToggle, yarn }: { s: ModelSession; open: boolean; onToggle: () => void; yarn: boolean }) {
  const { route, navigate } = useRouter()
  const uid = useId()
  const { result, sizeOwner } = s
  // Null until somebody named it or a plan answered: a placeholder here, or the
  // last plan's number while the next is worked out, would read as a size derate
  // chose. The choices and the bar stay, so nothing jumps under the pointer.
  const answer = s.checking ? null : result
  const context = route.context ?? answer?.context ?? null
  const concurrency = route.concurrency ?? answer?.concurrency ?? null
  const sizes = result?.sizes ?? []
  const picked = context && concurrency ? choiceOf(sizes, context, concurrency) : null
  const fit = result ? (result.fit_live ?? result.fit) : null
  const cut = slices(fit, result?.concurrency ?? 0)
  const set = (next: { context?: number | null; concurrency?: number | null }) => navigate(next, { replace: true })
  const number = (key: 'context' | 'concurrency', typed: string) => {
    const n = Math.round(Number(typed))
    if (Number.isFinite(n) && n > 0) set({ [key]: n })
  }

  const segments: Segment[] = cut
    ? [
        { key: 'model', label: 'model and engine', bytes: cut.model },
        {
          key: 'conversations',
          label: cut.count === 1 ? '1 conversation' : `${cut.count.toLocaleString()} conversations`,
          bytes: cut.each * cut.count,
          ...(cut.drawn ? { parts: cut.count } : {}),
        },
      ]
    : []

  return (
    <Disclosure
      summary={
        context && concurrency
          ? `Size — ${OWNER_SAYS[sizeOwner]}: ${context.toLocaleString()} tokens, ${requestsAtOnce(concurrency)}`
          : s.checking ? 'Size — working it out' : 'Size'
      }
      open={open}
      onToggle={onToggle}
    >
      <div className="mdl-stack">
        {sizes.length > 1 ? (
          <div className="mdl-picks" role="group" aria-label="Size">
            {sizes.map((c) => (
              <button
                key={c.names.join()}
                type="button"
                className="mdl-pick"
                aria-pressed={c === picked}
                // Balanced is what derate chooses, so picking it hands the choice back.
                onClick={() =>
                  set(c.names.includes('balanced') ? { context: null, concurrency: null } : { context: c.context, concurrency: c.concurrency })
                }
              >
                <span className="label">{choiceTitle(c.names)}</span>
                <span className="unit">{`${c.context.toLocaleString()} tokens`}</span>
                <span className="unit">{requestsAtOnce(c.concurrency)}</span>
                <span className="unit">{sizeLabel(c.total_bytes)}</span>
              </button>
            ))}
          </div>
        ) : null}
        {fit && cut ? (
          <div className="mdl-say">
            <SegmentBar segments={segments} usable={fit.usable_per_node} height={32} format={sizeLabel} />
            <span className="unit">
              {s.checking ? 'Working out the new size.' : `${
                cut.count === 1 ? 'The second block is the conversation'
                  : cut.drawn ? 'Each slice after the first is one conversation'
                    : `The second block is all ${cut.count.toLocaleString()} conversations`
              }. ${
                fit.verdict === 'wont_fit' ? 'Needs' : 'Uses'
              } ${sizeLabel(fit.breakdown.total)} of the ${sizeLabel(fit.usable_per_node)} ${
                ofWhat(result?.fit_live != null)
              }.`}
            </span>
          </div>
        ) : null}
        <div className="mdl-ctx">
          <div className="fld mdl-numfld">
            <label htmlFor={`${uid}-ctx`}>
              Conversation length <span className="mono unit">context</span>
            </label>
            <input id={`${uid}-ctx`} className="mono" type="number" min={1} value={context ?? ''} onChange={(e) => number('context', e.target.value)} />
          </div>
          <div className="fld mdl-numfld">
            <label htmlFor={`${uid}-seq`}>
              Requests at once <span className="mono unit">sequences</span>
            </label>
            <input id={`${uid}-seq`} className="mono" type="number" min={1} value={concurrency ?? ''} onChange={(e) => number('concurrency', e.target.value)} />
          </div>
          {/* The way back. Without it a typed number is a one-way door: there is
              no value that means "you choose", and clearing the box types 0. */}
          {sizeOwner !== 'planner' ? (
            <button type="button" className="ghost" onClick={() => set({ context: null, concurrency: null })}>
              Choose for me
            </button>
          ) : null}
        </div>
        {context ? <p className="unit">{inWords(context)}</p> : null}
        {answer?.size_reason && (sizeOwner === 'planner' || sizeOwner === 'you') ? (
          <Verbatim text={answer.size_reason} size="unit" />
        ) : null}
        {yarn ? <YarnField s={s} /> : null}
      </div>
    </Disclosure>
  )
}
