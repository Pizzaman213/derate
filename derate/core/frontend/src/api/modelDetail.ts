import type { Capabilities, HubStats, Launchable, LaunchRequest, Modality, PlanShape, RuntimeSupport } from './types'

/** `GET /api/models/detail`. */
export interface ModelDetail {
  model_id: string
  revision: string | null
  model_type: string
  architectures: string[]
  /** Which endpoint family this model answers on, read off its architecture.
   *  Absent from a gateway that predates the field, and absent is `text` --
   *  what every model was before audio existed. It decides which runtime the
   *  Serve panel offers first and which route it says the model will answer
   *  on, because a speech model on `vllm` is refused, not merely slow. */
  modality?: Modality
  /** The repo ships Python `--trust-remote-code` would run. Absent on an
   *  older gateway. */
  remote_code?: boolean
  /** Explicit, opt-in baseline from the resolver; never rewrites saved setups. */
  supported_launch?: { label: string; image_id: string; request: LaunchRequest } | null
  max_position_embeddings: number | null
  shape: PlanShape
  is_moe: boolean
  active_params_effective: number
  gqa_ratio: number | null
  bytes_per_param: number
  weight_bytes: number | null
  weight_bytes_effective: number | null
  param_breakdown: Record<string, number>
  /** Where each number came from, best first. Shown, not hidden: it is the
   *  difference between a measured figure and an analytic guess. */
  param_source: string | null
  quant_source: string | null
  capabilities: Capabilities
  launchable: Launchable
  support: {
    architectures: string[]
    runtimes: RuntimeSupport[]
    quant: {
      dtype: string
      native_compute_capability: number | null
      emulated_below_native: boolean
      note: string
    }
  } | null
  /** Can the nodes we actually have run this scheme?
   *
   *  `checked` counts only placement candidates. `skipped` names the machines
   *  that were not asked and why -- a node with no GPU answers every
   *  quantization question with a compute-capability complaint, which says
   *  nothing about the model. Not blockers: never render them as problems. */
  nodes: {
    ok: boolean
    problems: string[]
    checked: number
    skipped?: { node_id: string; reason: string }[]
  }
  warnings: string[]
  from_cache: boolean
  resolved_at: number
  elapsed_ms: number
  /** Hub statistics, or null when the hub could not be asked. Absent on an
   *  older gateway. */
  hub?: HubStats | null
}
