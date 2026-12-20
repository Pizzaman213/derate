# fit

The blocking pre-launch out-of-memory gate. Every other tool in this space
estimates and then lets you launch anyway; this one refuses, and when it
refuses it names the term that blew the budget and the specific change that
would work. A reason string that says only "does not fit" is a bug in this
package, not a terse answer.

The whole gate is one inequality, evaluated per rank:

```
weights + kv_cache + activations + comm_buffers + replicated
    + framework_overhead  <=  usable_memory
```

`capacity.py` inverts it. Instead of "does this model fit", it answers "given
this hardware as it is right now, which models run, at what quantization, and
which is the largest of them".

`qwen4_cache.py` owns the verified Qwen4 baseline as well as its physical
allocation. `/api/models/detail` adds `supported_launch` only when the resolved
shape carries validated Qwen4 cache geometry; other shapes return `null`.
The metadata contains a label, the Spark default's image id, and a complete launch
request: vLLM, single-rank degrees, FP8 KV, context 4096, concurrency 1, prefix
caching off, batched tokens 2048, `qwen4` reasoning parser, and an explicit
`trust_remote_code` opt-in. This is API metadata only; the UI uses ordinary
controls and does not apply it automatically or rewrite saved profiles.
It does not select or verify an image. The launch guard still requires the selected node's
image to be one of `QWEN4_IMAGES` and refuses incompatible requests, naming the fields
that disagree. A node that does not hold the image yet is judged by the digest in its
reference, which is what the launch pulls, and the id the pull brought is checked again
before the engine starts. A tag without a digest is refused there, naming the row to pin.

`QWEN4_IMAGES` is every image ID the recipe may run on, and all of them are vLLM
0.35.0rc1.dev290 at commit f8d35134, so the allocator here is one piece of code in each:
the arm64 `derate-local/qwen4-dflash:f8d35134` it was measured on, which adds only a DFlash
patch that this recipe's no-speculation rule never exercises, and the upstream
`vllm/vllm-openai:nightly-f8d35134...` it was built from. The nightly is listed by config
digest (the classic overlay2 store's `Id`) and by index digest (the containerd store's).
derate's own GB10 image, the default there (row `vllm-gguf-gb10`), is the measured build plus
the audio layer and vllm-gguf-plugin, so a Spark serves Qwen4 with nothing pinned. An x86
machine such as an RTX 5090 gets the nightly by default (row `upstream-nightly-f8d35134`), by
digest because Docker Hub dropped the tag. An RTX 3090-class card does not: its default is
vLLM 0.35.0, which changed the block pool and the cache coordinator, so it is not approved. Qwen4 is measured
on GB10 only; on any other card the first launch is the evidence.

On a Spark the launcher adds `--engram-config {"cpu_offload": false}`
(`ple_tables_at`). vLLM's default holds the n-gram tables in pinned host
memory, rounded up to a power of two (19.1 GiB becomes 32), and there that is the GPU's own
pool: Qwen4 FP8 used 77-82 GiB against a 58.1 GiB charge. With the flag it held 63.4 GiB
on the device against the 63.2 GiB that day's gate charged (2026-12-11), and today's gate
charges 66.0 at 4096 x 1: the tables cost their stored size, once.

What a request leaves to the planner is filled, not refused: `qwen4_defaults`
gives an absent `kv_dtype` FP8 and absent `prefix_caching` /
`max_num_batched_tokens` the recipe's values, in `_plan_and_fit`, so plan,
preview and launch see one request. A value the caller named is kept and
refused by field. A contrary `kv_dtype` is refused there, before planning,
because the gate cannot price this pool at any other width. When there are
several candidate machines, the planner keeps only those whose image is one of
`QWEN4_IMAGES`, held or to be pulled by digest, and says which it left out. The catalogue
(`capacity.py`) judges a Qwen4 row at FP8 through `qwen4_kv_dtype`, whatever the
request's default width.

## Layout

| File | Lines | What it owns |
|---|---|---|
| `calculator.py` | 1786 | `FitCalculator.check()`, the six memory terms, and every refusal string |
| `capacity.py` | 638 | the inverse question: what runs here, at which rung of the quantization ladder, at what context |
| `sizing.py` | 261 | the length and request count a plan gets when nobody named them, the three offered choices, and the sentence that says why |
| `kv.py` | 371 | KV cache sizing — `num_kv_heads`, sliding windows, MLA, uneven pipeline stages |
| `qwen4_cache.py` | — | Physical pages/states/rings and the verified single-rank FP8 recipe; preview/start reserve identical bytes and admission holds full-context slots |
| `stub.py` | 106 | the day-0 `FitPort` stub, still wired into the routes manifest |
| `catalog.py` | 70 | the four curated shapes, moved server-side out of the browser |
| `decode.py` | 243 | what a plan decodes at: bytes per token, the range, the ceiling per user, speculative k |
| `engine_room.py` | 181 | what vLLM takes beyond the files and the cache: padded experts, their setup, position tables, one attention kernel's workspace, room to unpack an IQ GGUF, a shared pool's host side |
| `speed.py` | 342 | how fast a model decodes, fitted to the models measured on each GPU |
| `offload.py` | 215 | weights and KV cache kept in host memory: what leaves the card, and whether the host has room |
| `proved.py` | 159 | the gate for an engine that loads only files launched here (ds4): the measured peak, never a formula |
| `charges.py` | 65 | `GateCharges`: everything charged beyond the shape, one object for the gate and every search |
| `constants.py` | 96 | tuning constants; `contracts/constants.py` wins where it defines one |
| `__init__.py` | 54 | the package's export surface, and the only import path other packages use |

## `calculator.py`

`FitCalculator.check(req, nodes, *, allocatable=None)` is the gate. It returns
a `FitResult` carrying a `Verdict`, the six-term `MemoryBreakdown`, headroom, a
`limiting_term`, a predicted decode rate, and the reason string. Callers branch
on `FitResult.ok`, never on `verdict is FITS`: `FITS_DEGRADED` means the model
loads and decodes below `DEGRADED_TPS_THRESHOLD` (10.0 tok/s), which is
sometimes exactly what somebody wants.

Five refusals exist and they are ordered. A plan wanting more ranks than the
supplied GPUs is refused first. Then an offload the machines' own memory cannot
hold (`offload.host_refusal`). Then weights that fit and whose loading peaks
past the budget (`load_peak`), which no context changes. Then negative headroom, diagnosed by
`_diagnose` into `weights`, `kv_cache` or `combined`. Then a context past the
model's own `native_window` — not a memory question at all, and the reason says
so: vLLM's config validation refuses to start regardless of how much GPU is
free, and a launch here died on `max_model_len (780800) is greater than ...
max_position_embeddings (40960.0)` thirty minutes into a readiness wait,
because nothing upstream of the runtime knew to say no first. That check runs
*after* headroom, because a model whose weights alone do not fit is refused for
that reason first — a smaller context would not fix it. `FITS_DEGRADED` follows,
then `FITS`; neither is a refusal, and `limiting_term` is `"bandwidth"` and
`"none"` on them.

The exported helpers are used outside the class: `memory_breakdown`,
`weight_bytes_per_rank`, `replicated_bytes_per_rank`, `activation_bytes`,
`comm_buffer_bytes`, `min_nodes_required` and `predict_decode_tps`.

**Every number in a reason string has been verified, never extrapolated.**
`max_context_that_fits` comes from `_largest_context`, a binary search on a
`CONTEXT_ROUNDING` grain that re-checks its own answer before returning it.
"Reduce concurrency to N sequences" comes from `_largest_max_seqs`, another
search. "Requantize to q4_k_m" comes from `_suggest_quant`, which has actually
priced that scheme against the remaining budget. "Spread it over 5 nodes" comes
from `min_nodes_required`, which searched every legal shard at every node count
up to `MAX_SEARCH_NODES`.

**`weight_bytes` beats the dtype formula whenever the resolver measured one.**
`weight_bytes_per_rank` takes `FitRequest.weight_bytes`, the resolver's
safetensors/GGUF on-disk total, in preference to `total_params *
bytes_per_param()`. Formulas miss padding, tied embeddings and packing
overhead; on GPT-OSS-120B that gap is close to 3 GiB, which is the difference
between fitting and not. `None` or non-positive falls back to the formula
unchanged, and the vision share is always priced from `vision_params *
bytes_per_param()` and subtracted out, floored at zero.

### Loading peaks above serving on a shared pool

Copying a safetensors file to the GPU makes CUDA give the process its own
pages of it, held until the file closes. On a machine whose GPU shares memory
with the OS (`DeviceClass.unified_memory`) that comes out of the same budget,
so a rank peaks at its weights and overhead **plus the largest file it reads**
(`load_peak`, `FitRequest.load_file_bytes`), before the KV cache exists.

- Measured on GB10, 2026-12-15, with the vLLM image. Reading a 4.64 GiB Olmo
  file took the process from 0.30 to 4.94 GiB of anonymous memory, and closing
  it gave all of it back.
- Gemma 4 31B (58.3 GiB of weights, one file of 46.4) was approved at
  95.1 GiB, used 105.7 while loading, and earlyoom killed it along with
  another service on the machine. `load_peak` gives 105.6.
- A GGUF is not charged: the same copy from a 3.99 GiB GGUF stayed file cache
  the kernel can take back. Neither is a discrete card, whose budget is VRAM.
- The gate, both searches, the node count and the capacity ladder all take it
  (`test_load_peak.py`, `test_fit_agreement.py`). A peak that fits is a
  warning beside the verdict. One that does not is refused ahead of the KV
  cache, because no context fixes it.
- Only vLLM was measured. SGLang is charged the same, unmeasured.

### The refusal strings are the product

`_weights_reason`, `_kv_reason` and `_combined_reason` are the last 190 lines of
the file and the reason it is worth its length. Three details in them are
load-bearing:

- **`_gib_vs` widens precision until two side-by-side figures differ.** "15.6
  GiB per rank against 15.6 GiB left" is a true sentence that appears to say a
  thing does not fit inside itself. It tries one decimal, then two, then gives
  up and prints both plainly — at which point they really are equal for every
  purpose a reader has, and the exact overage clause carries the difference.
- **`_nodes_phrase` never renders `-1` as a node count.** `min_nodes_required`
  returns `-1` to mean "a different machine or a smaller quantization, not more
  Sparks". Rendering that as "more than 64 nodes" named the single remedy the
  search had just ruled out. A machine with `addressable_memory <= 0` gets its
  own branch — "a machine with GPU memory; no number of these holds it" —
  keyed on the *addressable ceiling*, never on the live budget, because a GB10
  whose pool is momentarily full is a machine that plainly does have GPU
  memory.
- **`_reported_context` is the `None` sentinel.** `_largest_context` returns 0
  for "not even one rounding step of cache fits", which is not the same claim as
  "zero tokens of context fits". 0 must never cross the port boundary, on any
  refusal, whichever term the diagnosis names — a `combined` refusal where
  nothing fits is exactly as unhelpful a "try 0 tokens" as a `weights` one.

### Live memory is an optional kwarg that degrades

`_budget` decides the budget and its basis. Without `allocatable` it is the
static ceiling: `addressable_memory * guardrail`, what the hardware could ever
spend with nothing else running. With it, the budget is what the node can hand
out at this moment, and `FitResult.budget_basis` reads `"live"`.

A node absent from the mapping falls back to its own static ceiling and says so
in `warnings` — an unpolled node must not read as having no capacity, or a cold
coordinator refuses every launch. If the *binding* node is one that could not be
read, the basis stays `"static"` however many others were read. The binding node
is the one whose budget in force, less what the engine needs on that card, leaves
least to spare (`_tightest`, `_charged`). It need not be the smallest ceiling, the
smallest live figure or the smallest card: an sm90 card does without a workspace
its neighbour must hold.

`_budget_word` follows the basis into the prose: under a live budget the word
is "allocatable right now", not "usable", because it is not what the hardware
could spend — it is what was left at the moment we looked.

### Speculative decoding is charged into the existing terms

`FitRequest.speculative` is trailing and defaulted, and `None` — the ordinary
case — changes nothing at all. Set, `memory_breakdown` adds the draft's weights
to `weights` and the cache for its drafted positions to `kv_cache`, rather than
inventing terms of their own. That is the point: every refusal string,
`_largest_context`, `max_context_that_fits` and the headroom arithmetic then
work unchanged, instead of each having to learn about a second kind of memory.

The draft head is divided by tensor parallel and **not** multiplied by
`stage_fraction`. A runtime places it on one pipeline stage rather than
spreading it across them, so charging it a stage's share would under-budget
precisely the rank that holds it — and a warning says so, beside the
uneven-stages one that exists for the same reason.

`speculative_decode_tps_range` returns a floor and a ceiling and never a single
number:

    ceiling = base * (k + 1) / (1 + k * draft_ratio)   every draft accepted
    floor   = base         / (1 + k * draft_ratio)     none accepted

where `draft_ratio` is the draft's parameters over the model's active ones. The
draft's own bandwidth cost is subtracted from both ends, which makes the ceiling
tighter than a bare `(k+1)x` — and makes the **floor lower than the ordinary
rate**, which is the half of the trade a recommendation is tempted to leave out:
a method that drafts with real weights and gets nothing accepted is slower than
not speculating at all. ngram's `draft_ratio` is zero, so its floor is the
ordinary rate exactly.

`speculative_best_k` is the other half, and the one that narrows the range.
Given `accept_cumulative[i]` -- the fraction of draft rounds in which position
`i` was accepted, read off the engine by `derate/core/backend/models/bench/metrics_scrape.py` --

    E[accepted](k) = sum(accept_cumulative[:k])
    TPS(k)         = base * (1 + E[accepted](k)) / speculative_overhead(k, ratio)

The series is CUMULATIVE, not conditional: a draft is only checked at position 2
if position 1 was accepted first, which is what makes that a plain sum rather
than a chain of products, and means nothing assumes the positions are
independent. They are not.

`speculative_overhead` is shared with the range above rather than written twice,
and that is load-bearing: all-ones acceptance reproduces the ceiling *exactly*
and all-zeros the floor, so a measured point always lands inside the range the
screen already showed. `tests/unit/test_spec_measure.py` pins both ends,
because that invariant is the only thing tying the measured number to the
claim it narrows.

There is deliberately no assumed acceptance rate anywhere in that function.
Where a real workload lands between the two ends is a property of the workload,
derate does not measure it, and `speculative_reason` says so in the sentence it
hands the screen. An estimate there would be a throughput figure this project
cannot back, which is the one thing every number on these screens is supposed
not to be. `gateway/strength.py` keeps routing on `predicted_decode_tps`, the
base figure — routing on a ceiling would prefer a deployment for a speedup
nobody measured.

### Engine options that move the budget

`FitRequest.chunk_tokens` (from `max_num_batched_tokens`) replaces the
calculator's `ACTIVATION_CHUNK_TOKENS` when set, and
`FitRequest.extra_replicated_bytes` (the multimodal processor cache, per rank)
is added to `replicated` inside `memory_breakdown`, so `total`, the verdict and
`max_context_that_fits` stay one figure; the fit warns that it comes out of the
same pool on GB10. `language_model_only` and YaRN's `rope_factor` act upstream
in the gateway's `_plan_and_fit` (a shape without its vision tower; a window
stretched by the factor), so the calculator only ever sees their result.

### Offloading moves the charge to the host, it does not remove it

`offload.py` prices `cpu_offload_gb`, `cpu_offload_experts` and
`kv_offload_gb`. Before 2026-12-15 the flags only went through `extra_args`,
which the gate does not read: it charged every weight to the card and turned
down models offloading would let in. vLLM's flags are now refused as free text,
`--kv-transfer-config` (the same host tier underneath) and `--config` (a file of
flags nothing here reads) with them. SGLang's `--hicache-*` host cache is still
taken and still not counted.

- **Weights come off the card by what was asked, never more than can move.**
  vLLM moves whole parameters of the decoder layers until it passes the limit.
  Measured on a 3090 Ti: 6 GiB asked, 6.0 GiB freed (Olmo 3 7B, 18.12 to 12.11;
  the experts of gpt-oss-20b, 16.31 to 10.28).
- **What derate cannot see is charged to both sides.** `moved_weight_bytes`
  answers the least and the most that can leave: the card is relieved of the
  least, the host charged the most. One figure for both was safe for the card
  only: 9 GiB of experts asked was priced at 7 on the host, and a mixture whose
  other weights were over-priced read as moving nothing, with its full-card
  speed and no look at the host.
- **A quantization forced at launch moves nothing** (`quantized_online`):
  vLLM's offloader skips the weights it creates while quantizing, so the two
  together are refused and a refusal does not suggest it.
- **KV offload frees nothing on the card.** It is a second tier for evicted
  prefixes; the card's pool is the one the plan asked for. Measured: 8 GiB asked
  took 8.2 of the host, and an evicted 4,200-token prompt answered in 0.05 s
  instead of 0.49 (MiniCPM5 2B). vLLM maps it in `/dev/shm`, which is half
  the machine's memory less the kernel's `Shmem`, so a second launch sees what
  the first holds. Pinned weights count in `Shmem` too, which errs to refusing.
- **The host is checked too,** against live free memory less the CPU-node
  reserve and the engine's own processes (`HOST_PROCESSES`). Weights count
  double there (`HOST_PIN_FACTOR`): PyTorch pins in power-of-two blocks. A machine nobody
  has read is refused: there is no static figure to fall back on.
- **One shared memory is refused** (GB10, CPU): the bytes would not leave it.
  With no machine named, the planner leaves those out (`able`).
- **No decode rate is stated** for offloaded weights (`NO_SPEED`), and such a
  launch is never filed as the model's rate (`gateway/metrics.py`). Neither is an
  adopted container's: nobody read its flags.

### `bandwidth_ceiling_tps` is `predict_decode_tps` with more caches

`bandwidth_ceiling_tps(shape, bw, kv_read_bytes, users)` calls
`predict_decode_tps` with the per-sequence cache read multiplied by `users`, so
at one user it IS the Verdict card's number -- by construction, and pinned by a
test. `/api/plan/concurrency` answers with it. It is per user and
a ceiling: past a few users decode turns compute-bound, which nothing here
models.

## `capacity.py`

`largest_runnable(shapes, nodes, ...)` returns one `CapacityRow` per shape and
the largest that fits — `max` over `total_params`, the honest reading of
"largest model", since a row carries no active-parameter figure to break a tie
on. Each row records the context and `max_seqs` it was actually judged at, so a
derived-per-model context does not leave one number at the top of a report
describing rows it does not describe.

`_walk` climbs down the ladder: the native dtype first, then every scheme below
it in `QUANT_SUGGESTION_ORDER`, stopping at the first that is not `WONT_FIT`. It
runs a real `check()` at each rung rather than reusing `_suggest_quant`'s
weights-only estimate — that estimate holds every other term fixed, which is
right for a suggestion attached to a refusal and wrong for a verdict, because
KV, activations and comm buffers all move with the plan.

**A measured `weight_bytes` is valid only for the dtype it was measured at.**
`_rungs` attaches it to the native rung and `None` to every rung below, and the
row carries a warning saying the weights were priced from the formula. Pricing
q4_k_m weights from measured bf16 bytes would fabricate exactly the sort of
number `weight_bytes` was introduced to remove.

`probe_plan(node_ids, tensor_parallel)` and `_single_node_plan(node_ids)` are
placements *stated*, not searched for, with `measured_link_gbps` pinned at 0.0
so a capacity answer can never be mistaken for a planner result. Capacity means "what runs on these
machines as they stand"; "what could run if we replanned the cluster around it"
needs a target and a link measurement and belongs to `POST /api/plan`.

### One context per ladder, not one per rung

`ladder_context` picks the best-quality scheme that still leaves a workable
context and returns `(context, rung_dtype)` for the *whole* ladder. Per-rung
derivation looks like the obvious implementation and destroys the ladder two
ways, both observed:

- Walking down a quantization ladder, `max_context` returns the largest context
  that fits, so every rung fits by construction — bf16 at 512 tokens "fits" —
  the native dtype always wins, and a ladder that always recommends the native
  dtype has stopped answering the question it exists for.
- Judging a list of published variants, every row gets its own context and the
  column stops being comparable: "fits at 31744" beside "fits at 32256" is two
  answers to two questions printed as one table, and the headroom figures beside
  them cannot be read against each other at all.

Two clamps pull in opposite directions and both are load-bearing.
`MIN_USEFUL_CONTEXT` (4096) is the floor a rung must clear to be chosen;
without it the native dtype wins at 512 tokens. The model's own window is the
ceiling; without it a small model on a big machine is reported at a context its
runtime would refuse to start with, and `MAX_CONTEXT_SEARCH`'s 2,097,152 tokens
is not a window anybody asked for.

A rung that holds *nothing* is skipped on the raw figure, before either clamp.
`_clamp_context` maps 0 to `TARGET_CONTEXT`, or the model's window if that is
shorter — correct on the single-model
path, where the gate must be left to refuse in its own words, and wrong here,
where the loop exists precisely to fall further. Without the skip a 48 GiB bf16
rung refused for its weights alone handed a context nothing holds to a whole
ladder of 13 GiB variants, which were then refused, one and all, on KV cache.

### `context_for` probes the signature it is calling

`context_for(fit, shape, plan, nodes, ...)` is *the* rule for "what context did
we choose": `min(the model's own window, the largest context that fits)`, on the
`CONTEXT_ROUNDING` grain, never above what the gate verified. The planning path
and the capacity probe both call it rather than each keeping a copy, because two
implementations of that question are two answers to it on the same screen.
`held_back` is a smaller budget asked first; the full one is used only when that
leaves less than `MIN_USEFUL_CONTEXT`.

`fit` is a `FitPort`, not necessarily a `FitCalculator`, and `weight_bytes` and
`allocatable` are additive deviations from the frozen `max_context` signature in
`contracts/ports.py` — which declares five positional parameters and neither
keyword. So the arguments are passed by `inspect.signature` probe, not by
`try/except TypeError`, which would also swallow a genuine TypeError raised
inside the port. A port with no `max_context` at all returns
`_clamp_context(0, native_window)` — 64k or the model's own window, whichever is
shorter, where the resolver found one, `FALLBACK_CONTEXT` (8192) where it did not — rather than taking the
request down; `FALLBACK_CONTEXT` is the bare fallback only on the other path,
where the port raised and the exception was logged. The launch path refuses
separately and loudly when there is no fit gate, and that refusal is not this
function's to pre-empt.

## `sizing.py`

`Sizer` answers the two numbers an operator rarely names. Length comes first: up
to `TARGET_CONTEXT` (64k) tokens or the model's own window, then more requests, in
up to half (`DEFAULT_SHARE`) of the memory left after the first. Only a size
somebody picks uses the rest: a default that filled the machine gave a 0.6B model
42 of 45.7 GiB and left no room for a second one. It used to be the other way round, from a 4,096 floor, and a 262k-window model opened at 4,096 tokens and 8
requests, which cuts an agent off mid-task. The old rule is the "More requests"
choice.

`choices()` runs the same searches for each offered size, on the same budget and
charges, and merges the ones that come out equal. `why()` is the sentence
`/api/plan` sends as `size_reason`; the page shows it and writes none of its own.

On shared memory, a CPU node included, the search is given `SPARE_BYTES` (1 GiB)
less than is free, and `why()` says so. An engine that runs only at measured
sizes keeps none back: ds4's next size under 131,072 is 8,192.
The gate is not. Sized to the last byte, a plan was refused seconds later
because another program had taken 0.5 GiB. Where holding it back leaves no
useful size, the full budget is used.

Placement is still judged at `MIN_USEFUL_CONTEXT`, so a longer default never
spreads a model over more machines.

## `kv.py`

The one calculation everything else here leans on, and the one the field most
often gets wrong. Three rules, in order of how much damage getting them wrong
does:

1. **`num_kv_heads`, never `num_attention_heads`.** Llama 3.3 70B has 64 query
   heads over 8 KV heads; the mistake over-charges by exactly 8x.
2. **A sliding-window layer caches the window, not the context.**
   GPT-OSS-120B windows half its layers at 128 tokens. `cached_layer_tokens`
   sums per layer: full layers cache the context, windowed layers cache
   `min(window, context)`.
3. **MLA caches one compressed latent per layer per token**, not per-head K and
   V, so DeepSeek-V3 is an order of magnitude cheaper than its head count
   suggests. `per_layer_per_token_bytes` charges the latent *plus* the decoupled
   RoPE component: dropping that half under-counts DeepSeek-family caches by
   about 11 percent, in the OOM direction.

`kv_divisor` is where TP and PP sharding is kept honest rather than optimistic.
TP cannot shard past `num_kv_heads` — a runtime asked for TP=8 on a model with 4
KV heads replicates the heads instead of splitting them — and MLA has nothing to
split by head at all, so every TP rank holds the whole cache. `stage_fraction`
charges the *busiest* pipeline stage: 80 layers over 3 stages is 27/27/26, and
the node that OOMs is the one holding 27.

4. **Every layer is priced by what it keeps** when the shape carries a
   `cache_layout` (`resolver/cache_layout.py`): `full` the context, `window`
   the window, `state` a fixed size per sequence that no KV dtype shrinks,
   `none` nothing, all times `num_loops`. Llama 4's global layers, Nanbeige's
   second pass, Nemotron-H's Mamba state and Gemma 4's 4x512 global heads
   were all mispriced before it. A shape without one is priced as before.
   A windowed layer is charged what vLLM RESERVES for it, `window - 1` plus
   the tokens in flight (one prefill chunk for each of PP + 1 concurrent
   batches) rounded to a block, plus one block. Charged the window alone, Olmo
   3 7B was planned for 16 sequences and vLLM admitted 12.3; with it the charge
   is within 0.1% of two launches (Olmo 3 7B, gpt-oss-20b, 2026-12-15). The
   decode prediction still reads the window: that is what a step touches.
5. **A measurement beats the estimate.** `memory_breakdown` takes
   `measured_kv_seq_bytes` from a `KvRecord` of the same launch shape, and the
   context it was taken at. There it replaces the estimate; at a longer context
   it is a floor and at a shorter one a ceiling, because a sequence never holds
   less by growing. Ignored elsewhere, the gate refused its own default and
   advised dropping to a larger context. Where the engine needed more than the
   estimate, the estimate is raised by the same share at every other context,
   still within that floor or ceiling, and a warning says so (from 1% up):
   without that, a launch vLLM had refused for a short cache was
   approved again one step down. `GateCharges` carries it to the gate and to
   every search.
6. **Layers are stored in equal-sized groups**, and vLLM pads the short ones
   (`_group_size`). Most hybrids divide evenly and nothing changes. LFM3's 6
   full, 5 windowed and 13 convolution layers make groups of 5, so its 6 full
   layers are stored as 10: derate planned 16 sequences and vLLM admitted 9.7.
7. **A hybrid is reserved in whole pages** (`_hybrid_block`). vLLM keeps one
   pool of equal blocks, so a model with both attention and per-sequence state
   gets an attention block grown to the size of a state, and every state layer
   holds `STATE_BLOCKS` (3) of them plus one per drafted token. Nemotron 3
   Nano's 2 MB Mamba state makes the block 4,224 tokens instead of 16: priced
   as raw bytes at 17,408 tokens it was planned for 16 sequences and vLLM
   admitted 11.5. `HYBRID_BLOCK_ALIGN` and `STATE_BLOCKS` are vLLM 0.35's; 0.28
   takes slightly less, so the charge is up to 7% over there.
8. **No flag is the checkpoint's word on vLLM** (`effective_kv_dtype`). A
   ModelOpt checkpoint can declare an fp8 cache (`ModelShape.kv_cache_dtype`)
   and vLLM uses it unless `--kv-cache-dtype` names another. derate passes that
   flag for neither auto nor any two-byte name, its own default `fp16` among
   them, so all of those are charged at the declared width. `check()` and both searches resolve it through the
   request's `runtime`, and the verdict says so. On any other engine the
   request stands, the larger charge.
9. **Some models raise the prefill chunk** (`ModelShape.min_chunk_tokens`).
   Gemma 4's image tokens attend both ways, so vLLM grows the chunk to hold a
   whole video, 2,496 tokens, and every windowed layer reserves room for it.

With these, the charge is between 2% under and 7% over what vLLM reserved on
all 18 launches of the 2026-12-15 sweep, two builds and two kinds of GPU
(`test_the_charge_covers_what_vllm_reserved` holds 14 of them).

`kv_bytes_per_token` is the full-attention *rate* and `kv_cache_bytes` the real
total: multiplying the rate by the context is right for a dense model and
over-charges a windowed one by multiples, which is why every term in
`calculator.py` goes through the total.

`kv_elem_bytes` reads `"auto"` as the model's own dtype only when that dtype is
something a cache can be stored in; a model whose weights are mxfp4 still caches
in bf16 or fp8. An unrecognised dtype falls back to `KV_FALLBACK_DTYPE` (bf16),
over-estimating on purpose — the alternative is a gate that lets an OOM through.

## `stub.py`

`StubFit` is the day-0 `FitPort`: FITS below `STUB_LIMIT` (100 GiB), WONT_FIT
above, with arithmetic simple enough to be obviously wrong so nobody ships it by
accident. It is still reachable — `contracts/routes.py` composes it to enumerate
every route both apps answer without standing up a real calculator, and
`node.py`'s composition root sets `strict=True` on `GatewayDeps` precisely so a
stub can never backfill a real deployment silently.

It returns the same contract types the real calculator does, including two
branches it did not have to implement: it honours `allocatable` and reports
`budget_basis`, and it reports `max_context_that_fits=None` on a refusal rather
than 0. A stub that skips a branch leaves every consumer tested against it with
zero coverage of that branch.

## `catalog.py`

`CURATED_MODELS` is four frozen `CuratedModel` shapes — gpt-oss-120b,
Qwen3-30B-A3B, Llama-3.3-70B-Instruct, DeepSeek-V3 — each with a label, a detail
string and default context and concurrency, plus `catalog_payload()` for the
wire. It is not a registry of what is installed: it is a shortlist of shapes
worth asking about, and every one is resolved for real before any verdict is
taken.

It lived in `derate/core/frontend/src/api/catalog.ts`, which was fine while the picker was its
only consumer. The capacity answer needs the same list, and that answer has to
come from the fit gate rather than the browser, so the list moved here and the
UI fetches it from `GET /api/catalog`, which is `catalog_payload()` and nothing
else. `gateway/capacity_api.py` and `inventory/api.py` both import it.

## `speed.py`

How fast a model decodes, learned from models that were measured. A step costs
three things: its bytes over the bandwidth, a fixed time, and a fixed time per
expert block. The three rates belong to a GPU, so they are fitted per GPU from
every model measured on it (`MEASURED`, plus this cluster's `DecodeRecord`s),
and **no model or family is named**: what a model brings is its bytes per token
and its count of expert blocks, which every `ModelShape` has.

- **Why not one efficiency constant.** 55-75% of the bandwidth held for dense
  models on a GB10 and for nothing else: it promised gpt-oss-20b 78-106 tok/s
  (it did 43), Qwen3-Coder-Next 76-104 (35) and Nemotron-3-Nano 81-110 (55).
  Expert blocks cost about 0.4 ms each there and under 0.1 ms on a 3090 Ti,
  however few bytes they hold.
- **The width of the range is how wrong the fit has been.** Each model is
  predicted from a fit that leaves it out, and the range spans the misses,
  widened when few models were measured and by the 5% two runs of one model
  differ. Do not narrow it by hand, and do not promise it narrows: Apertus and
  Nemotron 3 Super each widened it.
- **A measurement of this very model wins**, at the same weight bytes, under the
  same engine build on the same GPU, unsplit: the record nearest the context
  asked about. One repository serves several quantizations, and a split launch
  is not what one GPU measured.
- **A GPU or engine with too few measurements is given the span of the others**,
  and `decode_basis` says so. It is rendered verbatim beside the range.

`FitCalculator(speed_samples=...)` is handed the function that reads the
records (`node.py`), so the plan, the ladder and the users curve all start from
the same ones and this package does no file I/O.

## `constants.py`

Two names are read through `getattr(_k, NAME, default)` against
`contracts/constants.py`, which defines neither today, so both run on the local
default: `ACTIVATION_CHUNK_TOKENS` (2048) and `CONTEXT_ROUNDING` (512, because
page sizes are powers of two and a suggestion of 18944 is easier to act on than
18991). Contracts win the moment they define one, without an edit here.

**An expert model holds more than its files** (`engine_room.py`), and is charged for
it in `outside_pool_bytes`, by the gate and by every search. Two parts:

- **Padding**, worked out per rank. vLLM rounds each expert up to its kernel's
  tile (`EXPERT_TILE`): gpt-oss's 2880 x 2880 becomes 2944 x 3072, 9% more.
  That is 5.1 GiB on gpt-oss-120b, where the weights grew by 5.4, and nothing on
  a model whose sizes are already multiples of the tile.
- **Setup** (`EXPERT_SETUP_*`), the worst measured per kind of machine: 1.5 GiB
  on a discrete card, 4.5 on a GB10, whose first launch also runs a kernel
  autotune.

Both came from launches that held more than they were charged (2026-12-15).
gpt-oss-20b died allocating its cache on a 3090 Ti it had been planned to fill,
and gpt-oss-120b served at 72.9 GiB against 70.9. Dense models held at most
0.04 GiB over, and pay no setup. `test_engine_room.py` has a row per launch.

**Three charges a dense model does pay** (2026-12-15, Gemma 4 31B on a 3090 Ti). At
IQ4_XS it was approved at 18,944 tokens with 23 MiB to spare, and died on its first
long prompt:

- **Position tables** (`position_bytes`, sized by `resolver/rotary.py`): vLLM keeps
  a row for every position of the model's own window, whatever context is served.
  0.375 GiB here, 2.5 for Llama 4 Scout. An expert model on a GB10 is not charged:
  Scout set that setup with its tables in it.
- **The prefill step** (`prefill_chunk`) scales two of these charges. A launch that does
  not state `max_num_batched_tokens` gets vLLM's own default for the card: 2,048
  tokens, 8,192 from 70 GiB, 16,384 from 160 GiB; a GB10 and an A100 stay at 2,048.
  vLLM picks one step for the whole deployment, so every rank is charged the largest
  any of its cards would give.
- **The attention workspace** (`workspace_bytes`): 394 MiB that FlashInfer keeps,
  charged only where vLLM 0.35.0 runs on it: an sm10x card, a quantized cache, or a
  model whose image tokens attend both ways. sm90 needs it for neither of the last two,
  Gemma 4 never gets it (its layers' heads differ in width, and vLLM forces Triton),
  and an expert model's setup already has room for it.
- **Unpacking an IQ GGUF** (`unpack_bytes`): vllm-gguf-plugin has no batch kernel for
  those formats, so a prompt of more than 8 tokens expands a layer's gate and up matrices to 16 bits,
  441 MiB here. The Q formats have one. The file's own label decides, so IQ tensors
  inside a file labelled Q are not seen.

Reading a chunk of prompt is charged on the feed-forward width
(`calculator.activation_bytes`). On the hidden width alone Gemma 3 27B was charged
252 MiB for the 359 it used; with the workspace uncharged too, a plan of 4,096
tokens x 2 filled the 3090 and died on its first full prompts. Both were found by
building models from their configs with `--load-format dummy`: no download, and
PyTorch's snapshot names the line that holds each block. One image needs less than a
chunk of prompt does; eight 896-pixel ones in one step need 0.4 GiB more than is
charged (Gemma 3).

**On a GB10 serving takes memory the GPU does not count** (`HOST_SHARE_UNIFIED`,
5 GiB). `nvidia-smi` reports what the engine allocated; vLLM's processes (3.0 GiB)
and the driver (1.9) come out of the same pool. At rest, gpt-oss-120b held 72.9
GiB and cost the machine 77.8, Qwen3-Coder-Next 51.3 and 56.1. The smallest share
seen was MiniCPM5's 3.5, so a small model is charged a little more than it takes. The reserve does
not cover it: a Spark keeps 10 GiB back and earlyoom acts at 6, so a plan to the
last byte was 1 GiB past the kill line. vLLM only, because nothing else was
measured, and never on a discrete card, whose budget is its VRAM.

**A loading spike on a GB10 is not a charge.** While it repacks, gpt-oss-120b
took the machine 12 GiB past what it ended up using. That is scratch vLLM
keeps until less than 20% of the machine is free
(`release_device_memory_under_pressure`) and then gives back, so it stops near
24 GiB available on a Spark, whatever the model.

`MAX_CONTEXT_SEARCH` (2^21), `MAX_SEARCH_NODES` (64), `KV_ELEM_BYTES`,
`KV_FALLBACK_DTYPE` and `QUANT_SUGGESTION_ORDER` are local outright.

`KV_ELEM_BYTES` is deliberately not `BYTES_PER_PARAM`: sub-byte weight
quantization schemes do not apply to the cache, and runtimes cache in fp8 at the
smallest. `QUANT_SUGGESTION_ORDER` is the twelve schemes this package is willing
to suggest, best quality first, and it is also the default ladder
`largest_runnable` walks.

## `__init__.py`

The import path. `FitCalculator` and `StubFit`, the seven calculator helpers,
and the seven `kv` functions, all re-exported and all in `__all__`. The planner's
`default_fit_helpers()` checks `hasattr(_fit, "min_nodes_required")` and
`hasattr(_fit, "kv_bytes_per_token")` on this module by name, so removing either
from `__all__` is not a refactor — it silently swaps the planner onto its own
fallback arithmetic.

## The seam with the gateway and the planner

`gateway/internal_api.py` (the `Sizer`) and `gateway/capacity_api.py` are the
only modules in `derate/core/backend/` that import this package at module scope.
Every other consumer imports lazily inside the function that needs it, so a worker process
never pulls the package in.

- **`node.py`** builds the one real `FitCalculator()` in `build_gateway_deps`
  and hands it to `GatewayDeps.fit`. It deliberately does *not* pass it to the
  `Planner`: the planner's `fit` argument is its own `FitHelpers` protocol
  (`min_nodes_required` / `kv_bytes_per_token`), which `FitCalculator` does not
  implement, and `Planner()` with no argument resolves to this package's
  module-level helpers instead.
- **`gateway/livefit.py`** is the live-memory seam. It calls the gate twice —
  once on the static ceiling, once on `allocatable` — and puts both verdicts on
  the wire so the backend, not the UI, decides which governs. It probes
  `check` for the keyword first, and a port that predates it degrades to the
  static verdict with an `unavailable_reason` rather than a fabricated number.
- **`gateway/capacity_api.py`** is the biggest consumer: `largest_runnable`,
  `ladder_context`, `probe_plan`, `_single_node_plan`, `CURATED_MODELS` and
  `QUANT_SUGGESTION_ORDER`.
- **`planner/place.py`** asks `FitCalculator.check` about every shape it tries,
  smallest first, with the same `GateCharges` (`fit/charges.py`) the gate gets.
- **`inventory/api.py`** takes `CURATED_MODELS` only.
- **`contracts/routes.py`** takes `StubFit` to enumerate routes.

```python
from backend.models.fit import FitCalculator

result = FitCalculator().check(req, nodes, allocatable=budgets)
if not result.ok:                 # .ok is FITS and FITS_DEGRADED; this is WONT_FIT
    refuse(result.reason)         # rendered verbatim, never summarised
```

`contracts/derived.py` records one crossing in the other direction:
`backend.models.fit.calculator:_gib` is a declared copy of
`backend.core.humanize:binary_bytes`, and `tests/unit/test_single_source.py` fails
if the two stop matching. The formatter left this package because the gateway's
download strings need the same ladder.

## Things that look like details and are not

**`gpu_memory_utilization` is not set here, but it is derived from what this
package returns.** `deploy/utilization.py` takes `needed_bytes` — in its own
words, "the fit gate's own per-node total" — and turns it into the share of the
device the runtime is told to claim. A wrong term here does not merely
mis-report; it sizes the launch.

**`_candidate_shards` searches pipeline degrees as well as tensor degrees.**
Tensor parallel cannot shard the cache past `num_kv_heads`, so on a model with 8
KV heads a pure TP split stops helping at TP=8 no matter how many nodes are
added; pipeline parallel keeps shedding cache by layer past that point.
Searching only TP reports "impossible" for configurations a pipeline split holds
comfortably. The same function refuses any TP degree that does not divide both
head counts, mirroring `planner/legality.py::valid_tp_degrees`, because such a
degree fails at model load and is therefore never a legal shard here either.

**`predict_decode_tps` reads *active* parameters, not total.** GPT-OSS-120B
moves 2.7 GB per token off 5.1B active params; a dense 70B moves 140 GB. That is
an order of magnitude of decode speed on identical hardware and the most useful
thing this package can say before somebody waits five minutes for a load. It is
also what makes `FITS_DEGRADED` a distinct verdict rather than a warning:
"adding nodes will not fix this" is in that reason string because it is true.

**`comm_buffer_bytes` charges expert parallel separately.** `EP_EXTRA_BUFFER_BYTES`
(2 GiB) on top of `COMM_BUFFER_BYTES` (1.5 GiB). Expert parallel is the term
other planners forget, and forgetting it produces a configuration that passes a
fit check and then OOMs on the first batch.

**The logits buffer is charged per emitted token, not per context token.**
One per sequence in flight. It still dominates on a large vocabulary:
GPT-OSS's 201k vocab is 12.9 MB per emitted token in fp32.

**The refusal string is rendered exactly as sent.** `derate/core/frontend/src/components/Verbatim.tsx`
uses `white-space: pre-wrap` and never truncates, reflows, sentence-cases or
paraphrases. Shortening a reason here does not make the UI tidier; it deletes the
sentence that says what to change.

## Failure behaviour

- **No nodes at all.** `_participating` raises `ValueError("fit check needs at
  least one NodeProfile")`. This is the one place the package raises rather than
  refusing — there is no budget to refuse against.
- **The plan names nodes with no profile supplied.** Budget against the rest and
  warn. If *no* profile matched, budget against every node supplied and warn.
- **No live reading for a node.** Fall back to that node's static ceiling and
  warn. Never refuse for want of a live number.
- **Unknown KV dtype.** Charge `KV_FALLBACK_DTYPE` (bf16) and warn, naming the
  byte count. Over-estimating is the safe direction.
- **Nodes that are not identical.** Budget against the one with least to spare and name it.
  More than one GPU on a node warns that the budget is per rank and assumes one
  rank per GPU with the full addressable pool each.
- **PP exceeds the layer count, or does not divide it.** Warn, and budget
  against the busiest stage.
- **A `check()` that throws inside `capacity._walk`.** Logged with
  `log.exception` and turned into an `error` row reading "The fit gate could not
  be run for this model." One model's failure never takes the capacity table
  down.
- **`max_context` throws inside `ladder_context` or `context_for`.** Logged, and
  the rung is skipped or the context degrades to `FALLBACK_CONTEXT`. Never 0,
  which would be a refusal dressed as a choice.
- **No rung clears `MIN_USEFUL_CONTEXT`.** The best-quality rung that held any
  context at all is returned anyway — a cramped answer beats refusing to
  answer. Only when no rung holds even one page does `ladder_context` return
  `(CONTEXT_ROUNDING, None)`, which lets the following walk produce the gate's
  own refusal, naming the term and the overflow, rather than a sentence
  invented in that function.

`tests/unit/test_fit.py` (57 tests) and `tests/unit/test_live_memory.py` (34 tests) gate
all of it.

## Deliberately not built

**A planner.** `min_nodes_required` answers a memory question only — the fewest
nodes of this kind that hold the model under the most memory-efficient shard
available at each size. Whether that shard is a *good* plan at the measured link
bandwidth is `derate/core/backend/models/planner/`'s call, and the synthetic
`ParallelismPlan`s this package builds for its searches carry
`measured_link_gbps=0.0` so they cannot be mistaken for one.

**An override.** There is no flag that turns a `WONT_FIT` into a launch. The
degraded verdict is the only "yes, anyway" the contract has, and it exists for
the case where the model genuinely loads.

**A second copy of the context rule.** `context_for` exists because the planning
path and the capacity probe had begun to grow one each, and two implementations
of "what context did we choose" is two answers to the question every verdict on
screen is taken at.

## Rules that used to live in `CLAUDE.md`

Each paragraph here was a rule in the root `CLAUDE.md` until 2026-12-08. It was moved,
word for word, because it only matters while you are editing this package.
Dates and measurements in it are from when it was written.

**Planner and fit strings are the product.** They render through `Verbatim`,
exactly as received: never truncated, re-cased or summarised. A refusal names
what to change, and rewriting it destroys the thing that made it useful.

**Every tok/s the fit gate reports is PER SEQUENCE, and must say so.**
`calculator.py` computes `kv_read` at one sequence deliberately, whatever
`req.max_concurrent_seqs` says -- `predict_decode_tps` is a single-stream,
bandwidth-bound model and the cache it is handed has to match. Unlabelled, the
concurrency control moved the memory bars and left the rates alone, so a plan
sized for 16 still advertised a 6x speculative ceiling. Do not "fix" that by
passing the concurrency in: that yields a slower per-sequence number, not an
aggregate, and an aggregate needs a compute model this project does not have.
`_speculative_range` states the scope and, above one sequence, says
speculation pays most where the batch is small enough for decode to be
bandwidth-bound and that derate has not measured where that stops.

**Speculative decoding is priced, and its throughput is not claimed.** The fit
gate charges the draft's weights and its drafted positions into the existing
`weights`/`kv_cache` terms, so every refusal string and the context search work
unchanged. What is reported is a floor and a ceiling -- and the floor is BELOW
the ordinary rate whenever the draft has weights, because nothing accepted means
the draft head was read for nothing. There is no assumed acceptance rate
anywhere; derate does not measure one, and the sentence on screen says so. Do
not add a constant to turn that range into a number. DSpark is detected from
`dspark_*` and deliberately refused rather than estimated: nothing here has
derived what that module weighs, and the gate does not launch what it cannot
budget.

**The users curve is a bandwidth ceiling, and `users=1` equals the card's
number.** `fit/decode.py::bandwidth_ceiling_tps` is `predict_decode_tps`
called with the per-sequence cache read times `users` -- not a parallel
formula -- so at one user it is the Verdict card's tok/s exactly, and a test
pins that. The wall is the KV budget over one sequence's cache, and for a shape
with a `cache_layout`, whose layers reserve more than a step reads, the gate's
own `max_seqs`. Past a few
users decode is compute-bound and nothing here models that, which is why the
response carries its own `caveat` and the chart is labelled an estimate. Do not
multiply the ceiling into an aggregate throughput claim beyond the wall.

**A CPU node's budget is a MEASUREMENT or it is nothing.** `addressable_memory`
still means "bytes reachable by the GPU" and is still 0 on a Pi; the `llamacpp`
runtime spends host RAM instead, and `telemetry.allocatable_bytes` grows a
`DeviceClass.CPU` branch returning MemAvailable less `config.cpu_host_reserve`
(a floor-and-fraction, because 8 GiB is ~6% of a Spark's pool and the whole of
a small Pi's). The consequence is the one rule in this project that runs
backwards: **"live memory degrades to static" does not apply here**, because
the static ceiling for a machine with no GPU is 0 and always will be. There is
nothing to degrade to, so an unsampled CPU node REFUSES and says the
measurement is missing. Degrading would mean fabricating.
