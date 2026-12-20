import { Fragment, useState, type MouseEvent } from 'react'
import type { Provider } from '../../api/types'
import { useProviderKinds, useProviderSecretRefs, useProviders, useRouting } from '../../state/resources'
import { useBackend } from '../../state/backend'
import { relativeTime } from '../../format'
import { Lamp } from '../../components/Lamp'
import { href, parse } from '../../state/routes'
import { plainClick, useRouter } from '../../state/router'
import { keyStateNote, keyStateTone, mintedRef, type KeyMode } from './keyfield'
import { KeyField } from './KeyField'
import { environmentKeyNote, keyCheckNote, keyCheckTone, parseWarnDays } from './keycheck'
import { Icon } from '../../components/Icon'
import { ProviderSignIn } from './ProviderSignIn'
import { ProviderBackupPanel } from './ProviderBackupPanel'
import { ProviderAddForm } from '../../components/ProviderAddForm'
import { StackTable } from '../../components/StackTable'

// Ported from mockups-next/js/settings.js `settings()`'s `provTable` block.
// One row per provider, same as the mockup -- a provider's own accounting
// (requests_today, spend_today_usd) is provider-wide, not per-model, so
// there is no honest single $/Mtok for a provider serving many models at
// different prices; that column is dashed unless there is exactly one model
// to be unambiguous about.
// The kind list is the server's, fetched from /api/providers/kinds rather than
// restated here. A local copy went stale in both directions: it offered
// Anthropic, which this build cannot talk to and rejects at POST time, and it
// could not say that Ollama needs no key or that its default base_url resolves
// on the coordinator -- so "leave blank for the default" pointed at the wrong
// machine and failed as a bare connection timeout.

export function ProvidersCard() {
  const providers = useProviders()
  const routing = useRouting()
  const { backend, invalidate } = useBackend()
  const { navigate } = useRouter()
  const openHistory = (event: MouseEvent<HTMLAnchorElement>) => {
    if (!plainClick(event)) return
    event.preventDefault()
    navigate(parse(event.currentTarget.getAttribute('href') ?? '/usage/rate-limits'))
  }
  const kinds = useProviderKinds()
  const secretRefs = useProviderSecretRefs()
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Which row is having its key set, and that editor's own fields. One row at
  // a time: two open editors are two password boxes on one screen with nothing
  // but a row position to tell them apart. The fields are cleared on open, so
  // a key typed for one provider cannot be saved onto the next.
  // Which row has its model list open. Separate from `keyRow`: they are two
  // different questions about the same provider and both can be open at once
  // without either meaning anything different.
  // Which row has its backup editor open. A third independent question about
  // the same provider -- what it serves, what credential it uses, and which of
  // our names it answers to -- so a third piece of row state rather than one
  // mode enum three things fight over.
  const [backupRow, setBackupRow] = useState<string | null>(null)
  const [modelRows, setModelRows] = useState<Record<string, boolean>>({})
  const [keyRow, setKeyRow] = useState<string | null>(null)
  const [rowMode, setRowMode] = useState<KeyMode>('key')
  const [rowKey, setRowKey] = useState('')
  const [rowRef, setRowRef] = useState('')
  const [rowError, setRowError] = useState<string | null>(null)
  // A row's own failure -- a refused Test key or warn-days value -- shown on
  // that row, verbatim, rather than at the foot of the card.
  const [rowNotice, setRowNotice] = useState<{ id: string; message: string } | null>(null)
  // The warn-days field while it is being typed in; absent means "show what
  // the server has".
  const [warnDraft, setWarnDraft] = useState<Record<string, string>>({})
  // The add form, behind a button: adding a provider is rare, so the everyday
  // view is the list alone. Null means "not chosen yet", which opens it while
  // there is no provider at all -- an empty table with a closed form is a dead end.
  const [adding, setAdding] = useState<boolean | null>(null)

  const list = providers.data ?? []
  const addOpen = adding ?? (providers.data != null && list.length === 0)
  const specs = kinds.data ?? []
  const knownRefs = secretRefs.data ?? []

  const remove = async (p: Provider) => {
    const id = p.provider_id
    setBusy(id)
    setError(null)
    try {
      const result = await backend.removeProvider(id)
      invalidate()
      if (result?.revoked === false) {
        setError(p.kind === 'claude_code'
          ? 'Removed from derate. Remote Claude authorization was not revoked.'
          : 'Signed out here, but OpenAI did not confirm revocation. Disconnect derate in ChatGPT Settings → Apps.',
        )
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  // Opening always clears. Carrying a half-typed key from one row into the
  // next is the one way this control could send a credential to a provider
  // nobody chose to send it to.
  const openKeyRow = (id: string) => {
    setKeyRow(id)
    setRowMode('key')
    setRowKey('')
    setRowRef('')
    setRowError(null)
  }

  const closeKeyRow = () => {
    setKeyRow(null)
    setRowKey('')
    setRowRef('')
    setRowError(null)
  }

  // Setting a key on a provider that already exists. The same two modes as the
  // add form and the same wire fields -- PATCH takes `api_key` and stores it
  // under a reference exactly as POST does -- so the only thing this could not
  // do before was be reached, which meant a wrong or expired key was fixed by
  // removing the provider and adding it back.
  const setKey = async (p: Provider) => {
    setBusy(`key:${p.provider_id}`)
    setRowError(null)
    try {
      await backend.patchProvider(
        p.provider_id,
        rowMode === 'key'
          ? { api_key: rowKey.trim() }
          : { api_key_ref: rowRef.trim() },
      )
      closeKeyRow()
      invalidate()
    } catch (e) {
      // Verbatim, and it is the useful half of this control: the coordinator
      // refuses a key whose reference the environment already answers to, and
      // names the variable.
      setRowError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(null)
    }
  }

  const testKey = async (p: Provider) => {
    const id = p.provider_id
    setBusy(`check:${id}`)
    setRowNotice(null)
    try {
      await backend.checkProviderKey(id)
      invalidate()
    } catch (e) {
      setRowNotice({ id, message: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy(null)
    }
  }

  // Switching a provider off keeps its key, models and settings; it only stops
  // routing to it. Switching it on re-checks the key on the server side.
  const toggleEnabled = async (p: Provider) => {
    const id = p.provider_id
    setBusy(`enable:${id}`)
    setRowNotice(null)
    try {
      await backend.patchProvider(id, { enabled: !p.enabled })
      invalidate()
    } catch (e) {
      setRowNotice({ id, message: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy(null)
    }
  }

  const saveWarnDays = async (p: Provider) => {
    const id = p.provider_id
    const draft = warnDraft[id]
    if (draft === undefined) return
    const n = parseWarnDays(draft)
    if (n === null) {
      setRowNotice({ id, message: 'warn days must be a whole number from 0 to 365' })
      return
    }
    if (n === p.key_expiry_warn_days) return
    setRowNotice(null)
    try {
      await backend.patchProvider(id, { key_expiry_warn_days: n })
      setWarnDraft(({ [id]: _, ...rest }) => rest)
      invalidate()
    } catch (e) {
      setRowNotice({ id, message: e instanceof Error ? e.message : String(e) })
    }
  }

  return (
    <div className="card2">
      <div className="prov-head">
        <h3>Providers</h3>
        <button
          type="button"
          className="prov-btn"
          aria-expanded={addOpen}
          aria-controls="prov-add"
          onClick={() => setAdding(!addOpen)}
        >
          {addOpen ? 'Cancel' : 'Add provider'}
        </button>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <StackTable className="prov-table">
          <thead>
            <tr>
              <th>Provider</th>
              <th style={{ textAlign: 'right' }}>Models</th>
              <th style={{ textAlign: 'right' }}>Today</th>
              <th>State</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {list.map((p) => {
              const signIn = specs.find((s) => s.kind === p.kind)?.sign_in ?? null
              const checkable = !signIn && !!specs.find((s) => s.kind === p.kind)?.supports_key_check
              const envNote = signIn ? null : environmentKeyNote(p.key_source, p.api_key_ref)
              const checkTone = keyCheckTone(p.key_check)
              const keyTone = keyStateTone(p.key_state)
              const editing = keyRow === p.provider_id
              const showingBackup = backupRow === p.provider_id
              const served = p.model_count ?? p.models.length
              const rotatesTo = mintedRef(p.provider_id)

              // Every row starts closed. A problem still shows on the closed
              // row (its lamp and state text); the panel opens on its own only
              // for something the operator started inside it -- the key editor,
              // the backup panel, or the notice an action of theirs left.
              const open =
                modelRows[p.provider_id] ??
                (editing || showingBackup || rowNotice?.id === p.provider_id)
              const toggle = () => setModelRows((rows) => ({ ...rows, [p.provider_id]: !open }))

              const [signal, stateText, stateDetail]: ['live' | 'warn' | 'fault' | 'idle', string, string | null] =
                p.key_state === 'reauth'
                  ? ['warn', p.enabled ? 'sign-in expired' : 'disabled · sign-in expired', null]
                  : !p.enabled
                  ? ['idle', 'disabled', null]
                  : p.healthy === false
                    ? ['fault', 'unreachable', `${p.last_error ?? ''}${p.retry_in_s != null && p.retry_in_s > 0 ? ` · retrying in ${Math.ceil(p.retry_in_s)} s` : ''}`]
                    : p.admission_block
                      ? ['warn', p.admission_block, null]
                      : p.last_error
                        ? ['warn', 'retrying', p.last_error]
                        : p.key_warning
                          ? ['warn', 'available · key warning', null]
                          : ['live', 'available', null]

              const today =
                p.spend_today_usd == null
                  ? '—'
                  : p.daily_budget_usd != null
                    ? `$${p.spend_today_usd.toFixed(2)} of $${p.daily_budget_usd.toFixed(2)}`
                    : `$${p.spend_today_usd.toFixed(2)}`

              const panelId = `prov-panel-${p.provider_id}`

              return (
                <Fragment key={p.provider_id}>
                  <tr
                    className="prov-row"
                    data-open={open || undefined}
                    // The whole bar opens and closes the panel. The chevron
                    // button stays the keyboard and screen-reader control; a
                    // click on another control in the row (Enable, Disable)
                    // or a text selection leaves the panel alone.
                    onClick={(e) => {
                      const t = e.target as HTMLElement
                      if (t.closest('button, a, input, select, label, textarea')) return
                      if (window.getSelection()?.toString()) return
                      toggle()
                    }}
                  >
                    <td>
                      <button
                        type="button"
                        className="prov-toggle"
                        aria-expanded={open}
                        aria-controls={panelId}
                        onClick={toggle}
                      >
                        <span className="prov-chevron" aria-hidden="true">{open ? '▾' : '▸'}</span>
                        <Lamp signal={signal} label={stateText} />
                        <span className="mono">{p.display_name}</span>
                      </button>
                    </td>
                    {/* Served, out of published. The gap is the allowlist, and
                        each model is served or not from its own page on the
                        Models tab, next to the facts that decide it. */}
                    <td className="num">
                      {served}
                      {p.catalogue_count != null ? <span className="unit"> of {p.catalogue_count}</span> : null}
                    </td>
                    <td className="num">{today}</td>
                    <td className="unit prov-fill">
                      <div
                        className="prov-clip"
                        title={stateText}
                        style={{ color: signal === 'idle' ? 'var(--ink-muted)' : signal === 'live' ? 'var(--ink)' : `var(--${signal})` }}
                      >
                        {stateText}
                      </div>
                      {/* One line; the whole sentence is the tooltip. */}
                      {stateDetail ? <div className="prov-clip" title={stateDetail}>{stateDetail}</div> : null}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        type="button"
                        className="prov-btn"
                        aria-pressed={p.enabled}
                        onClick={() => void toggleEnabled(p)}
                        disabled={busy === `enable:${p.provider_id}`}
                      >
                        {busy === `enable:${p.provider_id}` ? 'Saving…' : p.enabled ? 'Disable' : 'Enable'}
                      </button>
                    </td>
                  </tr>
                  {open ? (
                    <tr id={panelId} className="prov-panel-row">
                      <td colSpan={5}>
                        <div className="prov-panel">
                          {/* ── Key ─────────────────────────────────────── */}
                          <section className="prov-sec">
                            <h4 className="label">{signIn ? 'Account' : 'Key'}</h4>
                            <div className="prov-kv">
                              {/* The reference and whether it resolves: both are
                                  names -- a variable and a place -- and between
                                  them the whole of what may be said about a key. */}
                              <span className="mono">{signIn ? p.sign_in_account || '—' : p.api_key_ref || '—'}</span>
                              <span
                                className="unit"
                                style={{ color: keyTone === 'ok' ? 'var(--live)' : keyTone === 'warn' ? 'var(--warn)' : 'var(--ink-muted)' }}
                              >
                                {keyStateNote(p.key_state, p.key_source)}
                              </span>
                              {checkable ? (
                                <span
                                  className="unit"
                                  style={{ color: checkTone === 'ok' ? 'var(--live)' : checkTone === 'fault' ? 'var(--fault)' : 'var(--ink-muted)' }}
                                >
                                  {keyCheckNote(p.key_check, Date.now() / 1000)}
                                </span>
                              ) : null}
                            </div>
                            {/* The server's sentence, verbatim: the sidebar
                                alert carries the same one. */}
                            {p.key_warning ? (
                              <div className="unit" style={{ color: 'var(--warn)' }}>
                                <Icon name="alert-triangle" size={12} decorative /> {p.key_warning}
                              </div>
                            ) : null}
                            {envNote ? <div className="unit" style={{ color: 'var(--ink-muted)' }}>{envNote}</div> : null}
                            {p.key_expires_at != null ? (
                              <label className="unit">
                                warn{' '}
                                <input
                                  type="number"
                                  min={0}
                                  max={365}
                                  step={1}
                                  style={{ width: 'var(--space-66)' }}
                                  aria-label={`Days before ${p.display_name}'s key expires to warn`}
                                  value={warnDraft[p.provider_id] ?? String(p.key_expiry_warn_days ?? 7)}
                                  onChange={(e) => {
                                    const text = e.target.value
                                    setWarnDraft((d) => ({ ...d, [p.provider_id]: text }))
                                  }}
                                  onBlur={() => void saveWarnDays(p)}
                                />{' '}
                                days before expiry
                              </label>
                            ) : null}
                            <div className="prov-actions">
                              {checkable && p.key_state === 'set' ? (
                                <button
                                  type="button"
                                  className="prov-btn"
                                  onClick={() => void testKey(p)}
                                  disabled={busy === `check:${p.provider_id}`}
                                >
                                  {busy === `check:${p.provider_id}` ? 'Testing…' : 'Test key'}
                                </button>
                              ) : null}
                              <button
                                type="button"
                                className="prov-btn"
                                aria-expanded={editing}
                                aria-controls={`pkeyrow-${p.provider_id}`}
                                onClick={() => (editing ? closeKeyRow() : openKeyRow(p.provider_id))}
                              >
                                {editing ? 'Cancel' : signIn ? 'Sign in again' : p.key_state === 'set' ? 'Replace key' : 'Set key'}
                              </button>
                            </div>
                            {rowNotice?.id === p.provider_id ? (
                              <div className="unit" style={{ color: 'var(--fault)', whiteSpace: 'pre-wrap' }}>{rowNotice.message}</div>
                            ) : null}
                            {editing ? (
                              <div id={`pkeyrow-${p.provider_id}`} className="prov-editor">
                                {signIn ? (
                                  <ProviderSignIn
                                    key={`${signIn}:${p.provider_id}`}
                                    flow={signIn}
                                    providerId={p.provider_id}
                                    onDone={() => {
                                      closeKeyRow()
                                      invalidate()
                                    }}
                                    onCancel={closeKeyRow}
                                  />
                                ) : (
                                  <>
                                    <div style={{ display: 'flex', gap: 'var(--space-8)', alignItems: 'flex-end', flexWrap: 'wrap' }}>
                                      <div className="fld" style={{ flex: 1, minWidth: 260 }}>
                                        <KeyField
                                          idPrefix={`pk-${p.provider_id}`}
                                          label={`API key for ${p.display_name}`}
                                          mode={rowMode}
                                          onMode={setRowMode}
                                          apiKey={rowKey}
                                          onApiKey={setRowKey}
                                          apiKeyRef={rowRef}
                                          onApiKeyRef={setRowRef}
                                          knownRefs={knownRefs}
                                          // Where a pasted key lands for a provider
                                          // that already exists: always the minted
                                          // name, because that is what the
                                          // coordinator does with it -- keeping its
                                          // own reference and never overwriting one
                                          // the operator brought.
                                          destination={rotatesTo}
                                          displaced={p.api_key_ref && p.api_key_ref !== rotatesTo ? p.api_key_ref : null}
                                        />
                                      </div>
                                      <button
                                        type="button"
                                        onClick={() => void setKey(p)}
                                        disabled={busy === `key:${p.provider_id}` || !(rowMode === 'key' ? rowKey.trim() : rowRef.trim())}
                                      >
                                        {busy === `key:${p.provider_id}` ? 'Saving…' : 'Save key'}
                                      </button>
                                    </div>
                                    {rowError ? (
                                      <div className="label" style={{ color: 'var(--fault)', marginTop: 'var(--space-8)', whiteSpace: 'pre-wrap' }}>
                                        {rowError}
                                      </div>
                                    ) : null}
                                  </>
                                )}
                              </div>
                            ) : null}
                          </section>

                          {/* ── Models ──────────────────────────────────── */}
                          <section className="prov-sec">
                            <h4 className="label">
                              Models <span className="unit">· {served} served{p.catalogue_count != null ? ` of ${p.catalogue_count} published` : ''}</span>
                            </h4>
                            {p.models.length ? (
                              <StackTable className="prov-models" aria-label={`Models served from ${p.display_name}`}>
                                <thead>
                                  <tr>
                                    <th>Model</th>
                                    <th style={{ textAlign: 'right' }}>$/Mtok out</th>
                                    <th>State</th>
                                    <th>Upstream error</th>
                                    <th></th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {p.models.map((m) => {
                                    const circuit = (routing.data ?? [])
                                      .flatMap((c) => c.targets)
                                      .find((t) => t.target_id === `${p.provider_id}:${m.upstream_id}`)?.circuit
                                    return (
                                      <tr key={m.upstream_id}>
                                        <td className="mono">
                                          <a href={href({ ...parse('/models'), model: m.served_name })} onClick={openHistory}>
                                            {m.served_name}
                                          </a>
                                          {m.served_name !== m.upstream_id ? <div className="unit">{m.upstream_id}</div> : null}
                                        </td>
                                        <td className="num">
                                          {m.output_cost_per_mtok != null ? `$${m.output_cost_per_mtok.toFixed(3)}` : '—'}
                                        </td>
                                        <td className="unit prov-fill" style={{ color: m.admitting === false ? 'var(--warn)' : 'var(--ink-muted)' }}>
                                          {(() => {
                                            const st = m.admission_block ?? (m.admitting == null ? 'state unknown' : m.admitting ? 'admitting' : 'not admitting')
                                            return <div className="prov-clip" title={st}>{st}</div>
                                          })()}
                                          {circuit && circuit !== 'closed' ? <div>circuit {circuit.replace('_', ' ')}</div> : null}
                                        </td>
                                        <td className="unit prov-fill">
                                          <div className="prov-clip" title={m.last_error ?? undefined}>{m.last_error ?? '—'}</div>
                                        </td>
                                        <td className="unit">
                                          <a
                                            aria-label={`Rate-limit history for ${m.served_name}`}
                                            onClick={openHistory}
                                            href={href({
                                              ...parse('/usage/rate-limits'), dep: m.served_name,
                                              fprovider: p.provider_id,
                                              ftarget: `${p.provider_id}:${m.upstream_id}`, win: '30d',
                                            })}
                                          >Rate limits</a>
                                        </td>
                                      </tr>
                                    )
                                  })}
                                </tbody>
                              </StackTable>
                            ) : (
                              <div className="unit">Nothing served yet. Serve a model from its page on the Models tab.</div>
                            )}
                          </section>

                          {/* ── Provider ────────────────────────────────── */}
                          <section className="prov-sec">
                            <h4 className="label">Provider</h4>
                            <div className="prov-kv unit">
                              <span>catalogue refreshed {p.last_refreshed ? relativeTime(p.last_refreshed) : '—'}</span>
                              <a href={href({ ...parse('/usage/rate-limits'), fprovider: p.provider_id, win: '30d' })} onClick={openHistory}>
                                Rate-limit history
                              </a>
                            </div>
                            <div className="prov-actions">
                              <button
                                type="button"
                                className="prov-btn"
                                aria-expanded={showingBackup}
                                aria-controls={`pbackuprow-${p.provider_id}`}
                                onClick={() => setBackupRow(showingBackup ? null : p.provider_id)}
                              >
                                {showingBackup ? 'Hide backups' : 'Backs up…'}
                              </button>
                              <button
                                type="button"
                                className="prov-btn prov-remove"
                                onClick={() => void remove(p)}
                                disabled={busy === p.provider_id}
                              >
                                {busy === p.provider_id ? 'Removing…' : 'Remove provider'}
                              </button>
                            </div>
                            {showingBackup ? (
                              <div id={`pbackuprow-${p.provider_id}`} className="prov-editor">
                                <ProviderBackupPanel providerId={p.provider_id} />
                              </div>
                            ) : null}
                          </section>
                        </div>
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              )
            })}
          </tbody>
        </StackTable>
      </div>
      {addOpen ? (
        <section id="prov-add" className="prov-panel prov-add">
          <h4 className="label">Add a provider</h4>
          <ProviderAddForm
            providers={list}
            kinds={specs}
            knownRefs={knownRefs}
            onAdded={() => setAdding(false)}
          />
        </section>
      ) : null}

      {error ? (
        <div className="label" style={{ color: 'var(--fault)', marginTop: 'var(--space-8)', whiteSpace: 'pre-wrap' }}>
          {error}
        </div>
      ) : null}
    </div>
  )
}
