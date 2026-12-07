import type { Provider, ProviderCatalogueModel } from '../../api/types'
import type { RowProvider } from './rows'

/** One provider's terms for one model, whether or not it is switched on.
 *
 *  Assembled from the two provider surfaces -- the filtered listing for what
 *  is served, the catalogue for what is merely offered -- so RouteCard never
 *  has to know which endpoint a fact came from. */
export interface RouteTargetFacts {
  provider_id: string
  display_name: string
  /** The name this cluster's /v1 would answer to. */
  served_name: string
  /** The id the allowlist is written in terms of. Not always the served name:
   *  a provider's aliases can differ, and the allowlist is upstream ids. */
  upstream_id: string
  context_length: number | null
  input_cost_per_mtok: number | null
  output_cost_per_mtok: number | null
  supports_tools: boolean
  supports_streaming: boolean
  /** Whether this cluster is routing to it right now. */
  served: boolean
  /** The provider's own health. Only the served side carries one; `null` on a
   *  model that is merely offered, and null must not render as unhealthy. */
  healthy: boolean | null
  admission_block: string | null
  /** Whether anybody ever chose this provider's allowlist. `false` is the
   *  grandfathered record that serves everything it publishes; `null` is a
   *  port that cannot say, which is not the same as "no". */
  models_chosen: boolean | null
}

/** Every provider that could carry this model at `/v1`, served or not.
 *
 *  Neither provider surface has all of it. A provider in both is counted
 *  once, on the served side, which is the stronger fact. */
export function routeTargetsFor(
  modelId: string,
  servedBy: RowProvider[],
  providers: Provider[] | null | undefined,
  catalogues: Record<string, ProviderCatalogueModel[]> | null | undefined,
): RouteTargetFacts[] {
  const chosen = new Map((providers ?? []).map((pr) => [pr.provider_id, pr.models_chosen ?? null]))
  const out: RouteTargetFacts[] = servedBy.map((pr) => ({
    provider_id: pr.provider_id,
    display_name: pr.display_name,
    served_name: pr.served_name,
    // `providerRows` keys its rows on the upstream id, so for a served
    // model that is this pane's own id.
    upstream_id: modelId,
    context_length: pr.context_length,
    input_cost_per_mtok: pr.input_cost_per_mtok,
    output_cost_per_mtok: pr.output_cost_per_mtok,
    supports_tools: pr.supports_tools,
    supports_streaming: pr.supports_streaming,
    served: true,
    healthy: pr.healthy,
    admission_block: pr.admission_block,
    models_chosen: chosen.get(pr.provider_id) ?? null,
  }))
  const seen = new Set(out.map((t) => t.provider_id))
  for (const [pid, rows] of Object.entries(catalogues ?? {})) {
    if (seen.has(pid)) continue
    const m = (rows ?? []).find((r) => r.upstream_id === modelId && !r.enabled)
    if (!m) continue
    out.push({
      provider_id: pid,
      display_name: (providers ?? []).find((pr) => pr.provider_id === pid)?.display_name || pid,
      served_name: m.served_name,
      upstream_id: m.upstream_id,
      context_length: m.context_length ?? null,
      input_cost_per_mtok: m.input_cost_per_mtok,
      output_cost_per_mtok: m.output_cost_per_mtok,
      supports_tools: m.supports_tools,
      supports_streaming: m.supports_streaming,
      served: false,
      // Nothing on this endpoint says whether the provider is up, and a
      // guess would draw a red lamp beside a healthy provider.
      healthy: null,
      admission_block: null,
      models_chosen: chosen.get(pid) ?? null,
    })
  }
  return out
}
