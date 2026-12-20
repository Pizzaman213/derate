import { useState } from 'react'
import { useSettings } from '../../state/resources'
import { useBackend } from '../../state/backend'

/** Local only: keep every request on your own hardware.
 *
 *  The cost settings that used to share this card (daily cap, electricity
 *  rate) are `CostFields` in Local model pricing now. It sits last under
 *  Policy. A saved value always wins over the environment (file > env >
 *  default in settings_store.resolve), so the switch needs no source label. */
export function ContainmentCard() {
  const settings = useSettings()
  const { backend, invalidate } = useBackend()
  const data = settings.data
  const [error, setError] = useState<string | null>(null)

  const toggleLocalOnly = async () => {
    if (!data) return
    setError(null)
    try {
      await backend.patchSettings({ local_only: !data.local_only })
      invalidate()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  return (
    <div className="card2">
      <h3>Containment</h3>
      <label className="sw">
        <input
          type="checkbox"
          checked={data?.local_only ?? false}
          disabled={!data}
          onChange={() => void toggleLocalOnly()}
        />
        <span>Local only — never route to cloud providers</span>
      </label>
      {error ? (
        <div className="label" style={{ color: 'var(--fault)', marginTop: 'var(--space-8)', whiteSpace: 'pre-wrap' }}>
          {error}
        </div>
      ) : null}
    </div>
  )
}
