// `buildLaunchRequest` and `knobsFromRequest` undo each other.
//
//   node src/tabs/models/launchRequest.check.mjs
//
// A knob one side forgets is a setting a saved profile, or a "Roll back to
// this", silently drops -- the same bug `restart.py` had server-side, where a
// crash relaunch lost kv_dtype, dtype, speculative and five more.

import { load, report } from '../../check/harness.mjs'

const M = await load(import.meta.url, './launchRequest.ts')
const { check, done } = report()

const eq = (a, b) => JSON.stringify(sortKeys(a)) === JSON.stringify(sortKeys(b))
function sortKeys(v) {
  if (Array.isArray(v)) return v.map(sortKeys)
  if (v && typeof v === 'object') return Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])]))
  return v
}

const ladder = {
  variants: [
    { repo_id: 'Qwen/Qwen3-8B', gguf_file: null, label: 'BF16' },
    { repo_id: 'Qwen/Qwen3-8B-GGUF', gguf_file: 'Qwen3-8B-Q4_K_M.gguf', label: 'Q4_K_M' },
  ],
}

const full = {
  model_id: 'Qwen/Qwen3-8B',
  context: 32768,
  concurrency: 8,
  runtime: 'vllm',
  node_ids: ['spark-01', 'spark-02'],
  parallelism: { tensor_parallel: 2, pipeline_parallel: 1, expert_parallel: 1, data_parallel: 1 },
  extra_args: '--max-num-seqs 8 --disable-log-requests',
  served_name: 'qwen-fast',
  cudagraph_capture_sizes: [1, 2, 4, 8],
  kv_dtype: 'fp8',
  dtype: 'fp8',
  speculative: { method: 'eagle3', num_speculative_tokens: 4, model: 'org/Qwen3-8B_eagle3' },
  speculative_tokens: 2,
  trust_remote_code: true,
  engine_options: {
    reasoning_parser: 'qwen3',
    tool_call_parser: 'hermes',
    prefix_caching: false,
    max_num_batched_tokens: 8192,
    cpu_offload_gb: 6,
    cpu_offload_experts: true,
    kv_offload_gb: 8,
    functions: { drafting: 'on', saved_chats: '4' },
    async_scheduling: true,
    limit_mm_per_prompt: { image: 2 },
    rope_factor: 2,
    generation_overrides: { temperature: 0.6, top_k: 20 },
    env: { NCCL_MAX_NCHANNELS: '2' },
  },
  lifecycle: { idle_unload_s: 3600, priority: 'high', start_at_boot: true },
}

const roundTrip = (req) => {
  const back = M.knobsFromRequest(req, ladder)
  const fields = M.routeFields(back.route, { context: 0, concurrency: 0 })
  return { back, built: M.buildLaunchRequest({ ...back.knobs, ...fields }) }
}

{
  const { back, built } = roundTrip(full)
  check(eq(built, full), 'every field round-trips through knobs and the URL fields')
  if (!eq(built, full)) console.log(JSON.stringify(sortKeys(built)), '\n', JSON.stringify(sortKeys(full)))
  check(back.variant?.label === 'BF16', 'model_id selects the ladder row whose launchId equals it')
  check(back.route.tp === 2 && back.route.on.join(',') === 'spark-01,spark-02', 'degrees and machines go to the URL')
  check(back.knobs.envRows.length === 1 && !('env' in back.knobs.engineOptions), 'env becomes rows, not a typed knob')
}

{
  const gguf = { ...full, model_id: 'hf://Qwen/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf' }
  check(roundTrip(gguf).back.variant?.label === 'Q4_K_M', 'a GGUF launch id selects its file row')
  check(roundTrip({ ...full, model_id: 'other/x' }).back.variant === null, 'an id no row launches selects none')
}

{
  const custom = {
    model_id: 'Qwen/Qwen3-8B', context: 4096, concurrency: 1, runtime: 'vllm',
    custom_command: 'vllm serve Qwen/Qwen3-8B --max-model-len 4096', trust_remote_code: false,
  }
  check(eq(roundTrip(custom).built, custom), 'a custom command round-trips alone')
  const knobs = M.knobsFromRequest(full, ladder).knobs
  const mixed = M.buildLaunchRequest({
    ...knobs, ...M.routeFields(M.knobsFromRequest(full, ladder).route, { context: 0, concurrency: 0 }),
    customCommand: true, customCommandText: 'vllm serve x',
  })
  const leaked = ['extra_args', 'kv_dtype', 'dtype', 'speculative', 'engine_options', 'cudagraph_capture_sizes']
    .filter((k) => k in mixed)
  check(leaked.length === 0, `nothing a custom command replaces is sent beside it (leaked: ${leaked.join(',') || 'none'})`)
  const ticked = M.buildLaunchRequest({ ...knobs, ...M.routeFields(M.knobsFromRequest(full, ladder).route, { context: 0, concurrency: 0 }), customCommand: true, customCommandText: '  ' })
  check(!('custom_command' in ticked) && 'extra_args' in ticked, 'a ticked but empty custom command is not in use')
}

{
  const minimal = { model_id: 'Qwen/Qwen3-8B', context: 8192, concurrency: 4, runtime: 'vllm' }
  const { built } = roundTrip(minimal)
  check(eq(built, { ...minimal, trust_remote_code: false }),
    'defaults send no keys, except remote code, which is always said')
  check(Object.values(built).every((v) => v !== null), 'no null values on the wire')
}

{
  const k = M.knobsFromRequest(full, ladder).knobs
  const f = M.routeFields(M.knobsFromRequest(full, ladder).route, { context: 0, concurrency: 0 })
  const eager = M.buildLaunchRequest({ ...k, ...f, enforceEager: true })
  check(eager.enforce_eager === true && !('cudagraph_capture_sizes' in eager), 'eager mode suppresses trimmed graph sizes')
  const granted = M.buildLaunchRequest({ ...k, ...f, grants: ['allow_over_live_memory'] })
  check(granted.allow_over_live_memory === true, 'a granted gate is sent as true')
  check(!('allow_over_live_memory' in M.knobsFromRequest(granted, ladder).knobs), 'grants never become a saved knob')
  const blankEnv = M.buildLaunchRequest({ ...k, ...f, engineOptions: {}, envRows: [{ k: ' ', v: 'x' }] })
  check(!('engine_options' in blankEnv), 'a nameless env row and no typed knobs send no engine_options')
}

{
  const on = { cpu_offload_gb: 6, cpu_offload_experts: true }
  const cleared = M.withOption(on, { cpu_offload_gb: null })
  check(M.engineOptionsOf({ engineOptions: cleared, envRows: [] }) === null, 'experts-only is not sent without an amount')
  check(eq(M.withOption(cleared, { cpu_offload_gb: 8 }), { cpu_offload_gb: 8, cpu_offload_experts: true }),
    'retyping the amount keeps experts-only')
  const heading = (engineOptions, forcedQuant = '') => M.memorySummary({ kvDtype: '', forcedQuant, engineOptions })
  check(heading({}) === 'Memory — kv default', 'the memory heading at its defaults')
  check(heading({ ...on, kv_offload_gb: 8 }, 'fp8') ===
    'Memory — kv default, weights fp8, 6 GiB of experts off each GPU, 8 GiB extra KV cache', 'the memory heading names offloading')
}

{
  check(M.specRequest({ method: 'eagle3', tokens: 3, model: '' }) === null,
    'a head picked but not yet typed is not a request')
  check(M.specRequest(null) === null, 'no selection is one token per step')
  for (const wire of [{ method: 'mtp', num_speculative_tokens: 1 }, { method: 'dflash', num_speculative_tokens: 7, model: 'z/Qwen4-DFlash2' }]) {
    check(eq(M.specRequest(M.specFromRequest(wire)), wire), `specFromRequest undoes specRequest (${wire.method})`)
  }
  check(M.specFromRequest({ method: 'mtp', num_speculative_tokens: 1, model: null }).model === undefined,
    'a planned spec with a null head reads as no head')
  check(M.specFromRequest(null) === null, 'no speculative request is no selection')
  for (const n of [0, -1, 1.5, undefined]) {
    check(M.specFromRequest({ method: 'mtp', num_speculative_tokens: n }) === null, `a saved count of ${n} is no selection`)
  }
  check(eq(M.specRequest({ method: 'mtp', tokens: 1 }), { method: 'mtp', num_speculative_tokens: 1 }),
    'a checkpoint method sends no head')
  const back = M.knobsFromRequest(full, ladder)
  check(eq(back.knobs.spec, { method: 'eagle3', tokens: 4, model: 'org/Qwen3-8B_eagle3' }) && !('spec' in back.route),
    'a saved speculative choice comes back as session state, never as a URL field')
  check(M.flagsToArgs(M.argsToFlags('--a 1 --b --c x')) === '--a 1 --b --c x', 'flag rows round-trip')
}

{
  const k = { ...M.knobsFromRequest(full, ladder).knobs, modelId: 'Qwen/Qwen4-27B', engineOptions: {}, flags: [] }
  const resolve = (patch = {}, automatic = true, supported = ['qwen3', 'qwen4']) =>
    M.parserOptions({ ...k, ...patch }, { reasoning: automatic, tools: false }, { reasoning: supported, tools: ['qwen4'] })
  check(resolve().reasoning_parser === 'qwen4', 'fresh Auto picks Qwen4 from the shared family mapping')
  check(resolve({ modelId: 'Qwen/Qwen3-8B' }).reasoning_parser === 'qwen3', 'Auto follows the selected model family')
  check(!resolve({}, true, ['qwen3']).reasoning_parser && !resolve({}, true, []).reasoning_parser, 'unsupported parser and runtime without parsers do not inject a default')
  check(!resolve({ modelId: 'other/unknown' }).reasoning_parser && !resolve({ modelId: 'Qwen/Qwen3-30B-A3B-Instruct-2507' }).reasoning_parser, 'unknown and non-thinking checkpoints keep no parser')
  for (const modelId of ['Qwen/Qwen3-Coder-30B-A3B-Instruct', 'Qwen/Qwen3-Next-80B-A3B-Instruct', 'qwen4-finetunes/Llama-3.1-8B']) {
    check(!resolve({ modelId }).reasoning_parser, `${modelId}: Auto does not inject a reasoning parser`)
  }
  check(resolve({ engineOptions: { reasoning_parser: null } }).reasoning_parser === null, 'explicit None wins over Auto')
  check(resolve({ engineOptions: { reasoning_parser: 'manual' } }).reasoning_parser === 'manual', 'explicit saved parser is never replaced, even if unadvertised')
  check(!resolve({}, false).reasoning_parser, 'loaded request without parser stays None')
  check(!resolve({ flags: [{ k: '--reasoning-parser', v: 'custom' }] }).reasoning_parser && !resolve({ flags: [{ k: '--reasoning-parser=custom', v: '' }] }).reasoning_parser, 'CLI parser forms suppress automatic selection')
  check(!resolve({ flags: [{ k: '--reasoning-parser', v: '' }] }).reasoning_parser, 'malformed explicit parser is left for the coordinator to refuse')
  check(!resolve({ customCommand: true, customCommandText: 'vllm serve x' }).reasoning_parser, 'custom command never acquires a typed Auto parser')
  const none = M.withOption({ reasoning_parser: null }, { max_num_batched_tokens: 2048 })
  check(none.reasoning_parser === null && M.engineOptionsOf({ engineOptions: none, envRows: [] }).reasoning_parser === null, 'None survives other knob edits and wire serialization')
  check(!('reasoning_parser' in M.withOption(none, { reasoning_parser: undefined })), 'choosing Auto clears the explicit None')
  const tools = (patch = {}, automatic = true, supported = ['hermes', 'inkling', 'qwen3_coder', 'qwen4']) =>
    M.parserOptions({ ...k, ...patch }, { reasoning: false, tools: automatic }, { reasoning: [], tools: supported }).tool_call_parser
  check(tools({ modelId: 'thinkingmachines/Inkling-2-Mini' }) === 'inkling' && tools({ modelId: 'Qwen/Qwen3-8B' }) === 'hermes', 'Auto picks the tool-call parser of the family')
  check(tools({ modelId: 'other/unknown' }) === undefined && tools({}, true, ['hermes']) === undefined, 'an unknown family or an engine without that parser gets none')
  check(tools({}, false) === undefined, 'a loaded request without a tool-call parser stays without one')
  check(tools({ engineOptions: { tool_call_parser: null } }) === null && tools({ engineOptions: { tool_call_parser: 'manual' } }) === 'manual', 'a chosen None or name wins over Auto')
  check(tools({ flags: [{ k: '--tool-call-parser=x', v: '' }] }) === undefined && tools({ customCommand: true, customCommandText: 'vllm serve x' }) === undefined, 'a typed flag or custom command suppresses Auto')
  check(M.withOption({ tool_call_parser: null }, { max_num_batched_tokens: 2048 }).tool_call_parser === null, 'a tool-call None survives other knob edits')
  check(roundTrip({ ...full, engine_options: { reasoning_parser: null } }).built.engine_options.reasoning_parser === null, 'explicit None survives a saved request roundtrip')
}

done()
