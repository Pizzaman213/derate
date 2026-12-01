import { useEffect, useState } from 'react'
import type { AppEntry } from '../../api/appsTypes'
import { Icon } from '../../components/Icon'
import { Lamp } from '../../components/Lamp'
import { Disclosure } from '../../components/Panel'
import { Verbatim, VerbatimList } from '../../components/Verbatim'
import { useBackend } from '../../state/backend'
import { AppActions } from './AppActions'
import { AppFacts } from './AppFacts'
import { defaultModel, errorLines, fitOf, openUrl, viewOf } from './apps'

/** One app in the catalog: its state, its facts, and every action on it.
 *
 *  What a button may do comes from `viewOf`, over the server's answer; the
 *  only state here is the model picked in the dropdown. `identities` are the
 *  coordinator's other names (its address and hostname), so Open can avoid
 *  the host this page's session cookie is set on. */
export function AppCard({
  app,
  docker,
  identities,
  onEdit,
}: {
  app: AppEntry
  docker: boolean
  identities: (string | null | undefined)[]
  onEdit?: () => void
}) {
  const [picked, setPicked] = useState(() => defaultModel(app))
  const [logsOpen, setLogsOpen] = useState(false)

  // The first fit model arrives with the first poll; keep a choice once made.
  useEffect(() => {
    if (!picked) setPicked(defaultModel(app))
  }, [app, picked])

  const view = viewOf(app, picked, docker)
  const fit = fitOf(app, picked)
  const target = openUrl(app, window.location, identities)

  return (
    <div className="card2 appcard">
      <div className="apphead">
        <h3>{app.title}</h3>
        {app.source === 'custom' ? <span className="pill">custom</span> : null}
        {app.overrides ? <span className="pill">replaces built-in</span> : null}
        <span className="appstate">
          <Lamp signal={view.lamp.signal} hollow={view.lamp.hollow} label={view.label} />
          <span aria-live="polite">{view.label}</span>
        </span>
      </div>
      {app.blurb ? <div className="unit">{app.blurb}</div> : null}

      <AppFacts app={app} view={view} picked={picked} onPick={setPicked} target={target} />

      {view.sentence ? <Verbatim text={view.sentence} size="label" /> : null}
      {view.reasons.length ? <VerbatimList items={view.reasons} /> : null}
      {fit?.note && view.state !== 'refused' ? <Verbatim text={fit.note} size="unit" /> : null}

      <AppActions app={app} view={view} picked={picked} target={target} onEdit={onEdit} />

      {app.installed || app.state !== 'absent' ? (
        <Disclosure summary="Recent log lines" open={logsOpen} onToggle={() => setLogsOpen((o) => !o)}>
          <AppLogs id={app.id} />
        </Disclosure>
      ) : null}
    </div>
  )
}

/** The container's last lines, fetched only while the disclosure is open and
 *  refreshed on request: a log tail is a look, not a stream. Drawn in the
 *  same `.logbox` frame as a deployment's backend log. */
function AppLogs({ id }: { id: string }) {
  const { backend } = useBackend()
  const [lines, setLines] = useState<string[] | null>(null)
  const [error, setError] = useState<string[]>([])
  const [round, setRound] = useState(0)
  const [pending, setPending] = useState(false)

  useEffect(() => {
    let live = true
    setPending(true)
    backend
      .appLogs(id, 50)
      .then((r) => {
        if (!live) return
        setLines(r.lines)
        setError([])
      })
      .catch((e) => live && setError(errorLines(e)))
      .finally(() => live && setPending(false))
    return () => {
      live = false
    }
  }, [backend, id, round])

  return (
    <div className="logbox">
      <h4>
        <span>
          container log
          {lines ? <span className="unit"> · {lines.length} lines</span> : null}
        </span>
        <button type="button" onClick={() => setRound((n) => n + 1)} disabled={pending}>
          <Icon name="refresh" size={12} decorative /> {pending ? 'Reading…' : 'Refresh'}
        </button>
      </h4>
      {error.length ? <VerbatimList items={error} /> : null}
      {lines !== null && lines.length > 0 ? <pre className="mono body">{lines.join('\n')}</pre> : null}
      {lines !== null && lines.length === 0 ? <div className="unit">The container has written nothing yet.</div> : null}
    </div>
  )
}
