import { useState } from 'react'
import { Icon } from '../components/Icon'
import { IssueList } from '../components/IssueList'
import { Verbatim } from '../components/Verbatim'
import { useBackend } from '../state/backend'
import { useApps, useTopology } from '../state/resources'
import { AppCard } from './apps/AppCard'
import { AppDefinitionDialog } from './apps/AppDefinitionDialog'
import { categoriesPresent, errorLines, filterApps, SEARCH_FROM } from './apps/apps'
import './apps/apps.css'

/** `/apps`: one card per app in either catalog -- the built-in one in
 *  `derate/apps/` and the operator's own in `<data dir>/apps/`. Each app is a
 *  container on the coordinator that calls this cluster's /v1 with a key of
 *  its own. Adding one is a folder, or the Add app form, which writes that
 *  folder for you.
 *
 *  The topology is read for one thing: the coordinator's other names, so a
 *  card's Open can reach the app on a host this page's session cookie is not
 *  set on (see apps.ts `openUrl`). */
export function AppsTab() {
  const apps = useApps()
  const topology = useTopology()
  const { backend, invalidate } = useBackend()
  const [dialog, setDialog] = useState<{ edit: string | null } | null>(null)
  const [reloading, setReloading] = useState(false)
  const [errors, setErrors] = useState<string[]>([])
  const [category, setCategory] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const r = apps.data
  const chips = r ? categoriesPresent(r.categories, r.apps) : []
  const searchable = (r?.apps.length ?? 0) >= SEARCH_FROM
  // A chip whose last app was removed drops out; its filter must not linger.
  const active = category && chips.includes(category) ? category : null
  const shown = r ? filterApps(r.apps, active, searchable ? query : '') : []
  const coordinator = topology.data?.nodes.find((n) => n.role === 'coordinator')
  const identities = [coordinator?.address, coordinator?.hostname]

  const reload = async () => {
    setReloading(true)
    setErrors([])
    try {
      await backend.reloadApps()
      invalidate()
    } catch (e) {
      setErrors(errorLines(e))
    } finally {
      setReloading(false)
    }
  }

  const issues = (lines: string[]) => lines.map((message, i) => ({ id: String(i), level: 'error' as const, message }))

  return (
    <div className="appstab">
      <div className="appstab-head">
        <div>
          <h2>Apps</h2>
          <div className="unit">
            Each app runs in its own container on this coordinator and calls this cluster's /v1 with a key minted for it
            alone.
          </div>
        </div>
        <div className="appbtns">
          <button type="button" disabled={!r} onClick={() => setDialog({ edit: null })}>
            <Icon name="plus" size={12} decorative /> Add app
          </button>
          <button type="button" className="ghost" disabled={reloading} aria-busy={reloading} onClick={() => void reload()}>
            <Icon name="refresh" size={12} decorative /> {reloading ? 'Reloading…' : 'Reload catalog'}
          </button>
        </div>
      </div>

      {errors.length ? (
        <div role="alert">
          <IssueList label="Reloading the catalog" issues={issues(errors)} />
        </div>
      ) : null}

      {r ? (
        <>
          {!r.docker && r.docker_reason ? (
            <div role="alert">
              <Verbatim text={r.docker_reason} size="label" />
            </div>
          ) : null}
          {chips.length > 1 || searchable ? (
            <div className="appfilters">
              {chips.length > 1 ? (
                <div className="chips" role="group" aria-label="Category">
                  <button type="button" aria-pressed={active === null} onClick={() => setCategory(null)}>
                    All
                  </button>
                  {chips.map((c) => (
                    <button key={c} type="button" aria-pressed={active === c} onClick={() => setCategory(c)}>
                      {c}
                    </button>
                  ))}
                </div>
              ) : null}
              {searchable ? (
                <label className="appsearch">
                  <Icon name="search" size={14} decorative />
                  <input
                    type="search"
                    aria-label="Search apps"
                    placeholder="Search apps"
                    spellCheck={false}
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                  />
                </label>
              ) : null}
            </div>
          ) : null}
          {r.apps.length === 0 ? (
            <div className="unit">
              No apps yet. Add one with Add app, or put a folder with an app.yaml in{' '}
              <span className="mono">{r.custom_dir}</span>.
            </div>
          ) : shown.length === 0 ? (
            <div className="unit">No app matches. Clear the search or pick All.</div>
          ) : (
            <div className="appgrid">
              {shown.map((a) => (
                <AppCard
                  key={a.id}
                  app={a}
                  docker={r.docker}
                  identities={identities}
                  onEdit={a.editable ? () => setDialog({ edit: a.id }) : undefined}
                />
              ))}
            </div>
          )}
          {r.problems.length ? (
            <div className="card2">
              <h3>Problems in the catalog</h3>
              <div className="unit">
                A definition with a problem is left out; a picture with one is left off its card. Fix the file and press
                Reload catalog. Everything else is unaffected.
              </div>
              <IssueList
                label="Problems in the catalog"
                issues={issues(r.problems.map((p) => `${p.source} ${p.folder}: ${p.problem}`))}
              />
            </div>
          ) : null}
          <div className="unit">
            Your own apps live in <span className="mono">{r.custom_dir}</span> and are kept across upgrades.
          </div>
        </>
      ) : apps.error ? (
        <div role="alert">
          <IssueList label="Reading the apps" issues={issues(errorLines(apps.error))} />
        </div>
      ) : (
        <div className="unit" aria-busy="true" aria-live="polite">
          Reading…
        </div>
      )}

      {dialog && r ? (
        <AppDefinitionDialog
          editId={dialog.edit}
          defaults={r.defaults}
          limits={r.media_limits}
          categories={r.categories}
          app={dialog.edit ? (r.apps.find((a) => a.id === dialog.edit) ?? null) : null}
          onClose={() => setDialog(null)}
          onSaved={() => {
            setDialog(null)
            invalidate()
          }}
        />
      ) : null}
    </div>
  )
}
