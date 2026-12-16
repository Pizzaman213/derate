# bench/

Measured records and what produces them: `measurements`, `engine_records`,
`metrics_scrape`, `kv_scrape`, `head_scan`, `computeprobe`, and the prompt sets in `bench_data/`.

`kv_scrape` reads what vLLM says about the KV pool derate handed it ("GPU KV
cache size: N tokens, Maximum concurrency for C tokens per request: Xx", or the
"KV cache is needed" refusal). `deploy/manager.py::_note_kv` turns that into a
`engine_records.KvRecord`: one sequence's bytes per rank, keyed by model, engine
and version, GPU, KV dtype, context, split, and what `kv_scrape.launch_key` reads
off the cards and the options: the prefill chunk the engine takes there, prefix
caching, and whether images were left out. Without the GPU a GB10's 7.0 GiB was
charged on an H100 that needs 11.5; a record from before it was kept matches nothing.
`/api/plan` charges a matching record in place of the estimate at that context,
and says so. At another context the estimate is raised by the share it fell short
by there, and bounded by the measurement; any other key differing MISSES. A line is read only where it names the context that was
launched, and only where a sequence comes to between 0.45 and eight times
derate's own arithmetic (`kv_scrape.believable`, checked again on reading): a log
also carries text the model's repository chose. It is never compared with what the
last launch was charged, which a record may have set: each could be 0.45 of
the one before. A launch that drafts is not recorded, nor
one with `extra_args` or a custom command: those can size the pool, and dividing
derate's intended pool by that engine's count filed a 1.3 GiB sequence as 30 MiB.
The KV dtype in the key is `kv_scrape.kv_key`, the value the launcher renders
as `--kv-cache-dtype` ("auto" for none): the plan carries the gateway's default
"fp16" and the stored deployment None, and keyed on those the first record on
the bed never matched the plan after it.

## Rules that used to live in `CLAUDE.md`

Each paragraph here was a rule in the root `CLAUDE.md` until 2026-12-08. It was moved,
word for word, because it only matters while you are editing this package.
Dates and measurements in it are from when it was written.

**The scan is written down, which is what lets the checkbox recommend
anything.** A cold scan is a dozen hub searches plus a resolve per candidate --
39 for Qwen3-30B-A3B -- so as long as it was recomputed per view it had to hide
behind a button, and a button is not a recommendation. `head_scan.save_scan`
puts it under `data_dir()/scans/heads`, and the key is the model **and the
image version**: whether a head is loadable at all comes from the image's own
speculator registry, so a different image is a different answer and must MISS
rather than approximate. What is stored is priced facts and never the ceiling
-- the ceiling is arithmetic against the *serving* node's bandwidth, so a
stored one would be a number the next node invalidates.

**ngram wins the ceiling ranking by construction, and must never be the
auto-pick.** `draft_ratio` is the draft's parameters over the target's active
ones, so a draft that reads no weights has ratio 0, `speculative_overhead(k, 0)`
is exactly 1.0, and the ceiling is `base * (k + 1)` -- above ANY head with
weights, at every k, for every model. Measured on the real thing: ngram scores
11.0x for Qwen3-30B-A3B against the best EAGLE3 head's 6.9x, and on
`deepseek-ai/DeepSeek-V3` it claims 11.0x against the checkpoint's OWN MTP
module at 1.5x -- a trained mechanism the checkpoint ships, out-ranked by
arithmetic that describes no mechanism at all. So
`head_scan.recommend` drops weightless options and `WEIGHTLESS_NOTE` says why
on screen; ngram stays in the picker and stays in the ranking table, because it
is free and on repetitive input it is genuinely right. Test
`draft_params == 0`, never falsy -- `None` there means the cost was NOT derived
(checkpoint DSpark) and is a different thing entirely.

**A decode rate is recorded only from a request that ran alone.** The metrics hub
keeps each engine's counters from when it was last idle, and files the window
between two idle readings when exactly one request finished in it and none was
aborted (`gateway/metrics.py::_remember_decode`), while nothing else derate runs
on that machine worked (`_alone`). Fixed windows cut requests at
both edges and filed one model at 97 and 220 tok/s. A launch on an image whose
version nobody probed (a worker of another GPU generation) is not filed at all:
it used to be filed, KV records too, under the coordinator's version.

**Acceptance is measured, not assumed, and the range stays.**
`python3 -m tests.spec_sweep` launches, drives three prompt sets from
`derate/core/backend/models/bench/bench_data/`, and reads vLLM's own `vllm:spec_decode_*` counters through
`derate/core/backend/models/bench/metrics_scrape.py`. The image exports
`num_accepted_tokens_per_pos`, which is CUMULATIVE acceptance per draft
position (vLLM's own dashboard divides it by `num_drafts`) -- so one launch at
k=10 answers for every k below it and `speculative_best_k` solves the curve
without relaunching. A record lands in `data_dir()/measurements/spec/`, keyed by
workload, GPU, bandwidth and image version, and a mismatch on any of those
MISSES rather than approximating. The card cites a matching record beside the
floor/ceiling range and never in place of it: the range is still what is true
for a workload nobody measured. The two ends and the measured point are the
same arithmetic -- all-accept reproduces the ceiling exactly, none-accept the
floor -- and `test_spec_measure.py` pins that, because it is the only thing
tying the new number to the old claim.
