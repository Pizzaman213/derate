import { Combobox } from '../../components/Combobox'
import { keyFieldWarning, type KeyMode } from './keyfield'

export interface KeyFieldProps {
  /** Unique per instance. Two of these are on screen at once -- the add form
   *  and whichever row is having its key set -- so their input ids must
   *  differ. */
  idPrefix: string
  mode: KeyMode
  /** Unused while the field shows no mode switch: pasting a key is the one
   *  way in from the UI. Kept so the reference path can return without
   *  re-plumbing both callers. */
  onMode?: (mode: KeyMode) => void
  apiKey: string
  onApiKey: (value: string) => void
  apiKeyRef: string
  onApiKeyRef: (value: string) => void
  /** Names already in secrets.json, offered rather than typed blind. */
  knownRefs: readonly string[]
  /** The secrets.json name a pasted key will be stored under. Predicted the
   *  way the coordinator mints it, so the field names the reference it is
   *  about to create instead of describing one in the abstract. */
  destination: string
  /** The reference this provider carries now, when a pasted key would move it
   *  off that name. Null while adding, and null when the two are the same. */
  displaced?: string | null
  label?: string
  /** What a key for this kind looks like. From `keyPlaceholder`, so the hint
   *  and the screen that reads what is pasted under it come from one place. */
  placeholder?: string
}

/** The two ways to give a provider a credential, as one field.
 *
 *  Shared by the add-provider form and the per-row "Set key" editor, because
 *  they are the same decision made at two moments and the mistake they catch
 *  is the same one: a key typed into the field that takes a name, or a name
 *  typed into the field that takes a key. The rules live in keyfield.ts, which
 *  is a port of the server's own screen and verified against it.
 *
 *  What this component will never have: a control that shows the current key.
 *  Nothing sends one back, there is no endpoint for one to call, and adding
 *  either would be the bug. */
export function KeyField(props: KeyFieldProps) {
  const {
    idPrefix,
    mode,
    apiKey,
    onApiKey,
    apiKeyRef,
    onApiKeyRef,
    knownRefs,
    destination,
    displaced,
    label = 'API key',
    placeholder = 'sk-…',
  } = props

  const keyId = `${idPrefix}-key`
  const refId = `${idPrefix}-ref`
  const warning = keyFieldWarning(mode, mode === 'key' ? apiKey : apiKeyRef)

  return (
    <>
      <label htmlFor={mode === 'key' ? keyId : refId}>{label}</label>
      {mode === 'key' ? (
        <input
          id={keyId}
          type="password"
          autoComplete="off"
          value={apiKey}
          onChange={(e) => onApiKey(e.target.value)}
          placeholder={placeholder}
          spellCheck={false}
        />
      ) : (
        // Not type="password": a reference is a name, and masking it is what
        // invited a key into the field in the first place.
        <Combobox
          id={refId}
          value={apiKeyRef}
          onChange={onApiKeyRef}
          suggestions={knownRefs}
          placeholder="OPENROUTER_API_KEY"
          autoComplete="off"
        />
      )}
      {warning ? (
        <div className="unit" style={{ marginTop: 'var(--space-4)', color: 'var(--warn)' }}>
          {warning}
        </div>
      ) : null}
      {mode === 'key' && apiKey.trim() && !warning ? (
        <div className="unit" style={{ marginTop: 'var(--space-4)' }}>
          Stored as <span className="mono">{destination}</span> in secrets.json.
          {displaced ? (
            <>
              {' '}
              This provider moves onto that reference, and{' '}
              <span className="mono">{displaced}</span> stops being what authenticates it.
            </>
          ) : null}
        </div>
      ) : null}
    </>
  )
}
