# derate — working notes for Claude Code

## What derate is for

Read this first. Every rule below serves it, and it decides the cases no rule
names yet. Reviewer agents are handed this section verbatim.

**Goal: one place to manage everything your agents need.** derate runs the
models (on your own machines, and through remote providers), puts all of them
behind one OpenAI-compatible endpoint, runs the apps that call that endpoint
(`derate/apps/`: Hermes, Open WebUI) with keys of their own, and tracks keys,
limits and usage. An agent is pointed at derate once and never recoded.

**Who it serves: any device that can run an inference engine** -- vLLM,
SGLang, llama.cpp, derate's own tts runtime -- from a DGX Spark cluster to a
Jetson, an x86 GPU box or a CPU-only Pi. The Spark is where derate started,
not its boundary: code that only works on one kind of machine is a gap to
close, unless it refuses on the others and says why. The operator wants
their agents served and does not want to become an inference engineer.

**The one value: everything derate shows is true.** A number is measured, or
it is labelled as an estimate with its range. A verdict is the arithmetic. A
refusal names what to change. Most rules in this file and the package READMEs
are this value plus the failure that taught it.

**When goals conflict, in this order:**
1. Never approve a launch that will fail, and never show a claim that is not
   true (refuse > guess, miss > approximate, skip != pass).
2. The operator and their agents get a working setup with the fewest
   decisions: defaults derived from measurements, not constants.
3. Served speed, measured.
4. Code that stays small and readable.

**Non-goals:** derate does not run inference itself (the engines do), model
compute-bound throughput, assume acceptance rates or latencies, or add a knob
the engine ignores.

**Done means proved on the real path:** a launch on the testbed, a screenshot
opened, `--strict` green. "Typecheck passed" is not done.

## How this file works

This file holds only what applies to the whole repo. **Each package's own rules
are at the end of its README** (`## Rules that used to live in CLAUDE.md`).
Read that README before you change the package. Every rule there was written
after something broke, and skipping it means breaking it again.

- **Contracts:** `docs/CONTRACTS.md` is generated from the code, and a test
  fails when it goes stale. Look a contract up there.
- **Charts:** read `.omp/charts/RULES.md` before building or changing one,
  check `recommend()` in the chart pack first, and run
  `cd .omp/charts && npm run charts:check` after any change.
- **Reasoning:** there is no architecture journal. `README.md` is the pitch,
  `docs/CONTRACTS.md` the facts and git history the reasoning.

## Commands

```bash
python3 -m pytest -q -m "not slow"     # from the repo root. ~2 min, ~1300 tests.
cd derate/core/frontend && npm run typecheck             # tsc -b
cd derate/core/frontend && npm run build                 # tsc -b && vite build -> derate/core/frontend/dist
cd derate/core/frontend && npm run check                 # every *.check.mjs verifier
cd derate/core/frontend && npm run check -- --strict     # ...and a skip counts as a failure (use this on this box)
cd derate/core/frontend && npm run screens               # PNG of every destination in derate/core/frontend/screens/
# Coordinator verifiers log in: export DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD
# (and DERATE_CHECK_API_KEY for /v1), or they are skipped.
python3 -m tests.model_sweep           # resolve every config in tests/resolver_data/  (--live, --arch)
python3 -m tests.spec_sweep --scan --model X   # rank every published speculative head, no launch
python3 -m tests.Drate_infrince        # every engine x every launcher function; --image REF, --live
cd .omp && npm run validate            # the end-of-task gate (see Design pack)
```

When a contract, a route or an environment variable moves, regenerate all
three (a test fails when any is stale):

```bash
PYTHONPATH=derate/core python3 -m backend.contracts.manifest --write
PYTHONPATH=derate/core python3 -m backend.contracts.routes --write
PYTHONPATH=derate/core python3 -m backend.contracts.document --write
```

A copy of a fact must match the one `backend/contracts/derived.py` names as
canonical (`test_single_source.py`). Add a row there rather than an assertion
by hand.

**`derate/core/` is the source root, not a package.** The package is `backend`.
pytest gets the path from `pyproject.toml` (so run it from the repo root) and
`python3 -m tests.*` from `tests/__init__.py`. Everything else needs
`PYTHONPATH=derate/core` from the root.

**Bare `npx tsc --noEmit` typechecks nothing** and exits 0 on any tree. The real
gates are `npm run typecheck` and `npx tsc -b --force`. `npx vite build` bundles
without typechecking, which is how you tell your breakage from a peer's.

**A skip is never a pass.** There is no UI test runner: typecheck plus the
`*.check.mjs` verifiers are the whole gate. Add to them rather than trusting a
green `tsc`. Open the PNGs that `npm run screens` writes: they are the only check
that sees what shipped. Details are in `derate/core/frontend/README.md`.

## Layout

The full annotated tree is in `derate/core/backend/README.md` ("The whole
repository, annotated"). Update both when a folder moves.

```
derate/apps/               built-in app catalog (data only; README is the format)
derate/core/backend/       the Python package `backend`
  node.py                  the entry point: one process, role at runtime
  contracts/               FROZEN. Change in one place, announced, never to unblock yourself
  core/                    stdlib-only helpers: paths, fsutil, redaction, logfiles, ...
  cluster/                 registry (node agent), inventory, links (interconnect), telemetry, alerts
  models/                  resolver, fit (OOM gate), planner (TP/PP/EP), deploy,
                           Drate_infrince (the launcher -- spelled so on purpose), runtimes, bench
  access/                  auth, keys, limits, audit
  serving/                 gateway (/v1, /api, the UI), providers, apps
derate/core/frontend/      the UI (Vite -> frontend/dist)
tests/unit/                the suite; everything else under tests/ is sweeps and harnesses
docs/                      CONTRACTS.md (generated), screenshots/
.omp/                      the design pack and chart pack
```

## Rules that apply everywhere

Each one has a full version, with the failure that taught it, in the README named.

- **Planner and fit strings are the product.** Render them through `Verbatim`,
  exactly as received: never truncated, re-cased or summarised. A refusal names
  what to change. (`models/fit/README.md`)
- **No API key is ever rendered.** `frontend/src/api/redact.ts` scrubs every
  response. The one exception is `RevealModal.tsx` showing `secret_once` from
  exactly three responses through `reqUnscrubbed()`. Do not add an inverse or a
  fourth caller. (`frontend/README.md`)
- **Every gated route is gated by `gateway/authz.py`, not per handler.** A new
  route is gated by default. Path decisions read `scope["path"]`, never
  `request.url`, and no check goes in as `@app.middleware`.
  (`serving/gateway/README.md`)
- **Routers register above the `StaticFiles` mount**, or `/api/...` quietly
  answers `index.html`. (`serving/gateway/README.md`)
- **Placement has one path: `models/planner/place()`.** `/api/plan`, restart
  and the capacity ladder all call it, sized on the gate's own budgets. It
  stays explainable in one page. (`models/planner/README.md`, skill
  `derate-planner`)
- **derate's vLLM always reads GGUF.** The default image is the vLLM image plus
  vllm-gguf-plugin, one build per GPU capability, and a catalog row claims only
  the capability it was built for. (`docker/README.md`, skill `derate-vllm-gguf`)
- **A launch path keeps the launcher's invariants.** Read "Invariants the
  launcher keeps" in `models/Drate_infrince/README.md` before touching one.
- **A knob the gate priced must be rendered or refused, never dropped.** If the
  verdict was computed with it and the engine has no flag for it, refuse.
  (`models/Drate_infrince/README.md`: kv dtype, engine options, ctx-size)
- **Live memory degrades to the static ceiling, except on CPU nodes**, where
  there is no ceiling and an unsampled node refuses. (`models/fit/README.md`)
- **Measured beats estimated, and a mismatch MISSES rather than approximates.**
  This applies to stored records keyed by image, GPU and workload. There is no
  assumed acceptance rate and no invented latency. (`cluster/links/README.md`,
  `models/bench/README.md`)
- **Platform questions are answered with evidence, not `platform.system()`.**
  Paths come from `core/paths.py::data_dir()` and `logs_dir()`, never a re-typed
  default. (`backend/README.md`)
- **GB10 unified memory: `nvidia-smi` reports aggregate memory as N/A.** The
  static ceiling overstates what is available by roughly 10x. Never present it
  as headroom.
- **"DGX Spark" is an external name.** The project was renamed from
  `sparkplane`. Grep for `sparkplane`, never for bare `spark`.
- **Unsloth Studio is AGPL-3.0-only.** Read it as a spec and reimplement it.
  Never vendor it.
- **URLs:** the path names the screen and the query names the selection.
  `frontend/src/state/routes.ts` is the scheme. (`frontend/README.md`, "URLs")

## This box

- The live coordinator is **one** process on **:8088** (agent :18081,
  data `/home/connor/derate-data`, logs `/home/connor/derate-data/logs`). Check
  `/proc/<pid>/cwd` and `/proc/<pid>/environ` for where it runs from and its
  `DERATE_UI_DIR`. Never start a second process on the same data dir: the audit
  chain stops verifying. `:8080` is somebody else's. Boot test instances on
  **18xxx**. Start nothing on `/tmp/derate-live` or `~/derate-evidence-*`.
- `npx vite build` goes live on :8088 with no restart if `DERATE_UI_DIR` points
  at the dist you built. Proof is an equal hash:
  `curl -s localhost:8088/ | grep -o 'assets/index-[^"]*\.js'`.
- **Coordinator restart:** server changes need one. `kill PID`, then wait for
  `[ -d /proc/PID ]` to go false; it allows 30 s grace, then flushes audit rows.
  A second `kill` aborts connections. Use `kill -9` only if it is still alive
  after that. A pre-PR-#29 process never exits on SIGTERM (VS Code's port
  forward keeps it alive), so `kill -9` it once the port frees. Never
  `pkill -f backend.node`: the pattern matches your own shell.
- **The tts image is not published, and is faked by a local tag.**
  `ghcr.io/pizzaman213/derate/tts:latest` does not exist in the registry. It is
  built from `docker/tts.Dockerfile` on each Spark and tagged with that name
  locally. Prefer the tag over `DERATE_TTS_IMAGE`, which a restart loses.
- **Peer Claude sessions edit this checkout at the same time.** Files change
  under you, and `npm run build` can fail on someone else's in-flight error.
  Grep for a marker unique to your edit before declaring done.
- **Commit with explicit paths only.** A directory-scoped `git add` sweeps up a
  peer's work.

**Commit locally, in small commits** (`.omp/rules/validation.md`, step 2), so an
edit can be read one piece at a time. A plan lists those commits before any work
starts, under `## Commits`.
Dont push, open a PR or ask to, unless I ask.

## Pull requests

**A PR that changes the UI carries pictures of it.** Take one image per changed
screen or state from a throwaway coordinator on 18xxx running THIS branch,
never :8088. Crop to what changed and show every new state, not only the happy
one. `npm run screens` captures every destination; drive Playwright the way
`src/shell/screens.check.mjs` does for anything else. Attach them with
`.github/scripts/pr_screens.sh <pr-number> shot1.png ...`, which commits them
to the orphan `pr-screens` branch and rewrites the PR's Screenshots section. A
PR with no UI change says `No UI change.` there.

## Design pack

`.omp/` holds the design pack: tokens, icons, the component registry, specs, UI
guardrails and tooling. `.omp/RULES.md` is binding in every session: check the
pack before creating, add to the pack first, and register and test what you
add. `cd .omp && npm run check` is the UI design gate.

**Every task ends with `cd .omp && npm run validate`, then small local commits**
(`.omp/rules/validation.md`). Reviewer agents run only when I ask for them.
The verifiers need `DERATE_CHECK_ADMIN_USER`/`_PASSWORD`
set. Enable the push gate once per clone: `git config core.hooksPath .githooks`.
