import { useRouter } from '../state/router'
import { SETTINGS_SUBS, type SettingsSub } from '../state/routes'
import { CoordinatorCard } from './settings/CoordinatorCard'
import { ApiTokenCard } from './settings/ApiTokenCard'
import { TailscaleCard } from './settings/TailscaleCard'
import { AddNodeCard } from './settings/AddNodeCard'
import { NodesCard } from './settings/NodesCard'
import { InstanceCard } from './settings/InstanceCard'
import { ProvidersCard } from './settings/ProvidersCard'
import { ClusterCard } from './settings/ClusterCard'
import { ContainmentCard } from './settings/ContainmentCard'
import { ReliabilityCard } from './settings/ReliabilityCard'
import { MemorySafeguardsCard } from './settings/MemorySafeguardsCard'
import { AdminsCard } from './settings/AdminsCard'
import { SessionsCard } from './settings/SessionsCard'
import { PricingCard } from './settings/PricingCard'
import { AppearanceCard } from './settings/AppearanceCard'
import { UpdateCard } from './settings/UpdateCard'
import { EnginesSection } from './settings/EnginesSection'
import { ScopeCards } from './settings/ScopeCards'
import { FilesystemsCard } from './storage/FilesystemsCard'
import { ModelCacheCard } from './storage/ModelCacheCard'
import { EstateCard } from './storage/EstateCard'
import { CollectionCard } from './storage/CollectionCard'
import { AuditTab } from './audit/AuditTab'

// The ids and their order are `SETTINGS_SUBS` in state/routes.ts, which is
// what the path is parsed against; a Record so a section added there without a
// label here is a type error rather than a tab with no button. Connection is
// first for the same reason Coordinator used to be the first card: it is the
// one section that still works when the connection does not, and every other
// section is empty until the address in it is right.
const LABEL: Record<SettingsSub, string> = {
  connection: 'Connection',
  nodes: 'Nodes',
  instance: 'Instance',
  storage: 'Storage',
  providers: 'Providers',
  policy: 'Policy',
  admins: 'Admins',
  audit: 'Audit log',
  update: 'Update',
  engines: 'Engines',
  appearance: 'Appearance',
  about: 'About',
}
const SUBS = SETTINGS_SUBS.map((id) => ({ id, label: LABEL[id] }))

/** The Settings destination: which coordinator this browser talks to, the
 *  machines and providers behind it, what they are allowed to cost, what they
 *  are spending their disk on, and what this project has said it will not
 *  build.
 *
 *  Eleven sub-tabs (`.subs`, the same bar the Dashboard uses) rather than the
 *  one nine-card column this used to be. The column was not merely long: it
 *  ran four unrelated jobs together, and roughly half its height was the
 *  About cards, which are documentation and never change. Splitting on the
 *  job puts every screen inside one viewport.
 *
 *  The section is in the path (`/settings/admins`, `/settings/storage`), the
 *  way /usage's panes are, so a section can be linked, reloaded and stepped
 *  back through. Picking one pushes. A path that names none -- the bare
 *  `/settings`, or the header's link from another screen -- opens Instance
 *  when the address bar already names a node (`?node=&dep=`, the same global
 *  selection every other screen shares) and Connection otherwise; that rule
 *  is `defaultSection` in state/routes.ts, not here.
 *
 *  Storage joined this tab rather than staying its own destination: it is the
 *  same job as Nodes -- reading facts off the machines behind this
 *  coordinator -- and the four cards (`tabs/storage/*`) moved in unchanged,
 *  including the docstring on why disk is read on demand and never sampled.
 *
 *  Every section stays mounted and is hidden with `hidden`, not unmounted.
 *  Add a node holds a minted enrollment token, its countdown, and the list of
 *  machines that have turned up since -- state a tab switch must not throw
 *  away -- and the same is true of a half-typed coordinator address.
 *
 *  The audit log joined beside Admins rather than staying its own header
 *  destination: it is the record of what admins did, read by the same
 *  people who manage them, and it does not need a top-level slot. It keeps
 *  its filters across a sub-tab switch for the same mounted-and-hidden
 *  reason as everything else here.
 *
 *  Appearance joined the same way: the dark-mode select used to sit in the
 *  header, next to the destination tabs, which put a local-only preference
 *  in the one bar every screen shares. It reads and writes `theme.ts`, the
 *  same module the header now calls once on load to apply whatever was
 *  stored.
 *
 *  Ported from mockups-next/js/settings.js + derate.html's `#d-settings`
 *  section, plus AddNodeCard, which the mockup gestured at with an address
 *  form it could not wire up. */
export function SettingsTab() {
  const { route, navigate } = useRouter()
  const sub: SettingsSub = route.section ?? 'connection'

  return (
    <div>
      <div className="subs" role="tablist" aria-label="Settings sections">
        {SUBS.map((s) => (
          <button
            key={s.id}
            id={`st-tab-${s.id}`}
            role="tab"
            type="button"
            aria-selected={sub === s.id}
            aria-controls={`st-${s.id}`}
            onClick={() => navigate({ dest: 'settings', section: s.id })}
          >
            {s.label}
          </button>
        ))}
      </div>

      {/* Where requests go, beside what answers them. Two cards, and the
          second is the proof the first is right: an address that resolves
          reports a cluster id back. */}
      <div
        id="st-connection"
        role="tabpanel"
        aria-labelledby="st-tab-connection"
        hidden={sub !== 'connection'}
      >
        <div className="settingsgrid">
          <CoordinatorCard />
          <ApiTokenCard />
          <TailscaleCard />
          <ClusterCard />
        </div>
      </div>

      <div id="st-nodes" role="tabpanel" aria-labelledby="st-tab-nodes" hidden={sub !== 'nodes'}>
        <AddNodeCard />
        <NodesCard />
      </div>

      <div
        id="st-instance"
        role="tabpanel"
        aria-labelledby="st-tab-instance"
        hidden={sub !== 'instance'}
      >
        <InstanceCard />
      </div>

      <div id="st-storage" role="tabpanel" aria-labelledby="st-tab-storage" hidden={sub !== 'storage'}>
        <FilesystemsCard />
        <ModelCacheCard />
        <EstateCard />
        <CollectionCard />
      </div>

      <div
        id="st-providers"
        role="tabpanel"
        aria-labelledby="st-tab-providers"
        hidden={sub !== 'providers'}
      >
        <ProvidersCard />
      </div>

      <div id="st-policy" role="tabpanel" aria-labelledby="st-tab-policy" hidden={sub !== 'policy'}>
        <ContainmentCard />
        <ReliabilityCard />
        <MemorySafeguardsCard />
        {/* What a local model's tokens cost, for the dollar limits on keys.
            Policy, because it decides what a request is charged. */}
        <PricingCard />
      </div>

      <div id="st-admins" role="tabpanel" aria-labelledby="st-tab-admins" hidden={sub !== 'admins'}>
        <AdminsCard />
        {/* Containment: every live session, and sign any admin out everywhere. */}
        <SessionsCard />
      </div>

      <div id="st-audit" role="tabpanel" aria-labelledby="st-tab-audit" hidden={sub !== 'audit'}>
        <AuditTab />
      </div>

      <div id="st-update" role="tabpanel" aria-labelledby="st-tab-update" hidden={sub !== 'update'}>
        {/* Mounted only while open: every poll asks the registry. */}
        {sub === 'update' ? <UpdateCard /> : null}
      </div>

      <div id="st-engines" role="tabpanel" aria-labelledby="st-tab-engines" hidden={sub !== 'engines'}>
        {/* Mounted only while open: each poll fans out to the node agents. */}
        {sub === 'engines' ? <EnginesSection /> : null}
      </div>

      <div
        id="st-appearance"
        role="tabpanel"
        aria-labelledby="st-tab-appearance"
        hidden={sub !== 'appearance'}
      >
        <AppearanceCard />
      </div>

      {/* Not settings. Nothing here writes anything; they are the project's
          own record of what it has and has not built, which is why they sit
          behind their own tab instead of below the controls. */}
      <div
        id="st-about"
        role="tabpanel"
        aria-labelledby="st-tab-about"
        // Nothing in About is focusable, so the panel itself has to be, or a
        // keyboard lands on the tab with nowhere to go. Every other panel
        // holds a control and must not add a redundant stop.
        tabIndex={0}
        hidden={sub !== 'about'}
      >
        <ScopeCards />
      </div>
    </div>
  )
}
