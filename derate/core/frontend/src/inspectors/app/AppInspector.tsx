import { useState } from 'react'
import { AppIcon } from '../../components/AppIcon'
import { Lamp } from '../../components/Lamp'
import { Disclosure } from '../../components/Panel'
import { Verbatim, VerbatimList } from '../../components/Verbatim'
import { useApps, useTopology } from '../../state/resources'
import { plainClick, useRouter } from '../../state/router'
import { Gone } from '../../shell/Gone'
import { AppActions } from '../../tabs/apps/AppActions'
import { AppFacts } from '../../tabs/apps/AppFacts'
import { AppAbout, AppLogs } from '../../tabs/apps/AppPanels'
import { openUrl, versionPill, viewOf } from '../../tabs/apps/apps'
import { KeyStats } from '../../tabs/keys/KeyStats'
import { goneText, logsOpen, pickEntry, sections, topologyApp, usageView, type Section } from './appSheet'

/** One app (`?open=app:<id>`), opened by double-clicking its block on the
 *  Cluster canvas or from its card's Details. Thin: every part is the Apps
 *  card's own (`AppFacts`, `AppActions`, `AppLogs`, `AppAbout`) or the key
 *  page's (`KeyStats`), so the figures match the Usage screen by
 *  construction. Left: what you act on, then what it printed and what it is.
 *  Right: what its key used. The decisions are appSheet.ts's. */
export function AppInspector({ id, onClose }: { id: string; onClose: () => void }) {
  // Polled only while the sheet is open: the Apps report (state, key, job)
  // and the topology (the coordinator's names for Open, and `usage: null`).
  const apps = useApps()
  const topology = useTopology()
  const { route, linkTo, navigate } = useRouter()
  const entry = pickEntry(apps.data, id)
  const topo = topologyApp(topology.data?.nodes, id)

  if (!entry) {
    if (!apps.data) {
      // The report could not be read: say why, and keep a way out -- a
      // "Reading…" that never ends is the failure this replaced.
      if (apps.error) {
        return (
          <div>
            <div className="appsheethead">
              <span className="label mono">{id}</span>
              <button type="button" className="sheet-close" onClick={onClose}>
                Close
              </button>
            </div>
            <Verbatim text={apps.error.message} />
          </div>
        )
      }
      return (
        <div className="unit" aria-busy="true">
          Reading…
        </div>
      )
    }
    return <Gone id={id} onClose={onClose} text={goneText(id, topo?.title)} />
  }

  const coordinator = topology.data?.nodes.find((n) => n.role === 'coordinator')
  const view = viewOf(entry, apps.data?.docker ?? true)
  const target = openUrl(entry, window.location, [coordinator?.address, coordinator?.hostname])
  const usage = usageView(entry, topo)
  const cols = sections(entry)
  const version = versionPill(entry.version.tested)

  return (
    <div>
      <div className="nodehead">
        <div className="appsheethead">
          <span className="appsheettitle">
            <AppIcon name={entry.title} src={entry.icon_url} size={40} />
            <span className="apptitle">
              <span className="label" style={{ fontSize: 'var(--size-title)' }}>
                {entry.title}
              </span>
              <span className="unit">
                {[entry.publisher, entry.category, version].filter(Boolean).join(' · ')}
              </span>
            </span>
            <span className="appstate">
              <Lamp signal={view.lamp.signal} hollow={view.lamp.hollow} label={view.label} />
              <span aria-live="polite">{view.label}</span>
            </span>
          </span>
          <span className="appsheetbtns">
            {/* Open is AppActions' (it knows when the app can be opened).
                "Apps →" only where it goes somewhere: not over /apps itself.
                Replace, not push: Back from /apps should not reopen this. */}
            {route.dest !== 'apps' ? (
              <a
                href={linkTo({ dest: 'apps', sheet: null })}
                onClick={(e) => {
                  if (!plainClick(e)) return
                  e.preventDefault()
                  navigate({ dest: 'apps', sheet: null }, { replace: true })
                }}
              >
                Apps →
              </a>
            ) : null}
            <button type="button" className="sheet-close" onClick={onClose}>
              Close
            </button>
          </span>
        </div>
      </div>

      <div className="nodegrid appsheet" style={{ marginTop: 'var(--space-14)' }}>
        <div>
          {cols.map((s) => (
            <LeftSection key={s} section={s} entry={entry} view={view} target={target} onRemoved={onClose} />
          ))}
        </div>
        <div>
          {usage.kind === 'stats' ? (
            <KeyStats keyId={usage.keyId} />
          ) : (
            <div className="card2">
              <h3>Usage</h3>
              <div className="unit">{usage.text}</div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

function LeftSection({
  section,
  entry,
  view,
  target,
  onRemoved,
}: {
  section: Section
  entry: NonNullable<ReturnType<typeof pickEntry>>
  view: ReturnType<typeof viewOf>
  target: ReturnType<typeof openUrl>
  onRemoved: () => void
}) {
  // Opens on its own when something is wrong (a failed install, a dead
  // container); after that it is the operator's.
  const [logs, setLogs] = useState(() => logsOpen(entry))
  const [about, setAbout] = useState(false)
  switch (section) {
    case 'controls':
      return (
        <div className="card2 appcard">
          <AppFacts app={entry} target={target} />
          {view.sentence ? <Verbatim text={view.sentence} size="label" /> : null}
          {view.reasons.length ? <VerbatimList items={view.reasons} /> : null}
          <AppActions app={entry} view={view} target={target} onRemoved={onRemoved} />
        </div>
      )
    case 'logs':
      return (
        <Disclosure summary="Recent log lines" open={logs} onToggle={() => setLogs((o) => !o)}>
          <AppLogs id={entry.id} />
        </Disclosure>
      )
    case 'about':
      return (
        <Disclosure summary="About" open={about} onToggle={() => setAbout((o) => !o)}>
          <AppAbout id={entry.id} version={versionPill(entry.version.tested)} />
        </Disclosure>
      )
    default: {
      const never: never = section
      return never
    }
  }
}
