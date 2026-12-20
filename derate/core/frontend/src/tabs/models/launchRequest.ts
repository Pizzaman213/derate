/** The launch body, built in one place and read back in one place.
 *
 *  `buildLaunchRequest` is what `useModelSession` sends to
 *  `POST /api/deployments`; `knobsFromRequest` is its inverse, for a saved
 *  profile or a deployment's `relaunch_request`. They live together, and out
 *  of React, so `launchRequest.check.mjs` can prove one undoes the other:
 *  a knob one of them forgets is a setting a profile silently drops.
 *
 *  The two rules the builder keeps, unchanged from when it was inline:
 *  - spread, never null: an absent key is the request ("the planner picks",
 *    "the coordinator's default"), and an explicit null is a different one;
 *  - a custom command replaces every plan-derived flag, so nothing it would
 *    replace is sent beside it -- the coordinator refuses the pair.
 */

import type {
  EngineOptions,
  LaunchRequest,
  Lifecycle,
  ParallelismRequest,
  QuantVariant,
  SpeculativeRequest,
} from '../../api/types'
import type { Route } from '../../state/routes'
import { degreesFromRoute } from '../../state/routes'
import { launchId } from './ollamaTarget'
import { profileFor, toolParserFor } from '../chat/reasoning'

/** One flag row in the Advanced tab: a key and an optional value. */
export interface FlagRow {
  k: string
  v: string
}

/** A speculative-decoding selection: which method, and how many tokens to
 *  draft per step. The method is not narrowed to the union the API declares:
 *  a saved profile is older than this build, and a method it does not know
 *  must reach the server and come back as its refusal, not be silently
 *  dropped into a launch that speculates differently than the profile said. */
export interface SpecRef {
  method: string
  tokens: number
  /** A separately-published draft head's repository, for a method whose draft
   *  is not in the target's own checkpoint. `''` is "external picked, nothing
   *  typed yet", which is not a request. */
  model?: string
}

/** A selection as the wire wants it, or null for one token per step. A head
 *  picked but not yet named is null: the coordinator would resolve `""` and
 *  refuse it. */
export function specRequest(spec: SpecRef | null): SpeculativeRequest | null {
  if (!spec || !spec.tokens || spec.model === '') return null
  return {
    method: spec.method,
    num_speculative_tokens: spec.tokens,
    ...(spec.model ? { model: spec.model } : {}),
  }
}

/** The inverse of `specRequest`: a saved or planned request as a selection. */
export function specFromRequest(
  req: { method: string; num_speculative_tokens: number; model?: string | null } | null | undefined,
): SpecRef | null {
  // A hand-edited profile's 0 or missing count is no request; shown as
  // chosen, it would claim speculation the launch never sends.
  if (!req || !Number.isInteger(req.num_speculative_tokens) || req.num_speculative_tokens < 1) return null
  return {
    method: req.method,
    tokens: req.num_speculative_tokens,
    ...(req.model ? { model: req.model } : {}),
  }
}

/** Every setting that is NOT in the URL. The URL owns context, concurrency,
 *  machines and degrees; these are the rest. */
export interface SessionKnobs {
  /** What is launched: the base id or a variant's `launchId`. */
  modelId: string
  runtime: string
  customCommand: boolean
  customCommandText: string
  flags: FlagRow[]
  servedName: string
  enforceEager: boolean
  /** Already parsed; null is the runtime's own sizing. */
  cudagraphCaptureSizes: number[] | null
  /** '' is the coordinator's configured default. */
  kvDtype: string
  /** '' is the checkpoint's own packing. */
  forcedQuant: string
  /** Speculative decoding: the control. Not a URL field -- see
   *  tabs/models/README.md, "The speculative choice is the model session's". */
  spec: SpecRef | null
  /** The legacy `speculative_tokens` wire field (MTP draft count, 0 when
   *  off), read back from old profiles and relaunches; `spec` is the control
   *  and the session always sends 0 here. */
  speculativeTokens: number
  /** Whether the launch opts in to remote code. The caller has already
   *  ANDed this with the resolver's `remote_code`. */
  trustRemoteCode: boolean
  /** Typed engine knobs WITHOUT `env`, which `envRows` holds. */
  engineOptions: EngineOptions
  lifecycle: Partial<Lifecycle> | null
  envRows: FlagRow[]
}

/** The URL-owned half, as the request wants it. */
export interface RouteFields {
  context: number
  concurrency: number
  nodeIds: string[] | null
  /** The GPUs chosen per machine, already narrowed to `nodeIds`; absent or
   *  null is every GPU. Optional so a caller from before cards could be
   *  chosen keeps meaning what it meant. */
  gpuIds?: Record<string, number[]> | null
  degrees: ParallelismRequest | null
}

/** The whole launch: knobs, URL fields, and the overrides somebody ticked. */
export interface LaunchInputs extends SessionKnobs, RouteFields {
  /** Gate params granted against the current plan, each sent as `true`. */
  grants?: string[]
}

/** True when the custom command is on AND has text -- the condition every
 *  plan-derived key is suppressed under. */
export function usingCustomCommand(k: Pick<SessionKnobs, 'customCommand' | 'customCommandText'>): boolean {
  return k.customCommand && k.customCommandText.trim().length > 0
}

/** One flag per row, value after its key; blank keys dropped. */
export function flagsToArgs(rows: FlagRow[]): string {
  return rows
    .filter((f) => f.k.trim())
    .map((f) => (f.v.trim() ? `${f.k.trim()} ${f.v.trim()}` : f.k.trim()))
    .join(' ')
}

/** The inverse: a token starting with `-` opens a row, the next non-flag
 *  token is its value. */
export function argsToFlags(text: string): FlagRow[] {
  const rows: FlagRow[] = []
  for (const tok of text.trim().split(/\s+/).filter(Boolean)) {
    const last = rows[rows.length - 1]
    if (tok.startsWith('-') || !last || last.v) rows.push({ k: tok, v: '' })
    else last.v = tok
  }
  return rows
}

/** `engine_options` as sent: the typed knobs plus `env` from the rows with a
 *  name, or null when nothing is set. */
export function engineOptionsOf(k: Pick<SessionKnobs, 'engineOptions' | 'envRows'>): EngineOptions | null {
  const env = Object.fromEntries(
    k.envRows.filter((r) => r.k.trim()).map((r) => [r.k.trim(), r.v.trim()]),
  )
  const out: EngineOptions = { ...k.engineOptions }
  delete out.env
  // Kept in the session while the amount is retyped; means nothing without one.
  if (!out.cpu_offload_gb) delete out.cpu_offload_experts
  if (Object.keys(env).length) out.env = env
  return Object.keys(out).length ? out : null
}

/** The Memory section's heading: every choice in it that is not the default. */
export function memorySummary(k: Pick<SessionKnobs, 'kvDtype' | 'forcedQuant' | 'engineOptions'>): string {
  const { cpu_offload_gb: weights, cpu_offload_experts: experts, kv_offload_gb: kv } = k.engineOptions
  return [
    `Memory — kv ${k.kvDtype || 'default'}`,
    k.forcedQuant ? `weights ${k.forcedQuant}` : '',
    weights ? `${weights} GiB of ${experts ? 'experts' : 'weights'} off each GPU` : '',
    kv ? `${kv} GiB extra KV cache` : '',
  ].filter(Boolean).join(', ')
}

/** Drop default-valued knobs, except a parser's explicit None. */
export function withOption(opts: EngineOptions, patch: EngineOptions): EngineOptions {
  const out: Record<string, unknown> = { ...opts, ...patch }
  for (const [k, v] of Object.entries(out)) {
    if ((k === 'reasoning_parser' || k === 'tool_call_parser') && v === null) continue
    if (v == null || v === false || v === '' || (typeof v === 'object' && !Object.keys(v).length)) delete out[k]
  }
  return out as EngineOptions
}

/** Which parsers are still the family's to pick. A loaded request opts out,
 *  including an old profile whose absent parser meant None. */
export interface AutoParsers {
  reasoning: boolean
  tools: boolean
}

/** Fresh-session Auto follows the shared family tables (`chat/reasoning.ts`),
 *  but only where this runtime advertises that parser. CLI and typed overrides
 *  win. */
export function parserOptions(
  k: Pick<SessionKnobs, 'modelId' | 'engineOptions' | 'flags' | 'customCommand' | 'customCommandText'>,
  automatic: AutoParsers,
  supported: { reasoning: readonly string[]; tools: readonly string[] },
): EngineOptions {
  if (usingCustomCommand(k)) return k.engineOptions
  const out = { ...k.engineOptions }
  const fill = (field: 'reasoning_parser' | 'tool_call_parser', flag: string, auto: boolean, parser: string | null, names: readonly string[]) => {
    const said = k.flags.some(({ k: f }) => f.trim() === flag || f.trim().startsWith(`${flag}=`))
    if (auto && !said && out[field] === undefined && parser && names.includes(parser)) out[field] = parser
  }
  fill('reasoning_parser', '--reasoning-parser', automatic.reasoning, profileFor(k.modelId).parser, supported.reasoning)
  fill('tool_call_parser', '--tool-call-parser', automatic.tools, toolParserFor(k.modelId), supported.tools)
  return out
}

export function buildLaunchRequest(s: LaunchInputs): LaunchRequest {
  const custom = usingCustomCommand(s)
  const extraArgs = custom ? '' : flagsToArgs(s.flags)
  const engine = custom ? null : engineOptionsOf(s)
  const speculative = specRequest(s.spec)
  return {
    model_id: s.modelId,
    context: s.context,
    concurrency: s.concurrency,
    runtime: s.runtime,
    ...(s.nodeIds ? { node_ids: s.nodeIds } : {}),
    ...(s.nodeIds && s.gpuIds && Object.keys(s.gpuIds).length ? { gpu_ids: s.gpuIds } : {}),
    ...(s.degrees ? { parallelism: s.degrees } : {}),
    ...(custom ? { custom_command: s.customCommandText.trim() } : {}),
    ...(extraArgs ? { extra_args: extraArgs } : {}),
    ...(s.servedName.trim() ? { served_name: s.servedName.trim() } : {}),
    ...(!custom && s.enforceEager ? { enforce_eager: true } : {}),
    ...(!custom && !s.enforceEager && s.cudagraphCaptureSizes
      ? { cudagraph_capture_sizes: s.cudagraphCaptureSizes }
      : {}),
    // The gate sized the cache at this width and the engine has to be told it.
    ...(!custom && s.kvDtype ? { kv_dtype: s.kvDtype } : {}),
    // The scheme the verdict priced the weights at. Same grounds.
    ...(!custom && s.forcedQuant ? { dtype: s.forcedQuant } : {}),
    // A custom command has no speculative flag to carry; the pair is refused.
    ...(speculative && !custom ? { speculative } : {}),
    ...(!custom && s.speculativeTokens > 0 ? { speculative_tokens: s.speculativeTokens } : {}),
    // Always said, on or off, so the server's default never answers for the box.
    trust_remote_code: s.trustRemoteCode,
    ...(engine ? { engine_options: engine } : {}),
    ...(s.lifecycle ? { lifecycle: s.lifecycle } : {}),
    // Only gates somebody has read and ticked against THIS plan.
    ...Object.fromEntries((s.grants ?? []).map((g) => [g, true])),
  }
}

/** The URL-owned fields out of a route, by the same rules the session reads
 *  them. `fallback` supplies context/concurrency when the route has none. */
export function routeFields(
  route: Pick<Route, 'context' | 'concurrency' | 'on' | 'tp' | 'pp' | 'ep'> & Partial<Pick<Route, 'gpus'>>,
  fallback: { context: number; concurrency: number },
): RouteFields {
  return {
    context: route.context ?? fallback.context,
    concurrency: route.concurrency ?? fallback.concurrency,
    nodeIds: route.on,
    gpuIds: route.gpus ?? null,
    degrees: degreesFromRoute(route.tp, route.pp, route.ep),
  }
}

/** A saved request back into knobs and URL fields. `variant` is the ladder
 *  row whose `launchId` is the request's `model_id`, or null when none is. */
export function knobsFromRequest(
  req: LaunchRequest,
  ladder: { variants: QuantVariant[] } | null,
): {
  knobs: SessionKnobs
  route: Pick<Route, 'context' | 'concurrency' | 'on' | 'gpus' | 'tp' | 'pp' | 'ep'>
  variant: QuantVariant | null
} {
  const { env, ...typed } = req.engine_options ?? {}
  const p = req.parallelism
  const spec = specFromRequest(req.speculative)
  return {
    knobs: {
      modelId: req.model_id,
      runtime: req.runtime,
      customCommand: Boolean(req.custom_command),
      customCommandText: req.custom_command ?? '',
      flags: req.extra_args ? argsToFlags(req.extra_args) : [],
      servedName: req.served_name ?? '',
      enforceEager: req.enforce_eager === true,
      cudagraphCaptureSizes: req.cudagraph_capture_sizes ?? null,
      kvDtype: req.kv_dtype ?? '',
      forcedQuant: req.dtype ?? '',
      spec,
      speculativeTokens: req.speculative_tokens ?? 0,
      trustRemoteCode: req.trust_remote_code === true,
      engineOptions: typed,
      lifecycle: req.lifecycle ?? null,
      envRows: Object.entries(env ?? {}).map(([k, v]) => ({ k, v })),
    },
    route: {
      context: req.context,
      concurrency: req.concurrency,
      on: req.node_ids && req.node_ids.length ? [...new Set(req.node_ids)].sort() : null,
      gpus: req.gpu_ids && Object.keys(req.gpu_ids).length ? req.gpu_ids : null,
      tp: p ? (p.tensor_parallel ?? 1) : null,
      pp: p ? (p.pipeline_parallel ?? 1) : null,
      ep: p ? (p.expert_parallel ?? 1) : null,
    },
    variant: ladder?.variants.find((v) => launchId(v) === req.model_id) ?? null,
  }
}
