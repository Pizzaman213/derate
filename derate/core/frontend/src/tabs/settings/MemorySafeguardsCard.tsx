import type { KvReservePolicy, Settings, SettingsPatch } from '../../api/types'
import { useEffect, useState, type CSSProperties } from 'react'
import { Select, type SelectOption } from '../../components/Select'
import { useSettings } from '../../state/resources'
import { useBackend } from '../../state/backend'
import { RESERVE_LABEL, canReset, numberPatch, type MemoryKey } from './memory'
import { SOURCE_LABEL } from './source'

// The KV cache's safeguards. Each is read live by the code it governs --
// fit/capacity.kv_dtype_for, the launch's KV reservation, admission -- so a
// change applies to the next plan, launch or request, never to a model that
// is already running. Bounds live on the server; its refusal is shown as is,
// under the field it was about.

const RESERVE_OPTIONS: SelectOption<KvReservePolicy>[] = [
  { value: 'worst_case', label: RESERVE_LABEL.worst_case },
  { value: 'measured', label: RESERVE_LABEL.measured },
]

/** Each setting's control, so a reset can hand focus back to it. */
const CONTROL_ID: Record<MemoryKey, string> = {
  kv_auto_fp8: 'kv-auto-fp8',
  kv_reserve_default: 'kv-reserve',
  kv_measured_headroom: 'kv-headroom',
  kv_budget_fraction: 'kv-fraction',
}

export function MemorySafeguardsCard() {
  const settings = useSettings()
  const { backend, invalidate } = useBackend()
  // What the last PATCH answered, until the refetch lands: rendering the
  // stale `data` in between let a quick second click send the same value
  // again, so a double toggle ended where one toggle would have.
  const [latest, setLatest] = useState<Settings | null>(null)
  useEffect(() => setLatest(null), [settings.data])
  const data = latest ?? settings.data
  // The refusal and the setting it was about.
  const [error, setError] = useState<{ key: MemoryKey; message: string } | null>(null)
  // A PATCH in flight: a second click would send a value computed from the
  // same stale `data`, and two toggles would cancel out.
  const [pending, setPending] = useState(false)
  // null = not being edited, so the field shows the server's value.
  const [headroomInput, setHeadroomInput] = useState<string | null>(null)
  const [fractionInput, setFractionInput] = useState<string | null>(null)

  /** True when the server took it. */
  const send = async (key: MemoryKey, patch: SettingsPatch): Promise<boolean> => {
    setError(null)
    setPending(true)
    try {
      setLatest(await backend.patchSettings(patch))
      invalidate()
      return true
    } catch (e) {
      setError({ key, message: e instanceof Error ? e.message : String(e) })
      return false
    } finally {
      setPending(false)
    }
  }

  const commit = async (
    key: 'kv_measured_headroom' | 'kv_budget_fraction',
    text: string | null,
    clear: () => void,
  ) => {
    // Untouched: blurring must not PATCH the current value back, which would
    // move it into the file and flip its source to "file" for nothing.
    if (!data || text === null) return
    const patch = numberPatch(key, text)
    if (!patch) {
      clear() // not a number: snap back, there is nothing to send
      return
    }
    // A refused value stays in the field beside its refusal, to be corrected.
    if (await send(key, patch)) clear()
  }

  const reset = async (key: MemoryKey) => {
    if (await send(key, { reset: [key] })) {
      // The button unmounts once the value leaves the file; focus goes back
      // to the control it reset rather than falling to the page.
      document.getElementById(CONTROL_ID[key])?.focus()
    }
  }

  const errorId = (key: MemoryKey) => `${CONTROL_ID[key]}-error`
  const invalid = (key: MemoryKey) =>
    error?.key === key ? { 'aria-invalid': true, 'aria-describedby': errorId(key) } : {}

  const hint = (key: MemoryKey, style?: CSSProperties) =>
    data ? (
      <>
        <div className="unit" style={style}>
          {SOURCE_LABEL[data.sources[key]]}
          {canReset(data, key) ? (
            <>
              {' · '}
              {/* "Reset", not "Reset to default": the file's value comes out,
                  and an env value then applies before the default does. */}
              <button type="button" className="mdl-textbtn" disabled={pending} onClick={() => void reset(key)}>
                Reset
              </button>
            </>
          ) : null}
        </div>
        {error?.key === key ? (
          <div id={errorId(key)} className="unit" style={{ ...style, color: 'var(--fault)', whiteSpace: 'pre-wrap' }}>
            {error.message}
          </div>
        ) : null}
      </>
    ) : null

  const headroomValue =
    headroomInput ?? (data?.kv_measured_headroom == null ? '' : String(data.kv_measured_headroom))
  const fractionValue = fractionInput ?? (data ? String(data.kv_budget_fraction) : '')
  const toggleIndent: CSSProperties = { marginLeft: 'var(--space-24)', marginTop: 'calc(-1 * var(--space-3))' }

  return (
    <div className="card2">
      <h3>Memory safeguards</h3>
      <div className="unit">
        How much memory a model's KV cache may claim. Applies to the next plan, launch or
        request; running deployments keep what they launched with.
      </div>

      <label className="sw">
        <input
          id={CONTROL_ID.kv_auto_fp8}
          type="checkbox"
          checked={data?.kv_auto_fp8 ?? false}
          disabled={!data || pending}
          onChange={() => data && void send('kv_auto_fp8', { kv_auto_fp8: !data.kv_auto_fp8 })}
          {...invalid('kv_auto_fp8')}
        />
        <span>Use an fp8 KV cache when fp16 would cap the context</span>
      </label>
      {hint('kv_auto_fp8', toggleIndent)}

      <div className="fld" style={{ marginTop: 'var(--space-10)', maxWidth: 440 }}>
        <label htmlFor={CONTROL_ID.kv_reserve_default}>KV reservation at launch</label>
        <Select
          id={CONTROL_ID.kv_reserve_default}
          value={data?.kv_reserve_default ?? 'worst_case'}
          options={RESERVE_OPTIONS}
          disabled={!data || pending}
          onChange={(v) => void send('kv_reserve_default', { kv_reserve_default: v })}
        />
        {hint('kv_reserve_default')}
      </div>

      <div style={{ display: 'flex', gap: 'var(--space-10)', alignItems: 'flex-start', marginTop: 'var(--space-10)', flexWrap: 'wrap' }}>
        <div className="fld" style={{ width: 150 }}>
          <label htmlFor={CONTROL_ID.kv_measured_headroom}>Headroom over peak</label>
          <input
            id={CONTROL_ID.kv_measured_headroom}
            className="mono"
            value={headroomValue}
            disabled={!data || pending}
            placeholder="built-in"
            onChange={(e) => setHeadroomInput(e.target.value)}
            onBlur={() => void commit('kv_measured_headroom', headroomInput, () => setHeadroomInput(null))}
            {...invalid('kv_measured_headroom')}
          />
          {hint('kv_measured_headroom')}
        </div>
        <div className="fld" style={{ width: 150 }}>
          <label htmlFor={CONTROL_ID.kv_budget_fraction}>Admission share of KV</label>
          <input
            id={CONTROL_ID.kv_budget_fraction}
            className="mono"
            value={fractionValue}
            disabled={!data || pending}
            onChange={(e) => setFractionInput(e.target.value)}
            onBlur={() => void commit('kv_budget_fraction', fractionInput, () => setFractionInput(null))}
            {...invalid('kv_budget_fraction')}
          />
          {hint('kv_budget_fraction')}
        </div>
      </div>
    </div>
  )
}
