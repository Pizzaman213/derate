import { Verbatim } from '../../components/Verbatim'
import { autoNotes } from './autoChoice'
import type { ModelSession } from './useModelSession'

/** What derate decided for this launch, each line with its reason and whether
 *  the reason is a benchmark taken here or a rule -- and, where the operator
 *  has decided instead, a way back. The decisions are the server's
 *  (`backend/models/autotune/`); `autoChoice.ts` is the fold, pinned by its
 *  check. Sits under the verdict because that is what the Serve button will do. */
export function ChosenForYou({ s }: { s: ModelSession }) {
  const notes = autoNotes({
    runtime: s.runtime,
    runtimeAuto: s.runtimeAuto,
    auto: s.result?.auto,
    variantAuto: s.variantAuto,
    variant: s.variant,
    recommended: s.ladder?.recommended,
    goal: s.target,
  })
  if (!notes.length) return null
  return (
    <div className="mdl-say" aria-label="Chosen for you">
      <span className="label">Chosen for you · optimising for {s.target}</span>
      <ul className="mdl-caveats">
        {notes.map((n) => (
          <li key={n.label}>
            <span className="mdl-pill">{n.source === 'yours' ? 'yours' : n.measured ? 'measured here' : 'auto'}</span>
            <span className="unit">
              <strong>{n.label}</strong> <span className="mono">{n.value}</span>
            </span>
            <Verbatim text={n.reason} size="unit" />
            {n.source === 'yours' && n.label === 'Engine' ? (
              <button type="button" className="ghost" onClick={() => s.setRuntimeAuto(true)}>
                Let derate choose
              </button>
            ) : null}
            {n.source === 'yours' && n.label === 'Weights' ? (
              <button type="button" className="ghost" onClick={() => s.selectVariant(null)}>
                Let derate choose
              </button>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  )
}
