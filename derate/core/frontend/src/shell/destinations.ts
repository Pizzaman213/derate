import type { IconName } from '../components/Icon'
import type { Dest } from '../state/router'

/** The destinations, for the header's bar and the phone's. `about` is said on a
 *  phone, under the ones behind its More button. */
export const DESTS: { id: Dest; label: string; icon: IconName; about: string }[] = [
  { id: 'dash', label: 'Dashboard', icon: 'dashboard', about: 'Use, headroom and telemetry' },
  { id: 'models', label: 'Models', icon: 'models', about: 'What fits, and what is running' },
  { id: 'cluster', label: 'Cluster', icon: 'cluster', about: 'Machines, routes and providers' },
  { id: 'chat', label: 'Chat', icon: 'chat', about: 'Try a served model' },
  { id: 'apps', label: 'Apps', icon: 'grid', about: 'Apps that use this endpoint' },
  { id: 'usage', label: 'Usage', icon: 'spend', about: 'Requests, cost, rate limits, keys' },
  { id: 'settings', label: 'Settings', icon: 'settings', about: 'Nodes, providers, admins, updates' },
]

/** The phone's bottom bar, in its own order: talking to a model is a more
 *  common reason to pick up a phone than the wiring is. */
export const BAR: readonly Dest[] = ['dash', 'models', 'chat', 'cluster']
