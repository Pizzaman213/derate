---
name: derate-add-engine
description: Use when adding an inference engine to derate (a new entry in Drate_infrince/engines/), judging whether an engine can be added, adding a model or a newer commit to ds4 (DwarfStar 4), or when tests/unit/test_engine_requirements.py fails. Holds what an engine must do, what the planner needs from it, and the order to prove it in.
---

# Adding an inference engine

**The goal.** The operator sees one more engine in the list, and everything
derate says about it is true: which models it loads, which machines it runs
on, how much memory it takes. An engine derate cannot describe truthfully is
not added, however fast it is.

Two READMEs hold the rules, and this file does not repeat them:

- `Drate_infrince/README.md`, "Adding an engine": what an engine must do, and
  what happens when it does not.
- `planner/README.md`, "What the planner needs from an engine".

`tests/unit/test_engine_requirements.py` holds every entry in `ENGINES` to the
part of both that can be read off the code.

## 1. Run it by hand first

Write no derate code until the engine has served one model on the machine it is
for. Use its own binary or image, a port in 18xxx, and a model that leaves at
least 10 GiB free: spark-26af kills processes near 5% free, and they may be
somebody else's. Write down, with the version and the date:

| Question | How to answer it |
|---|---|
| When does it open its port? | Poll the port from the moment it starts. If it opens before the model is loaded, find a route that says loaded. |
| Does a failed start exit? | A missing file, a file that is not a model, a model it does not support, an unknown flag. Each must exit non-zero by itself. |
| What does it print? | The real lines for loading, ready and dying. They become `MARKERS`. |
| How much memory does it take? | `MemAvailable` once a second, at two contexts and at one and two sessions, **with every session's window full**. Run one case twice. Write down the process's own memory too (`nvidia-smi` plus RSS): `MemAvailable` moves by 1-2 GiB with everything else on the machine. |
| Does it take whatever is free? | Look for caches sized from free memory, and turn them off or cap them. ds4 took 8 GiB for one that made replies no faster. |
| What happens to one user while another sends a long prompt? | Two sessions at once, and the health path polled throughout. |
| What does chat answer? | Streaming, `stream_options.include_usage`, a tool call, a model name it has never heard of. |
| Does it need a login? | Send a request with no key. |
| Which models does it load? | Its own registry or list, never a README's "supports". |

**Stop here** and tell the operator if memory differs between two identical
runs, or a failed start hangs. Neither can be fixed on derate's side.

## 2. The image

One image per kind of machine, pinned by digest or by commit, in
`engines/<name>/releases.json`. A row claims only what it was built for and
launched on. When there is no upstream image, write `docker/<name>.Dockerfile`
and say in it that the tag is local: then the pin is the commit in the
Dockerfile, and `--version` has to print it. Pushing an image is
outward-facing: ask.

The image must answer the pin check: `version_probe` (a Python line), or
`<binary> --version` printing `version: X`.

## 3. The engine module

`engines/<name>/`: `__init__.py` (`SPEC`, `MARKERS`), `command.py` (`argv`,
`env`, `RENDERED_FLAGS`), `releases.json`. Then one line in `ENGINES`. The
order there is the order engines are tried when the operator names none, so a
new engine goes **last** unless a measurement says otherwise.

A flag the engine lacks is `None` in the spec, with the reason beside it. Then
`flags.py` refuses the request. A knob is never dropped.

Then `functions.py`, the engine's answer for every name in
`engines/functions.py::REQUIRED` and for each setting of its own. Read the
engine's whole `--help`: a setting nobody answered for is how ds4 shipped with
drafting that never ran (only ds4's is compared with its list, by `ds4_models
--check`; for another engine the reading is on you). Set it as `functions=FUNCTIONS`
in the `SPEC`. Write `works` only for what step 5 will show working. `choices` are
for an engine with measured models (`proved`): the gate charges what each added.

## 4. Everywhere else that names an engine

Work down this table, then cross-check with `grep -rln llamacpp derate tests`
(most of what it finds is comments):

| Place | What goes wrong without it |
|---|---|
| `resolver/support.py::RUNTIMES` | the engine loads nothing, or claims a model it cannot load |
| `fit/` charges (`engine_room.py`) | vLLM's overheads are charged, or none are |
| `tests/Drate_infrince_data/function_cases.py::RUNS` | nothing looks for what it can do, and a test fails |
| `deploy/adopt.py` | after a restart its container is read as another engine's |
| `flags.py::sharding_refusal` | the refusal describes the wrong engine |
| `core/envspec.py`, then regenerate the contracts (CLAUDE.md, "Commands") | `DERATE_<NAME>_IMAGE` is undeclared and a test fails |
| `gateway/capacity_api.py` (labels) | the screen shows the raw id |
| `frontend/src/state/runtime.ts`, `tabs/models/query.ts`, `ollamaTarget.ts`, `quantPicks.ts`, `AdvancedTab.tsx` | the engine cannot be picked, a URL naming it is dropped, or it is offered files and splits it refuses |
| `.omp/design/logos/` | no logo: add it to the pack first |
| `tests/Drate_infrince_data/` (`cases.py`, `live_cases.py`, `engine_logs/`) | the harness never checks it |
| `test_engine_pins.py`, `test_engines_api.py`, `test_hub_stats_and_runtimes.py`, `test_Drate_infrince.py` | they list the engines by hand, and fail |
| the Layout tables in `docker/`, `tests/`, `tests/unit/` and `Drate_infrince/` READMEs | `python3 -m tests.doc_sweep` names the files nobody described |

## 5. Prove it

1. `python3 -m pytest -q tests/unit/test_engine_requirements.py tests/unit/test_engine_registry.py tests/unit/test_place.py`
2. `python3 -m tests.Drate_infrince --regenerate`, then read the diff: only the
   new engine's rows may move.
3. On a bed (skill `derate-testbed`), launch through derate with the engine
   named. READY, a streamed chat, a tool call, a 401 without the key, and the
   memory trough at or under what the gate charged.
4. `python3 -m tests.Drate_infrince --live --functions --record --engine <name>
   --origin <the bed>` launches it and looks for each function's *effect*: a reply that fits the
   schema, a picture's colour named, a faster answer with drafting on. Add the
   engine's launches to `RUNS` in `tests/Drate_infrince_data/function_cases.py`, and
   a check there for a function that has none. It writes `proofs.json`, and the requirements test fails without it.
5. Launch a model another engine already serves, naming none. It must land
   where it did before.
6. Ask for what it cannot do: an unsupported model, a machine with no image, a
   split, too large a context. Each refusal says what to change.
7. A picture of the engine list and of one refusal.

## ds4 (DwarfStar 4)

ds4 loads only GGUF files made for it, has no releases, and says it may drop
models. So its list is data, and every row is a launch somebody ran:
`engines/ds4/models.json`.

**Adding a model.** `python3 -m tests.ds4_models --prove <target>`, where
`<target>` is ds4's own name for it (`ds4f-q2`). It launches the model, fills
the window, and writes the row. No row, no launch. A model too big for memory
needs `--args='--ssd-streaming --ssd-streaming-cache-experts <N>GB'`: the row
keeps the flags, every launch repeats them, and the cache has to be a fixed
size, because left to itself it takes whatever is free that day.
Prove two users with a long prompt in flight as well, and put what the other
user's answer slowed to in the row's `others_tps`: without it nothing is said.

**Measuring a function on a model.** `--prove <target> --users 1` first, then
`--prove <target> --function <id>`, with `--file REPO FILE COMMIT` where it
downloads one. It launches with each choice and writes the memory it added and
the speeds. `--together ID=CHOICE ...` launches them all at once, and where
that takes more than the sum it raises the charge of the one that takes most.
The speeds cover reading a long prompt too: exact math left ds4's answers as fast
and made some prompts take several times as long to read.
Measure drafting beside each other function too: exact math stops DeepSeek's with
no error, only the speed of an ordinary launch. `DS4_DSPARK_SPEC_LOG=1` in the
container logs each draft, so no `proposed=` line means it stopped. Such a pair
gets `not_with` in its row, by hand, and derate refuses it. What a model cannot do gets a
`why_not` in its row: the words the operator reads beside the greyed-out control.

**Moving ds4 to a newer commit.**

1. Bump `DS4_REF` in `docker/ds4.Dockerfile` and build it on the Spark. If
   `git apply` fails, upstream moved the code `ds4-server.patch` changes:
   re-make the patch (the key check, `/health`, `--version`,
   `--served-model-name`).
2. `python3 -m tests.ds4_models --check` names the models upstream added,
   changed or removed, and every `--help` setting `engines/ds4/functions.py` does
   not answer for.
3. Prove every row again, its functions too, and run the live function check. A measurement belongs to the commit it was taken on:
   `--prove` writes that commit into the row, and `test_ds4.py` and `--check`
   both fail while any row is from another one.
