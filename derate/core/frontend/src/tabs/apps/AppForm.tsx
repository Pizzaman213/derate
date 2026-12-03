import type { EnvKind } from '../../api/appsTypes'
import { Icon } from '../../components/Icon'
import { Select } from '../../components/Select'
import { AppMedia, type MediaState } from './AppMedia'
import type { AppEntry, MediaLimits } from '../../api/appsTypes'
import { ENV_KINDS, EXPIRY_DAYS, type FormState } from './definition'

type Set = <K extends keyof FormState>(key: K, value: FormState[K]) => void

/** The Add app form's fields. Every value is the text in its input (see
 *  definition.ts); nothing here decides whether the definition is valid --
 *  Validate asks the server, which applies the loader's own rules. */
export function AppForm({
  form,
  set,
  editing,
  onIdTyped,
  categories,
  app,
  media,
  onMedia,
  limits,
}: {
  /** The server's `media_limits`, for the Media section's checks and hints. */
  limits: MediaLimits
  form: FormState
  set: Set
  /** The id is the folder name, so an existing definition's is fixed. */
  editing: boolean
  onIdTyped(): void
  /** The server's category list (`GET /api/apps` `categories`). */
  categories: string[]
  /** The app being edited, for its current media; null when adding. */
  app: AppEntry | null
  media: MediaState
  onMedia(next: MediaState): void
}) {
  const env = (i: number, patch: Partial<FormState['env'][number]>) =>
    set('env', form.env.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  const file = (i: number, patch: Partial<FormState['files'][number]>) =>
    set('files', form.files.map((r, j) => (j === i ? { ...r, ...patch } : r)))

  const field = (key: keyof FormState, label: string, opts: { placeholder?: string; mono?: boolean; wide?: boolean } = {}) => (
    <div className={`fld${opts.wide ? ' appwide' : ''}`}>
      <label htmlFor={`appdef-${key}`}>{label}</label>
      <input
        id={`appdef-${key}`}
        className={opts.mono ? 'mono' : undefined}
        value={String(form[key])}
        placeholder={opts.placeholder}
        spellCheck={false}
        disabled={key === 'id' && editing}
        onChange={(e) => {
          if (key === 'id') onIdTyped()
          set(key, e.target.value as never)
        }}
      />
    </div>
  )

  return (
    <div className="appform">
      {field('title', 'Name', { placeholder: 'Open WebUI' })}
      {field('id', 'Id', { placeholder: 'open-webui', mono: true })}
      {field('image', 'Image (pinned tag)', { placeholder: 'ghcr.io/open-webui/open-webui:v0.6.5', mono: true, wide: true })}
      {field('port', 'Web port', { placeholder: '3000', mono: true })}
      {field('path', 'Web path', { placeholder: '/', mono: true })}
      {field('data', 'Data folder in the container', { placeholder: '/app/backend/data', mono: true })}
      {field('command', 'Command (optional)', { placeholder: 'serve --port 3000', mono: true })}
      <div className="fld">
        <span className="applabel">Built for</span>
        <span className="appbtns">
          <label className="appcheck">
            <input type="checkbox" checked={form.arm64} onChange={(e) => set('arm64', e.target.checked)} /> arm64
          </label>
          <label className="appcheck">
            <input type="checkbox" checked={form.amd64} onChange={(e) => set('amd64', e.target.checked)} /> amd64
          </label>
        </span>
      </div>

      <div className="appwide">
        <span className="applabel">Environment</span>
        {form.env.map((r, i) => (
          <div className="appenvrow" key={i}>
            <input
              aria-label={`Variable ${i + 1} name`}
              className="mono"
              value={r.name}
              placeholder="NAME"
              spellCheck={false}
              onChange={(e) => env(i, { name: e.target.value })}
            />
            <Select<EnvKind>
              aria-label={`Variable ${i + 1} value kind`}
              value={r.kind}
              options={ENV_KINDS}
              onChange={(kind) => env(i, { kind })}
            />
            {r.kind === 'fixed' ? (
              <input
                aria-label={`Variable ${i + 1} value`}
                className="mono"
                value={r.value}
                spellCheck={false}
                onChange={(e) => env(i, { value: e.target.value })}
              />
            ) : (
              <span className="unit mono">{`{{${r.kind}}}`}</span>
            )}
            <button
              type="button"
              className="ghost"
              aria-label={`Remove variable ${i + 1}`}
              onClick={() => set('env', form.env.filter((_, j) => j !== i))}
            >
              <Icon name="trash" size={12} decorative />
            </button>
          </div>
        ))}
        <button type="button" className="ghost" onClick={() => set('env', [...form.env, { name: '', kind: 'fixed', value: '' }])}>
          <Icon name="plus" size={12} decorative /> Variable
        </button>
      </div>

      <div className="appwide">
        <span className="applabel">What the model must support</span>
        <span className="appbtns">
          <label className="appcheck">
            <input type="checkbox" checked={form.tools} onChange={(e) => set('tools', e.target.checked)} /> Tool calling
          </label>
          <input
            aria-label="Minimum context in tokens"
            className="mono"
            value={form.minContext}
            placeholder="minimum context, tokens"
            onChange={(e) => set('minContext', e.target.value)}
          />
        </span>
      </div>

      <div className="appwide">
        <label className="appcheck">
          <input type="checkbox" checked={form.login} onChange={(e) => set('login', e.target.checked)} /> derate generates a
          login for the app's page
        </label>
        {form.login ? (
          <span className="appbtns">
            <input
              aria-label="Variable for the user name"
              className="mono"
              value={form.userEnv}
              placeholder="USER variable"
              onChange={(e) => set('userEnv', e.target.value)}
            />
            <input
              aria-label="Variable for the password"
              className="mono"
              value={form.passwordEnv}
              placeholder="PASSWORD variable"
              onChange={(e) => set('passwordEnv', e.target.value)}
            />
            <label className="appcheck">
              <input type="checkbox" checked={form.loginReset} onChange={(e) => set('loginReset', e.target.checked)} /> the
              app reads it on every start (untick for one that reads it only at first start, like Open WebUI)
            </label>
          </span>
        ) : null}
      </div>

      <div className="appwide">
        <span className="applabel">Files written into the data folder</span>
        {form.files.map((r, i) => (
          <div className="appfilerow" key={i}>
            <input
              aria-label={`File ${i + 1} path`}
              className="mono"
              value={r.path}
              placeholder="config.yaml"
              onChange={(e) => file(i, { path: e.target.value })}
            />
            <textarea
              aria-label={`File ${i + 1} content`}
              className="apptext"
              rows={4}
              value={r.content}
              spellCheck={false}
              onChange={(e) => file(i, { content: e.target.value })}
            />
            <button
              type="button"
              className="ghost"
              aria-label={`Remove file ${i + 1}`}
              onClick={() => set('files', form.files.filter((_, j) => j !== i))}
            >
              <Icon name="trash" size={12} decorative />
            </button>
          </div>
        ))}
        <button type="button" className="ghost" onClick={() => set('files', [...form.files, { path: '', content: '' }])}>
          <Icon name="plus" size={12} decorative /> File
        </button>
      </div>

      {field('readyPath', 'Ready check path (optional)', { placeholder: '/health', mono: true })}
      {field('readyStatus', 'Ready status codes', { placeholder: '200, 401', mono: true })}
      {field('rpm', 'Key: requests per minute', { mono: true })}
      {field('maxConcurrent', 'Key: requests at once', { mono: true })}
      <div className="fld">
        <label htmlFor="appdef-expiry">Key lifetime, days</label>
        <Select
          id="appdef-expiry"
          value={form.expiryDays}
          options={EXPIRY_DAYS.map((d) => ({ value: d, label: d }))}
          onChange={(v) => set('expiryDays', v)}
        />
      </div>
      {field('publisher', 'Publisher')}
      {field('licence', 'Licence')}
      <div className="fld">
        <label htmlFor="appdef-category">Category</label>
        <Select
          id="appdef-category"
          value={form.category}
          options={categories.map((c) => ({ value: c, label: c }))}
          onChange={(v) => set('category', v)}
        />
      </div>
      {field('tags', 'Tags, comma-separated', { placeholder: 'agent, memory' })}
      {field('blurb', 'One-line description', { wide: true })}
      {field('homepage', 'Homepage (https)', { mono: true, placeholder: 'https://…' })}
      {field('docs', 'Docs (https)', { mono: true, placeholder: 'https://…' })}
      {field('source', 'Source (https)', { mono: true, placeholder: 'https://github.com/…' })}
      {field('versionTested', 'Version tested', { mono: true, placeholder: '0.23.5' })}
      {field('versionDate', 'Tested on', { mono: true, placeholder: '2026-11-30' })}
      <AppMedia app={app} media={media} onMedia={onMedia} limits={limits} />
    </div>
  )
}
