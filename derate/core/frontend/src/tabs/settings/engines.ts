import type { EngineNode, EngineRow, EngineVersion, PinJob, ReleasePlatform } from '../../api/enginesTypes'

/** The Engines pane's decisions, React-free so `engines.check.mjs` can bundle
 *  them: which of the four states an engine is in, what its headline says,
 *  and how each catalog row is described. */

export type EngineStatus = 'unpinned' | 'pinned' | 'pinning' | 'failed'

export interface EngineRowView {
  id: string
  image: string
  platform: string
  presentOn: number
  /** Node ids that hold the image. */
  presentOnIds: string[]
  /** False for an operator's own row, which can be removed. */
  shipped: boolean
  isCurrent: boolean
  isPrevious: boolean
  note: string
}

export interface EngineState {
  status: EngineStatus
  canRollback: boolean
  rows: EngineRowView[]
  headline: string
  /** The job's error when `failed`, else null. */
  detail: string | null
}

/** `arm64/cuda sm12.1`, `amd64/cuda sm7–12`, `any/cpu`. */
export function platformText(p: ReleasePlatform): string {
  const base = `${p.arch ?? 'any'}/${p.accel}`
  if (p.cc_min == null && p.cc_max == null) return base
  if (p.cc_min != null && p.cc_max != null && p.cc_min === p.cc_max) return `${base} sm${p.cc_min}`
  return `${base} sm${p.cc_min ?? '?'}–${p.cc_max ?? '?'}`
}

/** `4 Dec 2026 11:56` (UTC) from an ISO timestamp; the raw string when it does
 *  not parse. The one format for a pin's verified_at, headline and row alike. */
export function shortDate(iso: string): string {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return iso
  // en-GB puts a comma between date and time; one format, no punctuation.
  const text = new Date(t).toLocaleString('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    timeZone: 'UTC',
  })
  return text.replace(',', '')
}

function pullingCount(job: PinJob): { done: number; total: number } {
  const nodes = Object.values(job.per_node)
  const done = nodes.filter((n) => n.state !== 'running' && n.state !== 'pulling').length
  return { done, total: nodes.length }
}

export function engineState(engine: EngineRow): EngineState {
  const job = engine.job
  const status: EngineStatus =
    job?.state === 'running' ? 'pinning' : job?.state === 'failed' ? 'failed' : engine.pinned ? 'pinned' : 'unpinned'
  const rows = engine.rows.map((r) => ({
    id: r.id,
    image: r.image,
    platform: platformText(r.platform),
    presentOn: r.present_on.length,
    presentOnIds: r.present_on,
    shipped: r.shipped ?? true,
    isCurrent: engine.pinned?.id === r.id,
    isPrevious: engine.previous?.id === r.id,
    note: r.note,
  }))
  let headline: string
  let detail: string | null = null
  if (status === 'pinning' && job) {
    const { done, total } = pullingCount(job)
    headline =
      job.step === 'pulling' || job.step === ''
        ? `Pinning ${job.row_id}: pulling on ${done} of ${total} nodes…`
        : `Pinning ${job.row_id}: ${job.step}…`
  } else if (status === 'failed' && job) {
    headline = 'Pin failed'
    detail = job.error
  } else if (status === 'pinned' && engine.pinned) {
    const p = engine.pinned
    headline = `Pinned to ${p.id} (${p.engine_version}) since ${shortDate(p.verified_at)}`
  } else {
    headline = 'Not pinned: launches use the first catalog row for each machine'
  }
  return { status, canRollback: engine.previous != null && status !== 'pinning', rows, headline, detail }
}

/** `node: pulling 3/12 layers`, `node: verified`, `node: skipped: <error>`. */
export function nodeProgress(nodeId: string, n: { state: string; layers_done: number | null; layers_total: number | null; error: string | null }): string {
  if (n.error) return `${nodeId}: skipped: ${n.error}`
  if (n.layers_total != null && (n.state === 'running' || n.state === 'pulling')) {
    return `${nodeId}: pulling ${n.layers_done ?? 0}/${n.layers_total} layers`
  }
  return `${nodeId}: ${n.state}`
}

/** Deployments whose `engine_version` is not the pin's; a null version (a
 *  launch from before any pin) counts as different once a pin exists. */
export function driftedDeployments(engine: EngineRow): Array<{ deployment_id: string; engine_version: string | null }> {
  const current = engine.pinned?.engine_version
  return engine.deployments.filter((d) => current != null && d.engine_version !== current)
}

/** What a handle records for a launch made while nothing was pinned
 *  (`Drate_infrince/pins.py::UNPINNED`); a record from before the field
 *  existed answers null. Both are "before any pin" on screen. */
const UNPINNED = 'unpinned'

/** `0.28.1rc1`, or `no pin` for a launch that recorded no pin. */
export function versionText(v: string | null): string {
  return v == null || v === UNPINNED ? 'no pin' : v
}

/** `d-615d0e05: launched before any pin; now pinned 0.27.1`, or
 *  `d-615d0e05: launched on 0.26.0; now pinned 0.27.1`. */
export function driftLine(id: string, launched: string | null, pinned: string): string {
  const was = launched == null || launched === UNPINNED ? 'launched before any pin' : `launched on ${launched}`
  return `${id}: ${was}; now pinned ${pinned}`
}

/** The engines Find versions can search: each has one published upstream
 *  (`Drate_infrince/upstream.py::UPSTREAM`). TTS is built on each node. */
export const SEARCHABLE = ['vllm', 'sglang', 'llamacpp'] as const

/** The machines a found image could run on: its CPU architecture matches
 *  (an unstated one matches none -- nothing is assumed), and a CUDA image
 *  needs a CUDA machine. Registries state no compute capability, so this is
 *  "could", and the pin job is what proves it. */
export function machinesFor(v: Pick<EngineVersion, 'arches' | 'accel'>, nodes: EngineNode[]): string[] {
  if (!v.arches) return []
  return nodes
    .filter((n) => {
      if (!n.platform) return false
      const [, arch, accel] = n.platform.split('/')
      return v.arches!.includes(arch as 'amd64' | 'arm64') && (v.accel === 'cpu' || accel === v.accel)
    })
    .map((n) => n.node_id)
}

/** `11.5 GB` (decimal, as the registry counts the compressed download), or null. */
export function downloadText(bytes: number | null): string | null {
  return bytes == null ? null : `${(bytes / 1e9).toFixed(1)} GB`
}
