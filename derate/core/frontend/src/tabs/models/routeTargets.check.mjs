import { load, report } from '../../check/harness.mjs'

const { routeTargetsFor } = await load(import.meta.url, './routeTargets.ts')
const { check, done } = report()
const modelId = 'publisher/model'
const served = {
  provider_id: 'serving',
  display_name: 'Serving provider',
  served_name: 'served-alias',
  context_length: 8192,
  input_cost_per_mtok: 0,
  output_cost_per_mtok: null,
  supports_tools: true,
  supports_streaming: false,
  healthy: false,
  admission_block: 'cooldown',
}
const offered = {
  upstream_id: modelId,
  served_name: 'offered-alias',
  enabled: false,
  context_length: null,
  input_cost_per_mtok: null,
  output_cost_per_mtok: 2,
  supports_tools: false,
  supports_streaming: true,
}
const providers = [
  { provider_id: 'serving', models_chosen: false },
  { provider_id: 'offering', display_name: 'Offering provider', models_chosen: true },
]
const catalogues = {
  serving: [offered],
  offering: [offered],
  unknown: [{ ...offered, context_length: undefined }],
  enabled: [{ ...offered, enabled: true }],
  unrelated: [{ ...offered, upstream_id: 'another/model' }],
  empty: [],
}
const targets = routeTargetsFor(modelId, [served], providers, catalogues)
check(targets.map((t) => t.provider_id).join(',') === 'serving,offering,unknown',
  'served targets come first; only disabled catalogue rows for this exact model follow')
const current = targets[0]
check(current.served && current.served_name === served.served_name && current.upstream_id === modelId,
  'the served row wins over the same provider catalogue, preserving its alias and allowlist id')
check(current.healthy === false && current.admission_block === 'cooldown' && current.models_chosen === false,
  'served health, admission refusal and an explicitly unchosen allowlist survive')
check(current.context_length === 8192 && current.input_cost_per_mtok === 0 && current.output_cost_per_mtok === null,
  'served context and prices preserve both free and unpriced values')
check(current.supports_tools && !current.supports_streaming,
  'served capabilities are not replaced by conflicting catalogue capabilities')
const published = targets[1]
check(!published.served && published.healthy === null && published.admission_block === null,
  'an offered model has unknown health and no inferred admission refusal')
check(published.display_name === 'Offering provider' && published.models_chosen === true,
  'offered targets use the configured provider name and allowlist status')
check(published.context_length === null && published.input_cost_per_mtok === null && published.output_cost_per_mtok === 2,
  'catalogue context and pricing preserve unknown values')
check(!published.supports_tools && published.supports_streaming && published.served_name === 'offered-alias',
  'offered aliases and capabilities come from the catalogue')
check(targets[2].display_name === 'unknown' && targets[2].models_chosen === null && targets[2].context_length === null,
  'a not-yet-loaded provider falls back to its id, never invented status or context')
check(routeTargetsFor(modelId, [], null, null).length === 0,
  'a cold pane without either provider surface has no route targets')
check(routeTargetsFor(modelId, [served], undefined, undefined)[0].models_chosen === null,
  'a served row without the provider list keeps its target but not an invented allowlist choice')
check(routeTargetsFor(modelId, [], [{ provider_id: 'blank', display_name: '' }], { blank: [offered] })[0].display_name === 'blank',
  'an empty display name uses the same provider-id fallback')
check(catalogues.serving[0] === offered && served.healthy === false && offered.enabled === false,
  'deriving route targets leaves provider payloads unchanged')
done()
