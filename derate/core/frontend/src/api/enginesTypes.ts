/** `GET /api/engines` and the pin routes under it: the per-engine release
 *  catalog, the verified pin (current and previous), and the pin job that
 *  pulls, probes and flag-checks an image on every node before writing it. */

export interface EnginePin {
  id: string
  image: string
  digest: string | null
  engine_version: string
  /** Platform keys the image was pulled for, e.g. `linux/arm64/cuda/12.1`. */
  platforms: string[]
  /** ISO 8601, UTC. */
  verified_at: string
}

export interface ReleasePlatform {
  os: 'linux'
  /** null: a multi-arch manifest. */
  arch: 'arm64' | 'amd64' | null
  accel: 'cuda' | 'cpu'
  cc_min: number | null
  cc_max: number | null
}

export interface ReleaseRow {
  id: string
  image: string
  platform: ReleasePlatform
  note: string
  /** Node ids whose docker already has the image (a 60 s-cached fan-out). */
  present_on: string[]
  /** Used only once pinned, never picked by a launch on its own: rows that
   *  Find versions adds are written this way. */
  pin_only: boolean
  /** False for a row in the operator's own releases.json (removable). */
  shipped: boolean
}

/** One published tag, as `GET /api/engines/{engine}/versions` read it from
 *  the engine's registry. A registry that does not state a field leaves it
 *  null (GHCR states neither push time nor size). No compute capability:
 *  no registry states one, and the pin job is what proves a machine runs it. */
export interface EngineVersion {
  tag: string
  image: string
  kind: 'release' | 'nightly'
  accel: 'cuda' | 'cpu'
  pushed_at: string | null
  size_bytes: number | null
  arches: Array<'amd64' | 'arm64'> | null
  /** The engine already has a release row with this image. */
  in_catalog: boolean
}

export interface EngineVersions {
  engine: string
  /** `Docker Hub vllm/vllm-openai`, `GHCR ggml-org/llama.cpp`. */
  source: string
  results: EngineVersion[]
  /** The registry could not be read: the sentence, and results are empty. */
  error: string | null
}

export interface PinJobNode {
  state: string
  layers_done: number | null
  layers_total: number | null
  error: string | null
}

export interface PinJob {
  state: 'running' | 'done' | 'failed'
  step: string
  row_id: string
  per_node: Record<string, PinJobNode>
  error: string | null
  started_at: string
  finished_at: string | null
}

export interface EngineRow {
  name: string
  pinned: EnginePin | null
  previous: EnginePin | null
  rows: ReleaseRow[]
  job: PinJob | null
  /** A malformed operator releases.json, a node no row covers: one line each. */
  problems: string[]
  /** null: launched before any pin existed (the record carries none). */
  deployments: Array<{ deployment_id: string; engine_version: string | null }>
}

export interface EngineNode {
  node_id: string
  /** `linux/arm64/cuda/12.1`, or null with `refusal` saying why. */
  platform: string | null
  refusal: string | null
}

export interface EnginesReport {
  engines: EngineRow[]
  nodes: EngineNode[]
}

/** A `GET /api/deployments` row plus `engine_version`, the pin the launch ran
 *  on (`handles()`). Typed here rather than in the over-budget `types.ts`;
 *  null or absent means the launch predates any pin. */
export type DeploymentWithEngine<D> = D & { engine_version?: string | null }
