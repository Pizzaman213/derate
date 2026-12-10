# bench/

Measured records and what produces them: `measurements`, `metrics_scrape`,
`head_scan`, `computeprobe`, and the prompt sets in `bench_data/`.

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
