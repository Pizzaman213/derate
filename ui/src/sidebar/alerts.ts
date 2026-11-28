import type { Alert, AlertsReport, DeploymentState, LinkTuning, RoutingConfig } from '../api/types'
import { tuningState } from '../tabs/cluster/tuning'

/** The rail's "what is wrong" rows, as data.
 *
 *  Split from `AlertsSection.tsx` exactly as `activity.ts` is split from
 *  `ActivitySection.tsx`, and for the same reason: the rules below are the
 *  part that can be wrong in a way types cannot catch, and `alerts.check.mjs`
 *  pins every one of them. React-free so the verifier can bundle it with
 *  esbuild's `platform: 'neutral'` -- a hook in here would break a check
 *  rather than a screen.
 */

export interface AlertRow {
  key: string
  kind: Alert['kind'] | DerivedKind
  severity: Alert['severity']
  /** What the operator calls it: a node's label where there is one. */
  title: string
  detail: string
  evidence: string | null
  /** Rendered beneath the sentence. Never a date when the start is unknown. */
  sinceLabel: string
  count: number
}

/** The heading each kind gets. Short, because the sentence says the rest. */
const KIND_TITLE: Record<Alert['kind'], string> = {
  node_down: 'node down',
  cap_reached: 'cap reached',
  oom: 'out of memory',
  key_warning: 'provider key',
}

export function kindTitle(kind: Alert['kind']): string {
  return KIND_TITLE[kind] ?? kind
}

export type DerivedKind = 'memory' | 'tuning' | 'crash_loop' | 'cooldown'

/** How long a condition has stood, or an honest statement that we do not know.
 *
 *  `since === null` is a real answer, not a missing one: a budget that was
 *  already over when the coordinator started has a day but no minute, because
 *  spend is persisted and the moment of the crossing is not. Rendering "just
 *  now" there, or the process start time, would be inventing a fact -- the
 *  same rule the fit gate follows when it declines to state a number it does
 *  not have.
 */
export function sinceLabel(alert: Alert, now: number): string {
  if (alert.since == null) {
    return alert.day ? `today (${alert.day}); the minute is not recorded` : 'start not recorded'
  }
  const s = Math.max(0, now - alert.since)
  if (s < 90) return `for ${Math.round(s)}s`
  if (s < 5400) return `for ${Math.round(s / 60)}m`
  if (s < 172800) return `for ${Math.round(s / 3600)}h`
  return `for ${Math.round(s / 86400)}d`
}

/** The rows to draw. Empty when nothing is wrong, which is the common case and
 *  is why the section renders nothing at all rather than a reassuring line. */
export function alertRows(report: AlertsReport | null, now: number): AlertRow[] {
  if (!report || !report.alerts) return []
  return report.alerts.map((a) => ({
    key: a.key,
    kind: a.kind,
    severity: a.severity,
    title: `${a.subject_label || a.subject} · ${kindTitle(a.kind)}`,
    detail: a.detail,
    // `''` would render an empty Verbatim block; null renders nothing.
    evidence: a.evidence ? a.evidence : null,
    sinceLabel: sinceLabel(a, now),
    count: a.count,
  }))
}

/** "seen 120 times" is worth saying; "seen once" is noise. */
export function countLabel(row: AlertRow): string | null {
  return row.count > 1 ? `seen ${row.count} times` : null
}

// ── Derived rows ────────────────────────────────────────────────────────────
//
// The server's `/api/alerts` knows nodes going down, caps and OOMs. It does not
// say "this node is at 93% and about to", "the fabric refused calibration",
// "this deployment keeps dying" or "a target is benched", all of which are
// already on the wire the sidebar reads for other reasons. These are folded
// from that wire, never invented: each row names the field it came from.

/** Memory above this share of the addressable pool is worth a row. Not a fit
 *  verdict -- the gate decides what may launch -- only "you are close". */
export const MEMORY_ALERT_PCT = 90

export interface DerivedInput {
  nodes: { id: string; label: string; memoryUsedPct: number | null }[]
  links: { a: string; b: string; tuning: LinkTuning | null | undefined }[]
  deployments: { served_name: string; state: DeploymentState; last_error: string | null }[]
  routing: RoutingConfig[]
}

export function derivedAlertRows(input: DerivedInput): AlertRow[] {
  const rows: AlertRow[] = []
  const row = (r: Omit<AlertRow, 'evidence' | 'sinceLabel' | 'count'> & Partial<AlertRow>) =>
    rows.push({ evidence: null, sinceLabel: 'currently true', count: 1, ...r })

  for (const n of input.nodes) {
    if (n.memoryUsedPct != null && n.memoryUsedPct > MEMORY_ALERT_PCT) {
      row({
        key: `memory:${n.id}`,
        kind: 'memory',
        severity: 'warn',
        title: `${n.label} · memory`,
        detail: `${Math.round(n.memoryUsedPct)}% of addressable memory is in use. The next launch here will be refused or will crowd what is running.`,
      })
    }
  }
  for (const l of input.links) {
    if (tuningState(l.tuning) === 'failed') {
      row({
        key: `tuning:${[l.a, l.b].sort().join('~')}`,
        kind: 'tuning',
        severity: 'warn',
        title: `${l.a} ↔ ${l.b} · calibration`,
        detail: 'Calibration did not complete on this link: every candidate setting errored.',
      })
    }
  }
  for (const d of input.deployments) {
    if (d.state === 'failed') {
      row({
        key: `crash:${d.served_name}`,
        kind: 'crash_loop',
        severity: 'fault',
        title: `${d.served_name} · failed`,
        detail: d.last_error ?? 'The deployment failed and recorded no reason.',
      })
    }
  }
  for (const cfg of input.routing) {
    for (const t of cfg.targets) {
      if (t.circuit === 'open') {
        row({
          key: `cooldown:${cfg.served_name}:${t.target_id}`,
          kind: 'cooldown',
          severity: 'warn',
          title: `${cfg.served_name} · target benched`,
          detail: `${t.target_id} is benched after repeated failures; traffic is routed around it until the circuit closes.`,
        })
      }
    }
  }
  return rows
}
