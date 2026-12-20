import { load, report } from '../../check/harness.mjs'
const M = await load(import.meta.url, './quantPicks.ts')
const { variantKey, partitionForRuntime } = await load(import.meta.url, './ollamaTarget.ts')
const { sizedOnCaption, namedPlacement } = await load(import.meta.url, './ladder.ts')
const { check, done } = report()

// Trimmed by hand from a live `GET /api/models/variants?model_id=Qwen/Qwen3-8B`
// on 2026-11-20 (45 rows -> 8), every field kept.
const LADDER = {
  "model_id": "Qwen/Qwen3-8B",
  "variants": [
    {
      "dtype": "q8_0",
      "label": "UD-Q8_K_XL",
      "repo_id": "unsloth/Qwen3-8B-GGUF",
      "source": "gguf_file",
      "gguf_file": "Qwen3-8B-UD-Q8_K_XL.gguf",
      "shard_count": 1,
      "shard_files": [
        "Qwen3-8B-UD-Q8_K_XL.gguf"
      ],
      "file_bytes": 10824038208,
      "downloads": null,
      "launchable": true,
      "note": "one file inside a GGUF repository; size is measured, not estimated",
      "bits_per_weight": 8.5,
      "family": "gguf",
      "verdict": "fits",
      "fits": true,
      "headroom": 23661458602,
      "reason": "Fits: 16.9 GiB of 38.9 GiB allocatable right now per rank, 22.0 GiB headroom. Predicted decode 24 tok/s at short context, falling to 10 tok/s at 40960. Per sequence. Context could go to 201216 tokens at 1 sequences.",
      "predicted_decode_tps": 10.184871472904733,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 97534694570,
      "static_reason": "Fits: 16.9 GiB of 107.7 GiB usable per rank, 90.8 GiB headroom. Predicted decode 24 tok/s at short context, falling to 10 tok/s at 40960. Per sequence. Context could go to 701952 tokens at 1 sequences.",
      "static_predicted_decode_tps": 10.184871472904733,
      "rank": 0
    },
    {
      "dtype": "fp8",
      "label": "Qwen3-8B-FP8",
      "repo_id": "Qwen/Qwen3-8B-FP8",
      "source": "repo_name",
      "gguf_file": null,
      "shard_count": 2,
      "shard_files": [
        "model-00001-of-00002.safetensors",
        "model-00002-of-00002.safetensors"
      ],
      "file_bytes": 9436628784,
      "downloads": 293658,
      "launchable": true,
      "note": "scheme read from the repository name",
      "bits_per_weight": 8.0,
      "family": "float",
      "verdict": "fits",
      "fits": true,
      "headroom": 25048868026,
      "reason": "Fits: 15.6 GiB of 38.9 GiB allocatable right now per rank, 23.3 GiB headroom. Predicted decode 25 tok/s at short context, falling to 11 tok/s at 40960. Per sequence. Context could go to 210432 tokens at 1 sequences.",
      "predicted_decode_tps": 10.5512561429603,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 98922103994,
      "static_reason": "Fits: 15.6 GiB of 107.7 GiB usable per rank, 92.1 GiB headroom. Predicted decode 25 tok/s at short context, falling to 11 tok/s at 40960. Per sequence. Context could go to 711680 tokens at 1 sequences.",
      "static_predicted_decode_tps": 10.5512561429603,
      "rank": 1
    },
    {
      "dtype": "q8_0",
      "label": "Q8_0",
      "repo_id": "unsloth/Qwen3-8B-GGUF",
      "source": "gguf_file",
      "gguf_file": "Qwen3-8B-Q8_0.gguf",
      "shard_count": 1,
      "shard_files": [
        "Qwen3-8B-Q8_0.gguf"
      ],
      "file_bytes": 8709519168,
      "downloads": null,
      "launchable": true,
      "note": "one file inside a GGUF repository; size is measured, not estimated",
      "bits_per_weight": 8.5,
      "family": "gguf",
      "verdict": "fits",
      "fits": true,
      "headroom": 25775977642,
      "reason": "Fits: 14.9 GiB of 38.9 GiB allocatable right now per rank, 24.0 GiB headroom. Predicted decode 24 tok/s at short context, falling to 10 tok/s at 40960. Per sequence. Context could go to 215552 tokens at 1 sequences.",
      "predicted_decode_tps": 10.184871472904733,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 99649213610,
      "static_reason": "Fits: 14.9 GiB of 107.7 GiB usable per rank, 92.8 GiB headroom. Predicted decode 24 tok/s at short context, falling to 10 tok/s at 40960. Per sequence. Context could go to 716288 tokens at 1 sequences.",
      "static_predicted_decode_tps": 10.184871472904733,
      "rank": 2
    },
    {
      "dtype": "awq_int4",
      "label": "Qwen3-8B-AWQ",
      "repo_id": "Qwen/Qwen3-8B-AWQ",
      "source": "repo_name",
      "gguf_file": null,
      "shard_count": 2,
      "shard_files": [
        "model-00001-of-00002.safetensors",
        "model-00002-of-00002.safetensors"
      ],
      "file_bytes": 6098581864,
      "downloads": 873640,
      "launchable": true,
      "note": "scheme read from the repository name",
      "bits_per_weight": 4.5,
      "family": "int",
      "verdict": "fits",
      "fits": true,
      "headroom": 28386914946,
      "reason": "Fits: 12.5 GiB of 38.9 GiB allocatable right now per rank, 26.4 GiB headroom. Predicted decode 44 tok/s at short context, falling to 14 tok/s at 40960. Per sequence. Context could go to 232960 tokens at 1 sequences.",
      "predicted_decode_tps": 14.10244966172154,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 102260150914,
      "static_reason": "Fits: 12.5 GiB of 107.7 GiB usable per rank, 95.2 GiB headroom. Predicted decode 44 tok/s at short context, falling to 14 tok/s at 40960. Per sequence. Context could go to 734208 tokens at 1 sequences.",
      "static_predicted_decode_tps": 14.10244966172154,
      "rank": 11
    },
    {
      "dtype": "q4_k_m",
      "label": "UD-Q4_K_XL",
      "repo_id": "unsloth/Qwen3-8B-GGUF",
      "source": "gguf_file",
      "gguf_file": "Qwen3-8B-UD-Q4_K_XL.gguf",
      "shard_count": 1,
      "shard_files": [
        "Qwen3-8B-UD-Q4_K_XL.gguf"
      ],
      "file_bytes": 5135722304,
      "downloads": null,
      "launchable": true,
      "note": "one file inside a GGUF repository; size is measured, not estimated",
      "bits_per_weight": 4.9,
      "family": "gguf",
      "verdict": "fits",
      "fits": true,
      "headroom": 29349774506,
      "reason": "Fits: 11.6 GiB of 38.9 GiB allocatable right now per rank, 27.3 GiB headroom. Predicted decode 41 tok/s at short context, falling to 14 tok/s at 40960. Per sequence. Context could go to 239616 tokens at 1 sequences.",
      "predicted_decode_tps": 13.580095633046723,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 103223010474,
      "static_reason": "Fits: 11.6 GiB of 107.7 GiB usable per rank, 96.1 GiB headroom. Predicted decode 41 tok/s at short context, falling to 14 tok/s at 40960. Per sequence. Context could go to 740864 tokens at 1 sequences.",
      "static_predicted_decode_tps": 13.580095633046723,
      "rank": 19
    },
    {
      "dtype": "q4_k_m",
      "label": "Q4_K_M",
      "repo_id": "unsloth/Qwen3-8B-GGUF",
      "source": "gguf_file",
      "gguf_file": "Qwen3-8B-Q4_K_M.gguf",
      "shard_count": 1,
      "shard_files": [
        "Qwen3-8B-Q4_K_M.gguf"
      ],
      "file_bytes": 5027784512,
      "downloads": null,
      "launchable": true,
      "note": "one file inside a GGUF repository; size is measured, not estimated",
      "bits_per_weight": 4.9,
      "family": "gguf",
      "verdict": "fits",
      "fits": true,
      "headroom": 29457712298,
      "reason": "Fits: 11.5 GiB of 38.9 GiB allocatable right now per rank, 27.4 GiB headroom. Predicted decode 41 tok/s at short context, falling to 14 tok/s at 40960. Per sequence. Context could go to 240640 tokens at 1 sequences.",
      "predicted_decode_tps": 13.580095633046723,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 103330948266,
      "static_reason": "Fits: 11.5 GiB of 107.7 GiB usable per rank, 96.2 GiB headroom. Predicted decode 41 tok/s at short context, falling to 14 tok/s at 40960. Per sequence. Context could go to 741376 tokens at 1 sequences.",
      "static_predicted_decode_tps": 13.580095633046723,
      "rank": 20
    },
    {
      "dtype": "q2_k",
      "label": "UD-Q2_K_XL",
      "repo_id": "unsloth/Qwen3-8B-GGUF",
      "source": "gguf_file",
      "gguf_file": "Qwen3-8B-UD-Q2_K_XL.gguf",
      "shard_count": 1,
      "shard_files": [
        "Qwen3-8B-UD-Q2_K_XL.gguf"
      ],
      "file_bytes": 3501975360,
      "downloads": null,
      "launchable": true,
      "note": "one file inside a GGUF repository; size is measured, not estimated",
      "bits_per_weight": 2.63,
      "family": "gguf",
      "verdict": "fits",
      "fits": true,
      "headroom": 30983521450,
      "reason": "Fits: 10.1 GiB of 38.9 GiB allocatable right now per rank, 28.9 GiB headroom. Predicted decode 76 tok/s at short context, falling to 17 tok/s at 40960. Per sequence. Context could go to 250880 tokens at 1 sequences.",
      "predicted_decode_tps": 17.19035385565082,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits",
      "static_fits": true,
      "static_headroom": 104856757418,
      "static_reason": "Fits: 10.1 GiB of 107.7 GiB usable per rank, 97.7 GiB headroom. Predicted decode 76 tok/s at short context, falling to 17 tok/s at 40960. Per sequence. Context could go to 751616 tokens at 1 sequences.",
      "static_predicted_decode_tps": 17.19035385565082,
      "rank": 33
    },
    {
      "dtype": "bf16",
      "label": "bf16",
      "repo_id": "Qwen/Qwen3-8B",
      "source": "self",
      "gguf_file": null,
      "shard_count": 1,
      "shard_files": [],
      "file_bytes": 16381516776,
      "downloads": null,
      "launchable": true,
      "note": "the repository as it stands",
      "bits_per_weight": 16.0,
      "family": "float",
      "verdict": "fits_degraded",
      "fits": true,
      "headroom": 18103980034,
      "reason": "Loads with 16.9 GiB to spare, but predicted decode is 6.7 tok/s, under the 10 tok/s usability threshold. Bandwidth bound: 22.4 GB moves per decoded token at 273 GB/s. Adding nodes will not fix this \u2014 a smaller quantization, a smaller model, or an MoE with fewer active parameters will.",
      "predicted_decode_tps": 6.696766515861283,
      "context": 40960,
      "max_seqs": 1,
      "static_verdict": "fits_degraded",
      "static_fits": true,
      "static_headroom": 91977216002,
      "static_reason": "Loads with 85.7 GiB to spare, but predicted decode is 6.7 tok/s, under the 10 tok/s usability threshold. Bandwidth bound: 22.4 GB moves per decoded token at 273 GB/s. Adding nodes will not fix this \u2014 a smaller quantization, a smaller model, or an MoE with fewer active parameters will.",
      "static_predicted_decode_tps": 6.696766515861283,
      "rank": 44
    }
  ],
  "recommended": {
    "repo_id": "unsloth/Qwen3-8B-GGUF",
    "label": "UD-Q8_K_XL",
    "dtype": "q8_0",
    "reason": "Fits: 16.9 GiB of 38.9 GiB allocatable right now per rank, 22.0 GiB headroom. Predicted decode 24 tok/s at short context, falling to 10 tok/s at 40960. Per sequence. Context could go to 201216 tokens at 1 sequences."
  },
  "sized_on": {
    "nodes": [
      "spark-26af"
    ],
    "probed_node": "spark-26af",
    "budget_basis": "gpu",
    "local_serving": true,
    "tensor_parallel": 1,
    "allocatable_per_node": 41800970730,
    "usable_per_node": 115674206698,
    "budget_is_live": true
  },
  "gguf_runtimes": ["llamacpp"],
  "heuristic": true,
  "note": "Names are the only signal most quantizers leave, so this is a shortlist to offer a user, not a promise that each one loads.",
  "from_cache": false
}

const v = (label, bits) => ({ ...LADDER.variants[0], label, bits_per_weight: bits })
check(['16', '8', '5', '2'].join() === [16, 8.5, 4.85, 2.4].map((b) => M.tierOf(v('x', b))).join(), 'tierOf reads measured bits first')
check(M.tierOf(v('UD-Q4_K_XL', null)) === '4', 'UD-Q4_K_XL with no bits is 4-bit')
check(M.tierOf(v('FP8', null)) === '8', 'FP8 with no bits is 8-bit')
// A K-quant measures above its name (Q4_K_M ~4.9 bpw); the name decides.
check(M.tierOf(v('Q4_K_M', 4.9)) === '4' && M.tierOf(v('UD-Q4_K_XL', 4.9)) === '4' && M.tierOf(v('IQ4_XS', 4.46)) === '4', 'a Q4 name is 4-bit whatever it measures')
check(M.tierOf(v('Q8_0', 8.5)) === '8' && M.tierOf(v('UD-IQ1_M', 2.15)) === '1', 'Q8_0 is 8-bit and IQ1_M is 1-bit')

// The live recommendation is a GGUF, which llamacpp serves and vllm does not.
const gguf = M.recommendedPicks(LADDER, 'llamacpp')
check(gguf[0]?.title === 'BEST QUALITY THAT FITS' && gguf[0].variant.label === LADDER.recommended.label && gguf[0].variant.repo_id === LADDER.recommended.repo_id, 'under llamacpp the recommended row is the first card')
check(new Set(gguf.map((p) => variantKey(p.variant))).size === gguf.length, 'no two cards share a row')
const ud = gguf.find((p) => p.title === 'UNSLOTH’S PICK')
check(ud?.variant.label === 'UD-Q4_K_XL', 'Unsloth’s pick is UD-Q4_K_XL')

// Under vllm a runtime-blind GGUF recommendation must not lead or be the
// default: the plan refuses it, so it would open every model on a refusal.
const st = M.recommendedPicks(LADDER, 'vllm')
check(st[0]?.title === 'BEST QUALITY THAT FITS' && st[0].variant.gguf_file == null && st[0].variant.fits === true, 'under vllm the first card is the best fitting safetensors row')
check(st.every((p) => p.variant.gguf_file == null), 'under vllm no card is a GGUF')
check(M.defaultVariant(LADDER, 'vllm', null)?.gguf_file == null, 'under vllm the default is not the GGUF recommendation')

check(M.defaultVariant(LADDER, 'vllm', 'Q4_K_M')?.label === 'Q4_K_M', 'a preferred label is selected')
check(M.defaultVariant(LADDER, 'vllm', 'Q4_K_XL')?.label === 'UD-Q4_K_XL', 'a link label without UD- finds the Dynamic row')
check(M.defaultVariant(LADDER, 'llamacpp', null)?.label === LADDER.recommended.label, 'no preference selects the recommendation where it is servable')
check(M.defaultVariant(null, 'vllm', null) === null, 'no ladder, no selection')
// A pasted unsloth link names unsloth's file, not the first publisher's with that label.
const twoPublishers = structuredClone(LADDER)
const theirs = twoPublishers.variants.find((x) => x.label === 'Q4_K_M')
twoPublishers.variants.unshift({ ...theirs, repo_id: 'someone/Qwen3-8B-GGUF' })
twoPublishers.model_id = theirs.repo_id
check(M.defaultVariant(twoPublishers, 'llamacpp', 'Q4_K_M')?.repo_id === theirs.repo_id, 'a pasted link selects its own repository\'s file when two publish the label')

// vllm-gguf-plugin in vllm's image: GGUF rows are OFFERED under vllm -- a
// pasted link selects one and the list marks it servable -- but never picked
// for the operator. It serves on one rank, through a plugin, and as the
// smallest file that fits it would otherwise win every card.
const plugin = { ...structuredClone(LADDER), gguf_runtimes: ['llamacpp', 'vllm'] }
const offered = partitionForRuntime(plugin.variants, 'vllm', plugin.gguf_runtimes).servable
check(offered.some((x) => x.gguf_file != null) && offered.some((x) => x.gguf_file == null), 'with the plugin, vllm offers GGUF and safetensors rows')
check(M.recommendedPicks(plugin, 'vllm').every((p) => p.variant.gguf_file == null), 'with the plugin, no vllm card is a GGUF')
check(M.defaultVariant(plugin, 'vllm', null)?.gguf_file == null, 'with the plugin, the vllm default is still not a GGUF')
const linked = M.defaultVariant(plugin, 'vllm', 'Q4_K_M')
check(linked?.gguf_file != null && offered.includes(linked), 'with the plugin, a pasted GGUF link selects a row vllm can serve')

// A page about one file (a hub blob id) opens on that file, not on another
// publisher's larger copy the ladder ranks first (3090 bed, 2026-12-10).
{
  const q4 = plugin.variants.find((x) => x.label === 'Q4_K_M')
  const blob = {
    ...plugin, model_id: `${q4.repo_id}/${q4.gguf_file}`,
    variants: [
      { ...q4, repo_id: 'someone-else/Qwen3-8B-Q4_K_M.gguf', file_bytes: (q4.file_bytes ?? 0) + 1, source: 'gguf_file' },
      { ...q4, source: 'self' },
    ],
  }
  blob.recommended = { ...plugin.recommended, repo_id: 'someone-else/Qwen3-8B-Q4_K_M.gguf', label: 'Q4_K_M' }
  const opened = M.defaultVariant(blob, 'vllm', null)
  check(opened?.repo_id === q4.repo_id && opened?.gguf_file === q4.gguf_file, 'a blob page opens on its own file')
}
check(!partitionForRuntime(LADDER.variants, 'vllm', LADDER.gguf_runtimes).servable.includes(M.defaultVariant(LADDER, 'vllm', 'Q4_K_M')), 'without it, the same link selects a row vllm cannot')
const onlyGguf = { ...plugin, recommended: null, variants: plugin.variants.filter((x) => x.gguf_file != null) }
check(M.recommendedPicks(onlyGguf, 'vllm').length > 0 && M.recommendedPicks(onlyGguf, 'vllm').every((p) => p.variant.gguf_file != null), 'a repository of GGUF files alone still has cards under vllm with the plugin')
// ollama loads GGUF and nothing else: holding GGUF back from vllm's cards
// must not empty its cards, nor move its default off the recommendation.
check(M.recommendedPicks(plugin, 'ollama').length > 0 && M.recommendedPicks(LADDER, 'ollama').length > 0, 'ollama still has cards')
check(M.defaultVariant(LADDER, 'ollama', null)?.label === LADDER.recommended.label, 'ollama still opens on the recommendation')
// A coordinator older than the UI sends no gguf_runtimes: no plugin, no throw.
const older = structuredClone(LADDER); delete older.gguf_runtimes
check(M.defaultVariant(older, 'vllm', null)?.gguf_file == null && M.repoGroups(older, 'vllm').length > 0 && M.recommendedPicks(older, 'vllm').length > 0, 'a ladder without gguf_runtimes reads as no plugin')
check(M.defaultVariant(onlyGguf, 'vllm', null)?.gguf_file != null && partitionForRuntime(onlyGguf.variants, 'vllm', onlyGguf.gguf_runtimes).servable.includes(M.defaultVariant(onlyGguf, 'vllm', null)), 'a repository of GGUF files alone opens on a servable one')

// An unsized ladder recommends nothing, and the page's own checkpoint is
// then the default -- not whichever repository ranks first. Seen with
// RadixArk/Qwen4-35B-A3B-NVFP4 opening on Qwen/Qwen4-35B-A3B-FP8.
{
  const unsized = structuredClone(LADDER)
  unsized.recommended = null
  for (const r of unsized.variants) { r.fits = null; r.source = 'repo_name' }
  const safetensors = unsized.variants.filter((r) => r.gguf_file == null && r.launchable)
  const own = safetensors[safetensors.length - 1]
  own.source = 'self'
  check(M.defaultVariant(unsized, 'vllm', null) === own, 'with nothing recommended, the page\'s own checkpoint is the default')
  own.source = 'repo_name'
  check(M.defaultVariant(unsized, 'vllm', null) === safetensors[0], 'with no own row either, the first servable row still is')
}

const groups = M.repoGroups(LADDER, 'vllm')
check(groups[0]?.repo === 'Qwen/Qwen3-8B', 'the base repo is the first group')
check(groups.find((g) => g.repo === 'unsloth/Qwen3-8B-GGUF')?.variants.length === 5, 'rows group by repository')

const idle = structuredClone(LADDER)
idle.recommended = null
for (const r of idle.variants) r.fits = false
check(M.recommendedPicks(idle, 'vllm')[0]?.title === 'BEST ONCE A NODE IS FREE', 'with nothing fitting now, the idle-hardware fit leads')
// The caption under the Quantization header. With nothing ticked the ladder
// sizes on the planner's group of like machines, so without this line ticking those
// changed nothing and read as the board being ignored.
const one = sizedOnCaption(LADDER.sized_on)
check(one === 'Sized on spark-26af, against what that node can hand out right now (38.9 GiB per node).',
  `one machine, live: ${one}`)
const pair = sizedOnCaption({ ...LADDER.sized_on, nodes: ['spark-26af', 'spark-4d38'], tensor_parallel: 2 })
check(pair.startsWith('Sized on spark-26af and spark-4d38 (TP 2), against what the nodes'),
  `two machines name both and the degree: ${pair}`)
check(!sizedOnCaption({ ...LADDER.sized_on, nodes: ['a', 'b'], tensor_parallel: 1 }).includes('tensor-parallel'),
  'a degree of 1 is not stated as a split')
const none = sizedOnCaption({ ...LADDER.sized_on, nodes: [], allocatable_per_node: null })
check(none === 'Sized on this cluster, against what the nodes can hand out right now.',
  `no placement (the model did not resolve) names no machine: ${none}`)
const fixed = sizedOnCaption({ ...LADDER.sized_on, budget_is_live: false, allocatable_per_node: null })
check(fixed.includes('the idle-hardware ceiling (107.7 GiB per node) — there is no live memory reading'),
  `a static budget says so and names the ceiling: ${fixed}`)
check(sizedOnCaption({ ...LADDER.sized_on, budget_basis: 'host_memory', local_serving: false }).includes('nothing here can be served'),
  'host memory with no host-pool runtime says nothing can be served')
check(sizedOnCaption({ ...LADDER.sized_on, budget_basis: 'host_memory', local_serving: true }).includes('CPU runtime'),
  'host memory with a host-pool runtime says the CPU runtime')
// The model list's caption names machines through the same function.
check(namedPlacement([], { tensor_parallel: 2 }, 'no machine') === 'no machine', 'an empty list says the caller\'s own word')
check(namedPlacement(['a', 'b', 'c'], { tensor_parallel: 2 }, 'x') === 'a, b and c (TP 2)', 'three named, the degree stated')
check(sizedOnCaption({ ...LADDER.sized_on, budget_is_live: undefined }).includes('idle-hardware ceiling'),
  'a basis that does not say it is live is not described as live')
// The planner pipelines over a slow or unmeasured link, and says so.
const piped = sizedOnCaption({ ...LADDER.sized_on, nodes: ['spark-26af', 'spark-4d38'], tensor_parallel: 1, pipeline_parallel: 2 })
check(piped.startsWith('Sized on spark-26af and spark-4d38 (PP 2), '), `a pipeline is named as one: ${piped}`)
check(namedPlacement(['a', 'b', 'c', 'd'], { tensor_parallel: 2, pipeline_parallel: 2 }, 'x') === 'a, b, c and d (TP 2 · PP 2)',
  'a hybrid split names both degrees, as the Verdict card spells them')
check(!sizedOnCaption({ ...LADDER.sized_on, nodes: ['a', 'b'], tensor_parallel: 1 }).includes('PP'),
  'a basis from a server without pipeline_parallel states no split it was not given')

// A file vLLM cannot load gets the version it can, never another GGUF.
const refusedFile = LADDER.variants.find((v) => v.label === 'Q4_K_M')
const swap = M.runnableInstead(LADDER, 'vllm', refusedFile)
check(swap != null && swap.gguf_file == null && swap.fits === true, 'a refused GGUF is answered with a row vllm loads and that fits')
check(M.runnableInstead(plugin, 'vllm', refusedFile)?.gguf_file == null, 'and not with another GGUF where the plugin reads some')
check(M.runnableInstead({ ...LADDER, variants: LADDER.variants.map((v) => ({ ...v, fits: false })) }, 'vllm', refusedFile) === null, 'nothing that fits, nothing offered')
check(M.runnableInstead({ ...LADDER, recommended: null, variants: LADDER.variants.map((v) => ({ ...v, fits: null })) }, 'vllm', refusedFile)?.source === 'self', 'on an unsized ladder, the page\'s own checkpoint is offered')
check(M.runnableInstead(onlyGguf, 'vllm', onlyGguf.variants[0]) === null, 'a repository of GGUF files alone offers no swap')
done()
