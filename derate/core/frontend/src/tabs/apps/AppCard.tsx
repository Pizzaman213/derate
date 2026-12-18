import { PhoneNote } from '../../components/PhoneNote'
import { useState } from 'react'
import type { AppEntry } from '../../api/appsTypes'
import { AppIcon } from '../../components/AppIcon'
import { Icon } from '../../components/Icon'
import { Lamp } from '../../components/Lamp'
import { Disclosure } from '../../components/Panel'
import { ScreenshotStrip } from '../../components/ScreenshotStrip'
import { Verbatim, VerbatimList } from '../../components/Verbatim'
import { useSelection } from '../../state/selection'
import { AppActions } from './AppActions'
import { AppAbout, AppLogs } from './AppPanels'
import { AppFacts } from './AppFacts'
import { openUrl, versionPill, viewOf } from './apps'

const LINKS: [keyof AppEntry['links'], string][] = [
  ['homepage', 'Homepage'],
  ['docs', 'Docs'],
  ['source', 'Source'],
]

/** One app in the catalog: who makes it and what it looks like, its state,
 *  its facts, and every action on it.
 *
 *  What a button may do comes from `viewOf`, over the server's answer; the
 *  only state here is which disclosures are open. There is no model picker:
 *  the server starts the app on `start_model` and the model is changed inside
 *  the app. `identities` are the coordinator's other names (its address and
 *  hostname), so Open can avoid the host this page's session cookie is set on. */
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
  const { openSheet } = useSelection()
  const [logsOpen, setLogsOpen] = useState(false)
  const [aboutOpen, setAboutOpen] = useState(false)

  const view = viewOf(app, docker)
  const fit = app.models.find((m) => m.name === app.start_model)
  const target = openUrl(app, window.location, identities)
  const version = versionPill(app.version.tested)
  const links = LINKS.filter(([k]) => app.links[k])

  return (
    <div className="card2 appcard">
      <div className="apphead">
        <AppIcon name={app.title} src={app.icon_url} size={40} />
        <div className="apptitle">
          <h3>{app.title}</h3>
          {app.publisher ? <span className="unit">{app.publisher}</span> : null}
        </div>
        <span className="appstate">
          <Lamp signal={view.lamp.signal} hollow={view.lamp.hollow} label={view.label} />
          <span aria-live="polite">{view.label}</span>
        </span>
      </div>
      <div className="apppills">
        {app.category ? <span className="pill">{app.category}</span> : null}
        {version ? (
          <span className="pill" title={app.version.date ? `tested ${app.version.date}` : undefined}>
            {version}
          </span>
        ) : null}
        {app.source === 'custom' ? <span className="pill">custom</span> : null}
        <PhoneNote text={version && app.version.date && `tested ${app.version.date}`} />
        {app.overrides ? <span className="pill">replaces built-in</span> : null}
      </div>
      {app.blurb ? <div className="unit">{app.blurb}</div> : null}
      {app.tags.length || links.length ? (
        <div className="apppills">
          {app.tags.map((t) => (
            <span key={t} className="pill">
              {t}
            </span>
          ))}
          {links.map(([k, label]) => (
            <a key={k} className="mdl-extlink" href={app.links[k]} target="_blank" rel="noopener noreferrer">
              {label} <Icon name="external-link" size={12} decorative />
            </a>
          ))}
        </div>
      ) : null}

      <ScreenshotStrip title={app.title} shots={app.screenshots} />

      <AppFacts app={app} target={target} />

      {view.sentence ? <Verbatim text={view.sentence} size="label" /> : null}
      {view.reasons.length ? <VerbatimList items={view.reasons} /> : null}
      {!app.installed && fit?.note ? <Verbatim text={fit.note} size="unit" /> : null}

      <AppActions
        app={app}
        view={view}
        target={target}
        onEdit={onEdit}
        onDetails={() => openSheet({ kind: 'app', id: app.id })}
      />

      {app.has_readme || app.has_changelog ? (
        <Disclosure summary="About" open={aboutOpen} onToggle={() => setAboutOpen((o) => !o)}>
          <AppAbout id={app.id} version={version} />
        </Disclosure>
      ) : null}
      {!app.foreign && (app.installed || app.state !== 'absent') ? (
        <Disclosure summary="Recent log lines" open={logsOpen} onToggle={() => setLogsOpen((o) => !o)}>
          <AppLogs id={app.id} />
        </Disclosure>
      ) : null}
    </div>
  )
}
