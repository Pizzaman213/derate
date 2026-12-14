import { useState } from 'react'
import { useSettings } from '../../state/resources'
import { useBackend } from '../../state/backend'

// The two cost settings: what a kWh costs (the electricity half of a local
// request's estimate) and the daily cap on spend. Moved out of
// ContainmentCard into Local model pricing, beside the per-model rates they
// sit with. A saved value always wins over the environment (file > env >
// default in settings_store.resolve), so the field needs no source label.
//
// The 501 sentence below is not a client paraphrase: it is copied from
// gateway/ui_api.py's own literal string, so it reads identically whichever
// way the cap gets refused.
const CAP_UNENFORCEABLE_SENTENCE =
  'A daily spend cap cannot be enforced: no provider port reports spend, so there is nothing to measure the cap against.'

export function CostFields() {
  const settings = useSettings()
  const { backend, invalidate } = useBackend()
  const data = settings.data

  const [capInput, setCapInput] = useState<string | null>(null)
  const [rateInput, setRateInput] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const capValue = capInput ?? (data?.daily_spend_cap_usd != null ? String(data.daily_spend_cap_usd) : '')
  const rateValue = rateInput ?? (data ? String(data.electricity_rate_usd_per_kwh) : '')

  const commitCap = async () => {
    // Untouched means capInput is still null (the value shown is only the
    // server's own, via the capValue fallback below) -- committing anyway
    // would PATCH the field's current value right back at the server, which
    // moves it into the settings file (where it then beats the environment)
    // purely because focus passed through the input.
    if (!data || capInput === null) return
    const v = capValue.trim()
    // Blank means "no cap" (null); a typed number, including zero, is a real
    // instruction and must reach the server as that number, not collapse to
    // the same null a cleared field sends.
    const parsed = v === '' ? null : Number(v)
    if (parsed != null && !Number.isFinite(parsed)) {
      setCapInput(null)
      return
    }
    setError(null)
    try {
      await backend.patchSettings({ daily_spend_cap_usd: parsed })
      setCapInput(null)
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  const commitRate = async () => {
    if (!data || rateInput === null) return
    const parsed = Number(rateValue.trim())
    if (!Number.isFinite(parsed)) {
      setRateInput(null)
      return
    }
    setError(null)
    try {
      await backend.patchSettings({ electricity_rate_usd_per_kwh: parsed })
      setRateInput(null)
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <>
      <div style={{ display: 'flex', gap: 'var(--space-10)', alignItems: 'flex-start', marginTop: 'var(--space-10)', flexWrap: 'wrap' }}>
        <div className="fld" style={{ width: 150 }}>
          <label htmlFor="cap">Daily cap</label>
          <input
            id="cap"
            className="mono"
            value={capValue}
            disabled={!data || !data.daily_spend_cap_enforceable}
            onChange={(e) => setCapInput(e.target.value)}
            onBlur={() => void commitCap()}
            placeholder="none"
          />
        </div>
        <div className="fld" style={{ width: 150 }}>
          <label htmlFor="rate">Electricity $/kWh</label>
          <input
            id="rate"
            className="mono"
            value={rateValue}
            disabled={!data}
            onChange={(e) => setRateInput(e.target.value)}
            onBlur={() => void commitRate()}
          />
        </div>
      </div>

      {/* Under the row, not inside the cap's narrow column: there it wrapped
          into a tall block and pushed the two boxes out of line. */}
      {data && !data.daily_spend_cap_enforceable ? (
        <div className="unit" style={{ marginTop: 'var(--space-4)' }}>{CAP_UNENFORCEABLE_SENTENCE}</div>
      ) : null}
      {error ? (
        <div className="label" style={{ color: 'var(--fault)', marginTop: 'var(--space-8)', whiteSpace: 'pre-wrap' }}>
          {error}
        </div>
      ) : null}
    </>
  )
}
