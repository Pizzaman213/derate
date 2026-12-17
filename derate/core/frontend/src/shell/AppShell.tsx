import { useEffect, useRef, useState } from 'react'
import { Icon } from '../components/Icon'
import { useAuth } from '../state/auth'
import { useBackend } from '../state/backend'
import { MetricsProvider } from '../state/metrics'
import { SelectionProvider } from '../state/selection'
import { HoverProvider } from '../state/hover'
import { TelemetryProvider } from '../state/telemetry'
import { useRouter, type Dest } from '../state/router'
import { usePhone } from '../state/usePhone'
import { BottomNav } from './BottomNav'
import { BAR, DESTS } from './destinations'
import { Header } from './Header'
import { HealthBanner } from './HealthBanner'
import { Sheet } from './Sheet'
import { DashboardTab } from '../tabs/DashboardTab'
import { ModelsTab } from '../tabs/ModelsTab'
import { ClusterTab } from '../tabs/ClusterTab'
import { ChatTab } from '../tabs/ChatTab'
import { AppsTab } from '../tabs/AppsTab'
import { SettingsTab } from '../tabs/SettingsTab'
import { SetupTab } from '../tabs/SetupTab'
import { LoginTab } from '../tabs/login/LoginTab'
import { UsageTab } from '../tabs/UsageTab'
import { Sidebar } from '../sidebar/Sidebar'

// `Dest` is the router's -- the set of destinations and the set of path
// segments are the same set, and defining it twice is how they drift apart.
export type { Dest }

/** The chrome: header, the four destinations, the collapsible sidebar, and the
 *  one sheet. What each destination and each sidebar section actually shows is
 *  a later package's job (mockups-next: tabs/Dashboard, tabs/Cluster,
 *  tabs/Spend, tabs/Settings, sidebar/*) -- this file only builds the frame
 *  they land in and keeps it navigable on its own.
 *
 *  `SelectionProvider` lives here rather than in main.tsx: selection (which
 *  node, which link, which deployment, which sheet) is shell state, needed by
 *  `Sheet` below and by every destination and sidebar section a later package
 *  adds, and nothing outside the shell has a reason to reach it. */
/** Destinations that are themselves a split and want the full width.
 *
 *  Models puts a master list beside a detail pane; with the roster rail open as
 *  well that is three columns on a 1440px screen and the detail pane ends up
 *  narrower than the list feeding it. */
const WIDE: ReadonlySet<Dest> = new Set<Dest>(['models'])

/** Send a coordinator that nobody has set up to the setup screen -- every time
 *  the destination changes, not just once, and regardless of where the user
 *  started. A typed URL, a bookmark or Back is not permission to skip setup;
 *  only finishing the wizard (or already having a deployment or provider) is.
 *  `replace` rather than a push, so Back does not land on the screen they
 *  were bounced out of.
 *
 *  Latches once /api/setup reports complete: setup cannot become incomplete
 *  again mid-session, so there is no reason to keep asking.
 *
 *  A failed request does nothing. The dashboard on a fresh install is a thin
 *  screen, but it is a working one, and a coordinator that cannot answer
 *  /api/setup has a bigger problem than onboarding.
 *
 *  Runs inside the frame only, so it asks once a session exists: /api/setup
 *  answers nothing to a browser without one. */
function useFirstRunRedirect(dest: Dest) {
  const { backend } = useBackend()
  const { navigate } = useRouter()
  const completed = useRef(false)

  useEffect(() => {
    if (completed.current || dest === 'setup') return
    let live = true
    backend
      .setup()
      .then((status) => {
        if (!live) return
        if (status.completed) {
          completed.current = true
          return
        }
        navigate({ dest: 'setup' }, { replace: true })
      })
      .catch(() => {})
    return () => {
      live = false
    }
  }, [backend, navigate, dest])
}

/** Which screen this browser may see, from `GET /api/auth/state`.
 *
 *  No admin yet -> /setup, whose first step creates one. An admin but no
 *  session -> /login, from anywhere, with `replace` so Back does not return to
 *  a screen that would only bounce again. A session on /login -> the
 *  dashboard. Until the first answer nothing renders: a frame drawn before it
 *  would fire a dozen polls that all 401. */
function useAuthGate(dest: Dest): 'wait' | 'setup' | 'login' | 'in' {
  const { state } = useAuth()
  const { navigate } = useRouter()

  const gate: 'wait' | 'setup' | 'login' | 'in' =
    state === null
      ? 'wait'
      : !state.admin_exists
        ? 'setup'
        : !state.authenticated
          ? 'login'
          : 'in'

  useEffect(() => {
    if (gate === 'setup' && dest !== 'setup') navigate({ dest: 'setup' }, { replace: true })
    if (gate === 'login' && dest !== 'login') navigate({ dest: 'login' }, { replace: true })
    if (gate === 'in' && dest === 'login') navigate({ dest: 'dash' }, { replace: true })
  }, [gate, dest, navigate])

  return gate
}

export function AppShell() {
  const { route } = useRouter()
  const dest = route.dest
  const gate = useAuthGate(dest)

  if (gate === 'wait') return null
  // Before the frame, and deliberately not one of the sections below. On a
  // fresh install the header, the roster rail and every panel are empty, and a
  // chrome around four empty boxes is a worse first impression than no chrome.
  // It is still a real destination with a real URL, so it can be linked,
  // reloaded and re-run by typing it. Its first step creates the admin, and
  // the steps after it run with that admin's session.
  if (gate === 'setup' || (gate === 'in' && dest === 'setup')) return <SetupTab />
  if (gate === 'login') return <LoginTab />

  // Under the gate, so nothing streams or polls before there is a session.
  return (
    <MetricsProvider>
      <TelemetryProvider>
        <Frame dest={dest} />
      </TelemetryProvider>
    </MetricsProvider>
  )
}

function Frame({ dest }: { dest: Dest }) {
  useFirstRunRedirect(dest)
  const phone = usePhone()
  // Collapsed until somebody opens it: the rail is on demand, on every load and
  // every destination. Nothing opens it for them, and nothing remembers an
  // earlier opening across reloads.
  const [sidebarOpen, setSidebarOpen] = useState(false)
  // What the sidebar was before a wide destination collapsed it, so leaving
  // one restores the choice rather than silently reopening a rail somebody had
  // deliberately closed.
  const restore = useRef<boolean | null>(null)
  // Mirrors the state so the effect below can read the current value without
  // taking it as a dependency -- it must run when the destination changes and
  // not when somebody toggles the rail.
  const openRef = useRef(false)
  const setSidebar = (open: boolean) => {
    openRef.current = open
    setSidebarOpen(open)
  }

  // Keyed on the destination rather than on the click that caused it: a
  // destination now also arrives from the Back button and from a pasted link,
  // and a rail that only collapsed when you clicked the tab yourself would
  // leave a shared /models link rendering its split in two thirds of the width.
  useEffect(() => {
    if (WIDE.has(dest)) {
      if (restore.current === null) restore.current = openRef.current
      setSidebar(false)
    } else if (restore.current !== null) {
      setSidebar(restore.current)
      restore.current = null
    }
  }, [dest])

  return (
    <SelectionProvider>
      <HoverProvider>
      <Header dest={dest} />
      <HealthBanner />

      <div className={sidebarOpen ? 'wrap' : 'wrap narrow'}>
        {phone ? null : (
          <div className="rail">
            <button
              type="button"
              className="tab"
              aria-controls="side"
              aria-expanded={sidebarOpen}
              aria-label={sidebarOpen ? 'Hide sidebar' : 'Show sidebar'}
              title={sidebarOpen ? 'Hide sidebar' : 'Show sidebar'}
              onClick={() => {
                // An explicit toggle overrides the automatic collapse, including
                // on the way back out: once somebody has said what they want the
                // rail to do here, restoring an older value would fight them.
                restore.current = null
                setSidebar(!openRef.current)
              }}
            >
              <Icon name="chevron-right" size={12} decorative />
            </button>
          </div>
        )}

        {/* Sections rather than tabpanels: the header's destinations are links
            to their own URLs now, not tabs, and a tabpanel with no tab pointing
            at it is a promise to a screen reader that nothing keeps. Each one
            still stays mounted while hidden, which is what keeps a destination's
            in-flight polls and scroll position across a visit elsewhere. */}
        <main>
          {/* The bar says More for these, so the page says which. */}
          {phone && !BAR.includes(dest) ? <h1 className="pagetitle">{DESTS.find((d) => d.id === dest)?.label}</h1> : null}
          <section aria-label="Dashboard" hidden={dest !== 'dash'}>
            <DashboardTab />
          </section>
          <section aria-label="Models" hidden={dest !== 'models'}>
            <ModelsTab />
          </section>
          <section aria-label="Cluster" hidden={dest !== 'cluster'}>
            {/* React Flow measures its viewport; under `hidden` it measures
                zero, so the canvas mounts only while this is on screen. */}
            <ClusterTab active={dest === 'cluster'} />
          </section>
          <section aria-label="Chat" hidden={dest !== 'chat'}>
            <ChatTab />
          </section>
          <section aria-label="Apps" hidden={dest !== 'apps'}>
            {/* Mounted only while showing: its poll runs every 2 s during an
                install, and nothing else on screen reads it. */}
            {dest === 'apps' ? <AppsTab /> : null}
          </section>
          <section aria-label="Usage" hidden={dest !== 'usage'}>
            <UsageTab />
          </section>
          <section aria-label="Settings" hidden={dest !== 'settings'}>
            <SettingsTab />
          </section>
        </main>

        {/* A phone has no room beside the page, and under it nobody finds it:
            there the header's StatusButton opens the same sidebar as a sheet. */}
        {phone ? null : (
          <aside id="side">
            <div className="inner">
              <Sidebar />
            </div>
          </aside>
        )}
      </div>
      {phone ? <BottomNav dest={dest} /> : null}

      <Sheet />
      </HoverProvider>
    </SelectionProvider>
  )
}

