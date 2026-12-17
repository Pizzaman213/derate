import { useState } from 'react'
import type { ServedModel } from '../../api/types'
import { Icon } from '../../components/Icon'
import { Select } from '../../components/Select'
import {
  FIXED_LIMIT_TYPES,
  MODEL_LIMIT_SUFFIXES,
  limitValue,
  modelLimitType,
  type ModelLimitSuffix,
} from './rows'
import { StackTable } from '../../components/StackTable'

const MODEL = '__model'

/** A key's configured limits: the ones already set, each removable, and one
 *  line to add another -- a fixed type, or `model:<served name>:<suffix>`
 *  built from what `/v1/models` serves. */
export function LimitsEditor({
  value,
  onChange,
  models,
  idPrefix,
}: {
  value: Record<string, number>
  onChange: (next: Record<string, number>) => void
  models: ServedModel[]
  idPrefix: string
}) {
  const [kind, setKind] = useState<string>(FIXED_LIMIT_TYPES[0])
  const [model, setModel] = useState('')
  const [suffix, setSuffix] = useState<ModelLimitSuffix>('tokens_cycle')
  const [amount, setAmount] = useState('')
  const [err, setErr] = useState<string | null>(null)

  const add = () => {
    const n = Number(amount)
    if (amount.trim() === '' || !Number.isFinite(n) || n < 0) {
      setErr('Enter a number of zero or more.')
      return
    }
    if (kind === MODEL && !model) {
      setErr('Pick a model for a per-model limit.')
      return
    }
    const type = kind === MODEL ? modelLimitType(model, suffix) : kind
    setErr(null)
    setAmount('')
    onChange({ ...value, [type]: n })
  }

  const remove = (type: string) => {
    const next = { ...value }
    delete next[type]
    onChange(next)
  }

  const entries = Object.entries(value)
  const errId = `${idPrefix}-limit-err`

  return (
    <div>
      {entries.length === 0 ? (
        <div className="unit">No limits of its own.</div>
      ) : (
        <StackTable>
          <thead>
            <tr>
              <th scope="col">Limit</th>
              <th scope="col" style={{ textAlign: 'right' }}>
                Value
              </th>
              <th scope="col">
                <span className="unit">remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {entries.map(([type, v]) => (
              <tr key={type}>
                <td className="mono">{type}</td>
                <td className="num">{limitValue(type, v)}</td>
                <td>
                  <button type="button" className="ghost" aria-label={`Remove ${type}`} onClick={() => remove(type)}>
                    <Icon name="close" size={12} decorative />
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </StackTable>
      )}
      <div
        style={{
          display: 'flex',
          gap: 'var(--space-8)',
          alignItems: 'flex-end',
          flexWrap: 'wrap',
          marginTop: 'var(--space-8)',
        }}
      >
        <div className="fld">
          <label htmlFor={`${idPrefix}-ltype`}>Limit type</label>
          <Select
            id={`${idPrefix}-ltype`}
            aria-label="Limit type"
            value={kind}
            options={[...FIXED_LIMIT_TYPES.map((t) => ({ value: t, label: t })), { value: MODEL, label: 'per model…' }]}
            onChange={setKind}
          />
        </div>
        {kind === MODEL ? (
          <>
            <div className="fld">
              <label htmlFor={`${idPrefix}-lmodel`}>Model</label>
              <Select
                id={`${idPrefix}-lmodel`}
                aria-label="Model"
                value={model}
                options={[{ value: '', label: 'choose…' }, ...models.map((m) => ({ value: m.id, label: m.id }))]}
                onChange={setModel}
              />
            </div>
            <div className="fld">
              <label htmlFor={`${idPrefix}-lsuffix`}>Measure</label>
              <Select<ModelLimitSuffix>
                id={`${idPrefix}-lsuffix`}
                aria-label="Measure"
                value={suffix}
                options={MODEL_LIMIT_SUFFIXES.map((v) => ({ value: v, label: v }))}
                onChange={setSuffix}
              />
            </div>
          </>
        ) : null}
        <div className="fld">
          <label htmlFor={`${idPrefix}-lvalue`}>Value</label>
          <input
            id={`${idPrefix}-lvalue`}
            className="mono"
            inputMode="decimal"
            value={amount}
            aria-invalid={err ? true : undefined}
            aria-describedby={err ? errId : undefined}
            onChange={(e) => setAmount(e.target.value)}
          />
        </div>
        <button type="button" onClick={add}>
          <Icon name="plus" size={12} decorative /> Add limit
        </button>
      </div>
      {err ? (
        <div id={errId} className="unit" style={{ color: 'var(--fault)' }}>
          {err}
        </div>
      ) : null}
    </div>
  )
}
