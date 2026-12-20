// The app sheet's decisions (`?open=app:<id>`), pure and React-free so
// appSheet.check.mjs can bundle them with `platform: 'neutral'`: which entry
// the sheet shows, what stands in for usage when there is none to show,
// whether the logs open on their own, and which sections go in which column.

import type { AppEntry, AppsReport, TopologyApp } from '../../api/appsTypes'

/** The entry the sheet is about, or null when that id is in no catalog. */
export function pickEntry(report: Pick<AppsReport, 'apps'> | null | undefined, id: string): AppEntry | null {
  return report?.apps.find((a) => a.id === id) ?? null
}

/** What the sheet says when the id is gone: by title if the topology still
 *  names it, else by id. */
export function goneText(id: string, title?: string | null): string {
  return `${title || id} is no longer installed.`
}

/** The topology's entry for this app on any node: where `usage` lives. */
export function topologyApp(nodes: readonly { apps?: TopologyApp[] }[] | null | undefined, id: string): TopologyApp | null {
  for (const n of nodes ?? []) {
    const hit = n.apps?.find((a) => a.id === id)
    if (hit) return hit
  }
  return null
}

export type UsageView =
  | { kind: 'stats'; keyId: string }
  | { kind: 'no-key'; text: string }
  | { kind: 'not-recorded'; text: string }

/** What the usage column holds.
 *  - No key yet (not installed, or installing): KeyStats has nothing to ask
 *    about, so the column says when it will.
 *  - The topology says usage is not recorded here (`usage: null`, telemetry
 *    off): say that, rather than draw charts that read as "nothing sent".
 *  - Otherwise the key's own stats. A never-called app shows KeyStats' zeros,
 *    which is the true answer. */
export function usageView(e: Pick<AppEntry, 'title' | 'installed' | 'foreign'>, topo: Pick<TopologyApp, 'usage'> | null): UsageView {
  if (e.foreign) return { kind: 'not-recorded', text: 'Its usage is counted by the derate that installed it.' }
  if (!e.installed?.key_id) return { kind: 'no-key', text: `Usage appears once ${e.title} has its key.` }
  if (topo && topo.usage === null) return { kind: 'not-recorded', text: 'usage not recorded (telemetry off)' }
  return { kind: 'stats', keyId: e.installed.key_id }
}

/** The logs open on their own when something is wrong: a failed install or
 *  job, or an installed app whose container is dead or gone. */
export function logsOpen(e: Pick<AppEntry, 'installed' | 'state' | 'job' | 'orphan'>): boolean {
  if (e.job?.error) return true
  if (e.orphan) return true
  return !!e.installed && (e.state === 'dead' || e.state === 'absent' || e.state === 'unknown')
}

/** The left column's sections; the right is always the key's usage. */
export type Section = 'controls' | 'logs' | 'about'

/** What you act on, then what it printed, then what it is. A section with
 *  nothing to show is left out. */
export function sections(e: Pick<AppEntry, 'installed' | 'state' | 'foreign' | 'has_readme' | 'has_changelog'>): Section[] {
  const left: Section[] = ['controls']
  if (!e.foreign && (e.installed || e.state !== 'absent')) left.push('logs')
  if (e.has_readme || e.has_changelog) left.push('about')
  return left
}
