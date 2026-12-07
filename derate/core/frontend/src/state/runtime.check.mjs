// The runtime picker's rules, which types cannot check.
//
// `state/runtime.ts` answers three questions -- which pool a runtime spends,
// whether a given machine can carry a rank of it, and whether it shards --
// and every one of them is a boolean or a string union that typechecks
// whatever it returns. The compiler is satisfied by a `canCarryRank` that
// always says true; that would be silently wrong on exactly the cluster this
// file exists for, which is the one with no GPU in it. (Which engine to
// preselect is the server's now: `backend/models/autotune/engine.py`.)
//
// The case that cannot be tested any other way here: THIS box has GPUs. A
// GPU-less cluster is the whole subject and there is no hardware to reach it
// with, so the only way it is ever exercised is as a fixture.
//
//   node src/state/runtime.check.mjs
//
// Hermetic: no `// requires:` line, because nothing below reaches a network,
// a coordinator or a python interpreter. `runtime.ts` imports one `type`, so
// it bundles under `platform: 'neutral'` -- and that is enforcement rather
// than convention. The day somebody reaches for React in there, this breaks.

import { load, report } from '../check/harness.mjs'

const R = await load(import.meta.url, './runtime.ts')
const { check, done } = report()

const gpu = { profile: { addressable_memory: 120 * 1024 ** 3 } }
const cpu = { profile: { addressable_memory: 0 } }

// ── the picker's own consistency ────────────────────────────────────────────
//
// A union member with no option row is invisible in the picker while being
// perfectly valid everywhere else -- the exact bug a five-entry hand-kept list
// invites, and one no compiler sees.
const OPTIONS = R.RUNTIME_OPTIONS.map((o) => o.value)
const KNOWN = ['vllm', 'sglang', 'tts', 'llamacpp', 'ollama']
for (const name of KNOWN) {
  check(OPTIONS.includes(name), `${name} has a row in the picker`)
}
check(OPTIONS.length === KNOWN.length, 'and the picker offers nothing this file does not know about')
check(new Set(OPTIONS).size === OPTIONS.length, 'no runtime is offered twice')
check(R.RUNTIME_OPTIONS.every((o) => o.label.trim().length > 0), 'every option has a label to show')

// `asRuntime` is the narrowing used for anything arriving from outside the
// type system. A new member it does not accept round-trips to vllm, silently.
for (const name of KNOWN) {
  check(R.asRuntime(name) === name, `asRuntime keeps ${name}`)
}
check(R.asRuntime('nonsense') === 'vllm', 'and falls back rather than returning null')

// ── which pool, and which machines ──────────────────────────────────────────
check(R.memoryPool('llamacpp') === 'host', 'llamacpp spends host memory')
for (const name of ['vllm', 'sglang', 'tts']) {
  check(R.memoryPool(name) === 'gpu', `${name} spends GPU memory`)
}

// The mirror of `Drate_infrince/flags.py::placement_refusal`. Both directions are
// refusals, which is the part a single `addressable_memory > 0` test cannot
// express: the Pi is the only machine llamacpp will take, and the Spark is
// the only machine the other three will.
check(R.canCarryRank('vllm', gpu.profile) === true, 'vllm takes a machine with GPU memory')
check(R.canCarryRank('vllm', cpu.profile) === false, 'and refuses one without')
check(R.canCarryRank('llamacpp', cpu.profile) === true, 'llamacpp takes a machine with no GPU')
check(R.canCarryRank('llamacpp', gpu.profile) === false,
  'and refuses one with a GPU, rather than running on its CPU and wasting it')

// ── sharding ────────────────────────────────────────────────────────────────
check(R.shardsAcrossNodes('vllm') === true && R.shardsAcrossNodes('sglang') === true,
  'the two runtimes that split a model across ranks offer the degree fields')
check(R.shardsAcrossNodes('tts') === false, 'tts is one process holding one checkpoint')
check(R.shardsAcrossNodes('llamacpp') === false,
  'and llamacpp is refused above one rank by `shards=False`, so the fields are hidden rather than shown and rejected')
check(R.shardsAcrossNodes('ollama') === false, 'a provider has no ranks to speak of')

// ── the launcher line ───────────────────────────────────────────────────────
// The single predicate the plan call, the node board, the degrees, the verdict
// and Serve itself all branch on. llamacpp is on the cluster side of it, which
// is the entire difference between it and the ollama option beside it in the
// picker -- both say "(CPU)" and only one of them is launched from here.
for (const name of ['vllm', 'sglang', 'tts', 'llamacpp']) {
  check(R.servesOnCluster(name) === true, `${name} goes through the launcher`)
}
check(R.servesOnCluster('ollama') === false, 'and ollama does not')

done()
