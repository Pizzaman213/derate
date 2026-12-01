import { useState } from 'react'
import { Icon } from '../components/Icon'
import { IssueList } from '../components/IssueList'
import { Verbatim } from '../components/Verbatim'
import { useBackend } from '../state/backend'
import { useApps, useTopology } from '../state/resources'
import { AppCard } from './apps/AppCard'
import { AppDefinitionDialog } from './apps/AppDefinitionDialog'
import { errorLines } from './apps/apps'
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
  const r = apps.data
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
          {r.apps.length === 0 ? (
            <div className="unit">
              No apps yet. Add one with Add app, or put a folder with an app.yaml in{' '}
              <span className="mono">{r.custom_dir}</span>.
            </div>
          ) : (
            <div className="appgrid">
              {r.apps.map((a) => (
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
              <h3>Definitions that did not load</h3>
              <div className="unit">Fix the file and press Reload catalog. The other apps are unaffected.</div>
              <IssueList
                label="Definitions that did not load"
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
