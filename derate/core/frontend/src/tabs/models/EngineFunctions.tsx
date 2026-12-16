/** Advanced -> Functions: what this engine can be told to do, and what it
 *  cannot, each with its reason. The decisions are `engineFunctions.ts`. */

import { useId } from 'react'
import type { EngineFunction, RuntimeInfo } from '../../api/types'
import { Disclosure } from '../../components/Panel'
import { Select } from '../../components/Select'
import { Verbatim } from '../../components/Verbatim'
import { builtIn, functionRows, functionsSummary, picked, setFunction, unavailable } from './engineFunctions'
import type { ModelSession } from './useModelSession'

export function EngineFunctions({
  s,
  info,
  open,
  onToggle,
}: {
  s: ModelSession
  info: RuntimeInfo | null
  open: boolean
  onToggle: () => void
}) {
  const uid = useId()
  if (!picked(info).length) return null
  const rows = functionRows(info, s.functions, s.engineOptions.functions ?? {}, s.liveConcurrency)
  return (
    <Disclosure summary={functionsSummary(rows, s.functions)} open={open} onToggle={onToggle}>
      <div className="mdl-stack">
        {rows.map((r) => (
          <div key={r.id} className="fld mdl-fn">
            <label htmlFor={`${uid}-${r.id}`}>{r.label}</label>
            <Select
              id={`${uid}-${r.id}`}
              value={r.value}
              options={r.options}
              // One that is on stays changeable, so a refused choice can be undone.
              disabled={r.blocked !== null && r.off}
              onChange={(v) => s.setEngineOptions(setFunction(s.engineOptions, r.fn, v))}
            />
            <div className="mdl-fn-said">
              {[r.blocked ? `Can’t be turned on: ${r.blocked}` : r.why, ...r.facts].map((text) => (
                <Verbatim key={text} text={text} size="unit" />
              ))}
            </div>
          </div>
        ))}
        <FunctionList title="Always there, or set elsewhere on this page" of={builtIn(info)} />
        <FunctionList title="Not available" of={unavailable(info)} />
      </div>
    </Disclosure>
  )
}

function FunctionList({ title, of }: { title: string; of: EngineFunction[] }) {
  if (!of.length) return null
  return (
    <details className="mdl-subdetails">
      <summary className="label">{`${title} (${of.length})`}</summary>
      <dl className="mdl-fn-list">
        {of.map((f) => (
          <div key={f.id}>
            <dt className="label">{f.label}</dt>
            <dd>
              {f.why ? <Verbatim text={f.why} size="unit" /> : null}
              {f.flags.length ? <span className="mono unit">{f.flags.join(' ')}</span> : null}
            </dd>
          </div>
        ))}
      </dl>
    </details>
  )
}
