# derate — working notes for Claude Code

Planning and orchestration for DGX Spark clusters: measures the interconnect,
derives the parallelism plan from it, refuses launches that will run out of
memory, and fronts every model behind one OpenAI endpoint.

**To look a contract up, read `docs/CONTRACTS.md`.** It is generated from the code --
every type, enum, constant, derived fact, route and environment variable -- and
a test fails when it goes stale, so it cannot be wrong in a way the code is not.

**Charts: read `.omp/charts/RULES.md` before building or changing any chart.** Every
chart type lives in the chart pack (`.omp/charts/`, one API in `index.ts`, the list in
`registry.json`); check it and `recommend()` before writing a chart, and run
`cd .omp/charts && npm run charts:check` yourself after any change.

**There is no separate architecture journal any more.** `00-architecture.md`,
`ROADMAP.md`, `agents/*.md` and `research/*.md` were the scope, the reasoning,
the file-ownership map and the per-workstream briefs for the initial parallel-
agent build; the build is done, they went stale against each other, and they
were removed rather than kept as a source of superseded answers.
`README.md` is the pitch and the install path; `docs/CONTRACTS.md` is the frozen
facts. Git history carries the reasoning now. This file is the part that is
only useful while you are editing.

## Commands

```bash
python3 -m pytest -q -m "not slow"     # from the repo root. ~2 min, ~1300 tests.
cd derate/core/frontend && npm run typecheck             # tsc -b
cd derate/core/frontend && npm run build                 # tsc -b && vite build -> derate/core/frontend/dist
cd derate/core/frontend && npm run check                 # the whole UI suite. See below.
cd derate/core/frontend && npm run check -- --strict     # ...and a skip counts as a failure
cd derate/core/frontend && npm run screens               # capture derate/core/frontend/screens/<dest>.png, no assertions
# Every coordinator verifier logs in (derate/core/frontend/src/check/auth.mjs): export
# DERATE_CHECK_ADMIN_USER / DERATE_CHECK_ADMIN_PASSWORD (and DERATE_CHECK_API_KEY
# for /v1) or the coordinator probe answers 401 and they are skipped.
python3 -m tests.model_sweep           # resolve every config in tests/resolver_data/
python3 -m tests.model_sweep --live    # ...or every local model the coordinator knows
python3 -m tests.model_sweep --arch    # VLLM_ARCHITECTURES against the image's registry
python3 -m tests.spec_sweep --scan --model X   # every published head, ranked, no launch
python3 -m tests.spec_sweep --smoke   # speculative acceptance: plumbing, ~1 min
python3 -m tests.spec_sweep --model Qwen/Qwen3-4B   # ...and a real measurement
python3 -m tests.Drate_infrince   # every engine x every launcher function; --image REF, --live
```

`tests/model_sweep.py` is the model tester and `tests/unit/test_model_corpus.py`
gates the suite on it.

The corpus mode is hermetic and compares against
`tests/resolver_data/EXPECTED.json`. Drift fails in **both** directions but is
reported as two different events: a regression is a bug, an improvement is a
diff to review and `--regenerate`. It then runs the same corpus a second time
with the image's registry recorded, because a shape must not depend on which
runtime image is installed -- the mapper never asks a runtime anything, and
that pass is where it is proved rather than assumed. No image here prints
`unchecked`, never agreement.

`--arch` is the one that catches the failure this list keeps having: it diffs
`VLLM_ARCHITECTURES` against what the pinned image's registry actually holds.
A name the image loads and the table refuses is a 400 on a servable model
(`Gemma4ForConditionalGeneration`, for weeks); a name the table claims and the
image cannot load clears every gate and dies at load
(`MllamaForConditionalGeneration`). Both fail.

`--live` sweeps the coordinator's catalogue. Only a shape this build cannot
read is flagged. Provider-offered models are their own column rather than a
failure -- they are served over somebody's API and have no HuggingFace repo, so
"no local shape" is correct for them, and they are 427 of this box's 516 rows.
Gated and missing repos are counted apart too, because neither is a bug here.

The image-dependent tests are marked `slow`, so `-m "not slow"` deselects them
rather than starting a 24 GB container inside the suite. Deselected is not
skipped: the run says it did not check them.

When a contract, a route or an environment variable moves, regenerate:

```bash
PYTHONPATH=derate/core python3 -m backend.contracts.manifest --write   # types, enums, constants, derived facts, env
PYTHONPATH=derate/core python3 -m backend.contracts.routes --write     # every route both apps answer
PYTHONPATH=derate/core python3 -m backend.contracts.document --write   # docs/CONTRACTS.md, from the two above
```

`tests/unit/test_contracts_manifest.py` fails when any of the three is stale, and
`tests/unit/test_single_source.py` fails when a copy of a fact stops matching the one
`derate/core/backend/contracts/derived.py` names as canonical. Add a row there rather
than adding an assertion by hand.

`derate/core/` is the Python **source root**, not a package: the package is `backend`
(`from backend.serving.gateway import ...`), so anything that imports it needs
`derate/core/` on the path. pytest gets it from `pyproject.toml`'s `pythonpath = [".",
"derate/core"]`, which is why it must run from the root; `python3 -m tests.*` gets it
from `tests/__init__.py`, which also exports it as `PYTHONPATH` to every
subprocess the suite spawns; everything else -- `python3 -m backend.node`, the
contract generators, a one-off `python3 -c` -- takes `PYTHONPATH=derate/core` from
the root. The image sets `PYTHONPATH=/opt/derate/derate/core` and keeps the repo's
depth (`/opt/derate/derate/core/backend/...`) so `__file__`-relative lookups resolve
the same in both.

**Bare `npx tsc --noEmit` typechecks nothing here** and exits 0 on any tree:
`derate/core/frontend/tsconfig.json` is `{"files": [], "references": [...]}`, so it resolves no
sources. The real gates are `npm run typecheck` (`tsc -b`) and `npx tsc -b
--force`; `npx vite build` bundles *without* typechecking, which is how you tell
your own breakage from a peer's in a shared checkout.

There is no UI test runner: typecheck plus the `*.check.mjs` verifiers are the
whole gate, and each one exists because a specific class of bug is invisible to
types. Add to them rather than trusting a green `tsc`.

`derate/core/frontend/check.mjs` (`npm run check`) is how they are run. It **discovers** them --
never a list, because a list stops covering a verifier the moment somebody adds
or renames one -- and it reads what each needs off a `// requires:` line at the
top of the file: `coordinator` (a gateway on `$DERATE_CHECK_ORIGIN`, default
:8088), `python`, `browser`, `fixtures $NAME`, or no line at all for the ones
that need nothing but the checkout. Absent means hermetic, which is the safe
default: a verifier that forgets to declare something fails loudly on a machine
without it rather than being skipped everywhere forever.

**A skip is never a pass.** Unmet requirements put a verifier in its own column
with the reason printed, never folded into the passes; `--strict` turns each one
into a failure, which is the mode for this box, where the coordinator *is* up.
Two verifiers used to `process.exit(0)` when they could not reach a coordinator,
which made "checked nothing" and "checked everything" the same exit code.

Writing a new one starts at the first assertion -- `src/check/harness.mjs` has
`load()` (esbuild-bundles a TS module so node can import it) and `report()`
(PASS/FAIL, the counter, the exit code). Each verifier is still a program you
can run on its own, and that is still the inner loop.

**`npm run screens` is how you look at the result.** `src/shell/screens.check.mjs`
drives the Chromium already in the Playwright cache -- nothing is downloaded --
over every destination in `state/routes.ts` and writes `derate/core/frontend/screens/<dest>.png`.
Under `npm run check` it also asserts: no console error, no uncaught rejection,
nothing non-2xx from the coordinator, a `#root` with height, that everything
laid out in a row sits on one line (`src/check/alignment.mjs`: controls in a
flex row share a centre, a table row's cells a baseline, measured at 1440, 1024
and 390 because wrapping is what breaks it -- a `.chips` group's bottom margin
in a centred row is the usual offender), and, against the
server's own `Redactor` primed with the real stored values, that no key is on
screen. Open the PNGs -- that is the only thing here that sees what shipped
rather than inferring it from source. Off-site failures are recorded in
`screens/console.txt` and deliberately not gated. That file currently records
`errors=0 assets=0` on every destination: the publisher avatars used to come
from huggingface.co and 429 in bulk, and `resolver/avatars.py` ended that --
the coordinator fetches each mark once ever, keeps the bytes and serves them
from `/api/publishers/<owner>/avatar`, same-origin.

**A publisher's mark is drawn by `OwnerMark` and subscribed to ONCE PER LIST.**
`owner.ts::avatarUrl` is synchronous and answers `null` until its batch lands,
so a list that does not call `useAvatars` sits on monograms for ever and reads
as a feature that does not work. The other half of the rule is why the
component may not subscribe for itself: several hundred cards each holding
their own state would re-render the whole grid several hundred times as one
batch settles. `owner.ts` stays React-free for a second reason -- `rows.check.mjs`
bundles it with `platform: 'neutral'`, so a `useState` in there breaks a
verifier rather than a screen.

## Layout

```
derate/                    everything derate runs, under one folder
  core/                    the platform.
  apps/                    the built-in app catalog: one folder per app that
                           runs AGAINST /v1 (Hermes Agent first), data only --
                           app.yaml, templates, README. Read by
                           backend/serving/apps/, copied into the image beside
                           core/. derate/apps/README.md is the format.
    backend/               the Python package `backend` (was control_plane/)
    frontend/              the UI, built by Vite into frontend/dist (was ui/)

Below, paths are under derate/core/. backend/ is five domain folders, a frozen contracts/ and node.py. A
package's folder says what it is for; a filename that is unique today stays unique.

backend/node.py            the real entry point: one process, role at runtime
backend/contracts/         frozen. Change these in one place, announced, never
                           to unblock yourself -- the README calls this out as
                           the project's one failure mode.
backend/core/              stdlib-only leaf helpers every package imports:
                           paths (data_dir, logs_dir), fsutil, envspec, version,
                           update, humanize, netliteral, procmatch, and
  redaction.py             the key scrubber, standard library only. It lives
                           outside providers/ on purpose: every node needs it
                           and the worker path may not import that package.
                           providers/state/secrets.py re-exports all of it.
  logfiles.py              node.log and proxy.log, in one folder
backend/cluster/           the machines and the wire
  registry/                node agent, discovery, join, health, per-node sampling;
                           workloads_api.py is the launcher's /agent/workloads,
                           /agent/images, /agent/weights and /agent/ports verbs,
                           dockercli.py the docker CLI seam every node call uses
  inventory/               what models this cluster knows about, merged once
  links/                   measured interconnect bandwidth
  telemetry/               the journal, the archive, retention
  alerts.py                what is wrong right now, folded from events
backend/models/            what to run and how
  resolver/                HuggingFace id -> ModelShape, quantization table
  fit/                     the blocking out-of-memory gate
  planner/                 TP/PP/EP from measured facts
  deploy/                  the deployment lifecycle: manager, store, fsm,
                           progress, adopt/reap, prefetch. legacy.py is the
                           one sentence a pre-cutover (schema 3) record gets.
  Drate_infrince/          derate's own inference launcher -- spelled exactly
                           so, the operator's name. engines/ is the one engine
                           table (one subpackage per engine: spec, markers,
                           probes); flags.py is the render_*/refusal
                           functions; command.py is WorkloadStart (the wire
                           shape of one container start), container.py its
                           docker argv, host.py / imagejobs.py / weightjobs.py
                           the node side behind registry/workloads_api.py.
                           README.md there is the layout and the invariants;
                           tests/Drate_infrince.py is the harness.
  runtimes/                the inference servers derate ships itself. Runs
                           INSIDE a model container (docker/tts.Dockerfile),
                           never in the node image: torch and transformers are
                           its dependencies and neither is in requirements.txt.
                           Nothing else in derate/core/backend/ imports it.
  bench/                   measured records and what produces them:
                           measurements, metrics_scrape, head_scan,
                           computeprobe, and the prompt sets in bench_data/
backend/access/            who may call
  auth/                    admins (argon2id), sessions, login lockout, audit log
  keys/                    orgs and derate- API keys; keys/format.py is the key shape
  limits/                  30-day cycle counters, rpm/tpm/concurrency windows,
                           per-request caps, local model pricing (limits.db)
  auditlog.py, forensics.py  the audit mirror/sink, and the one-timeline reader
                           (`python3 -m backend.access.forensics`)
backend/serving/           the HTTP surface
  gateway/                 the one HTTP surface: /v1, /api, and the built UI.
                           authz.py is the credential gate: a session on /api,
                           a derate- key on /v1, everything else open by name.
  providers/               remote upstreams as route targets
  apps/                    the Apps screen's backend: reads derate/apps/ and
                           data_dir()/apps, runs each app as a docker
                           container on the coordinator with its own key.
                           README.md there has the rules.
frontend/                  the screen. See derate/core/frontend/README.md, which is thorough.
tests/                     the suite is tests/unit/; everything beside it is not
                           collected -- the sweeps, fixtures/, resolver_data/, and
                           load/, which is a harness rather than a suite.
                           tests/unit/conftest.py signs every TestClient in as a
                           real admin and attaches a real key: the auth path runs
                           on every request. @pytest.mark.raw_http opts out, for
                           the tests that assert a 401.
docs/screenshots/          every image the README shows, and one README over
                           both halves of it. The eight PNGs are promoted by hand
                           out of derate/core/frontend/screens/ after `npm run screens`.
                           brand/ under it is the banner and bare lockup: the
                           mark is a COPY of the one Header.tsx draws and the
                           colours are copies of tokens.css, so change either and
                           rerun `python3 docs/screenshots/brand/build.py`, which
                           derives the lockup's proportions from the header's own
                           CSS and outlines the wordmark so no font has to be
                           installed.
```

## Rules that are not style

**Routers register above the `StaticFiles` mount.** A Starlette mount at `"/"`
catches every path not matched by an *earlier* route, so an `include_router`
below it never runs and `/api/settings` quietly answers `index.html`. Same rule
for `/install.sh`, which `curl | sh` would otherwise pipe an HTML document.

**The UI's deep paths are answered by `_UIStatics.get_response`.** Screens live
in the path (`/cluster`, `/models/meta-llama/Llama-3.1-8B`) and nothing exists
on disk under them. The fallback deliberately does not apply to `/api`, `/v1`
or a missing hashed asset -- an asset 404 must stay a 404 or a broken deploy
renders as a blank page with nothing in the network log to explain it.

**Planner and fit strings are the product.** They render through `Verbatim`,
exactly as received: never truncated, re-cased or summarised. A refusal names
what to change, and rewriting it destroys the thing that made it useful.

**No API key is ever rendered -- with one exception.** `derate/core/frontend/src/api/redact.ts`
scrubs responses on the way in, by field name for provider keys and by value
(`derate-<id>_<secret>`) for derate's own. Do not add an inverse. The exception,
added 2026-11-17: a `derate-` secret is shown exactly once, in
`components/RevealModal.tsx`, from the `secret_once` field of exactly three
responses -- `POST /api/setup/admin`, `POST /api/keys`,
`POST /api/keys/{id}/rotate` -- which `client.ts` fetches through
`reqUnscrubbed()`. Nothing else may use it. The server keeps only a sha256 of
the secret, so there is no second reveal to build. The same modal also shows an app's generated dashboard password
(`login.password_once` from `POST /api/apps/{id}/install` and
`POST /api/apps/{id}/password`, added 2026-11-30). That is not a `derate-` key
and comes through the ordinary scrubbed `req()` -- `KEY_LIKE` does not match
`password_once`, and `apps.check.mjs` fails if it ever starts to. derate
writes it nowhere; it lives in the app container's environment.

**An app is a definition, and the definition is the sandbox.** Apps
(`/apps`) are containers on the coordinator that call `/v1` with a key of
their own, which reaches every model (`allowed_models=None`), lives 30 days
and is renewed by derate 3 days before it expires (`AppManager.rotate_due`):
same key id, new secret, new expiry (`KeyService.renew_key`), so its usage is
one history; a rotation rewrites only the files that carry the key, and a key
an operator disabled is never renewed around. Install picks the
starting model (`fitness.best`); the operator changes it inside the app. Built-in ones
are folders in `derate/apps/`; the operator's own are the same format under
`data_dir()/apps`, written by the Add app form, and a custom id replaces a
built-in one. Every container runs with `--network host`, `--cap-drop NET_RAW`,
`no-new-privileges` and process/memory ceilings no definition can lower, and
an app's variables reach it through `--env-file /dev/stdin`, never through the
docker CLI's own environment, where `DOCKER_HOST` would redirect the process
holding the key. On plain http an app's port receives the operator's session
cookie (cookies are per host, not per port), which is why the screen opens apps
on a different host string and why only trusted images belong here. `serving/apps/spec.py` refuses any key the format does not have
-- there is no way to ask for a host mount, a device, `privileged` or a
network -- and that refusal is what makes a pasted or URL-imported definition
safe to load; `importer.py` fetches https only, from public addresses it has
resolved and pinned, with no redirects. Adding a key to the format is adding a
power to every definition anyone can paste. `tests/unit/test_apps_catalog.py`
loads every folder in `derate/apps/` and fails on the first rule it breaks; a
built-in app ships a README, an icon and at least one screenshot.
`python3 -m backend.serving.apps new|check|render|shots` is the developer's
loop over the same code, and `derate/apps/README.md` is the guide.

**Every gated route is gated by `gateway/authz.py`, not per handler.** The open
list (`/healthz`, `/install.sh`, `POST /api/nodes/join`, `GET /api/auth/state`,
`POST /api/auth/login`, and `POST /api/setup/admin` until an admin exists) is
hardcoded there and read from `.omp/work/auth-keys/sets/setup_routes.json` by
`tests/unit/test_gateway_auth_coverage.py`, which walks every route in
routes.json and fails on one that answers without credentials. A new route is
gated by default; opening one is an edit to that list and that set.

**The gate decides on `scope["path"]`, never on `request.url`.** Starlette
builds `request.url` from the caller's `Host` header and re-parses it, while
the router dispatches on `scope["path"]`. Until 2026-11-23 the gate read
`request.url.path`, so `Host: x#` made the path it checked empty and an
anonymous LAN caller got `GET /api/keys` and every other `/api` handler that
does not read the session itself; `Host: x/v1` put `/api/*` under the `/v1`
key gate on the edge. Found by a blue-team review, on `:8088` since the gate
was written. Now `authz.host_is_valid` refuses any `Host` that is not a plain
host[:port] -- a bracketed one must be an IPv6 address, or `urlsplit` raises
and every request is a 500 -- with 400 `invalid_host` before anything builds a
URL, and every path decision (`_refusal`, `_cross_site_refusal`, the socket
gates, the `DERATE_API_TOKEN` check) reads `scope["path"]`. A new check that
reads `request.url` for a decision reintroduces it; `test_gateway_auth_coverage.py`
walks every `/api` route with forged `Host` values to catch that. And no check
goes in as `@app.middleware`: one registered after `AuthGuard` runs BEFORE it,
which is how the API-token 401 answered `/api` on the edge ahead of the 404,
with no request id, no security headers and no access row.

**Live memory is an optional kwarg that degrades.** The fit gate prefers what a
node can actually hand out now and falls back to the static ceiling when there
is no reading. It never refuses for want of a live number.

**derate launches its own containers, and `Drate_infrince/README.md` is the
spec.** The external `sparkrun` CLI was removed on 2026-12-04; what replaced
it is `backend.models.Drate_infrince`: one engine table (`engines/`), one argv
renderer per engine (`engines/<name>/command.py`), one container executor on
every node agent (`host.py`, behind `/agent/workloads`) and one coordinator-
side `Launcher` that `deploy/manager.py` drives. The nine invariants it keeps
(no subprocess or ssh on the coordinator's paths, per-node dedup, no `docker
ps` on a polled path, the engine as PID 1, logs kept on the node, ports chosen
by the node, images pulled at pin time, compile caches keyed by engine version)
are listed once, under "Invariants the launcher keeps" in that README; read
them before touching a launch path. Facts that carried over
unchanged: the launched container's only writable mount is the HuggingFace
cache (`/cache/huggingface`, `HOME=/tmp`, the owner's uid) and it runs
`HF_HUB_OFFLINE=1`, so anything a runtime keeps between launches is pointed in
there through the env `flags.cache_env_for` renders -- beside `hub/`, never
inside, because `modelcache.py` measures and deletes `hub/models--*` and would
count compiled kernels as weights; `--speculative-config` is one argv token
built by `flags.render_speculative_config` from an enum member and an int and
validated as the *rendered string* against a whole-string grammar, which is
why it cannot go through `extra_args` (`command.py::_EXTRA_ARG_SAFE` rejects
`{`, `"` and spaces, correctly, for operator text) and why
`speculative_refusal()` refuses sglang and tts up front rather than let a
launch quietly decode one token per step; the four slow things on a 0.5B
launch with image and weights local are CUDA graph capture 40s+, python/vLLM
import ~26s (twice: APIServer, then the EngineCore fork), image/prepare and
`docker create` well under sparkrun's 19s, cold `torch.compile` 7.5s and
weight load 5.6s -- the shard-counting progress bar covers the cheapest step,
the cache env buys back the 7.5s and not the 40s, and the only lever on graph
capture is `enforce_eager` or a trimmed `cudagraph_capture_sizes`;
`deploy/progress.py` classifies which of them a launch is on from literal
markers the engine prints, now per engine in
`engines/<name>/__init__.py::MARKERS`, showing the line verbatim -- an
unrecognised line changes nothing, the only `fraction` comes from the
checkpoint loader counting its own shards, and when a marker stops matching
after a version bump you fix the marker rather than infer the phase; and
prefetch runs in the coordinator's own node agent (`deploy/prefetch.py` is a
client of `/agent/weights`), into the one cache `modelcache.cache_dir()`
names, so the next launch's download is a no-op.

**A speculative head can ship in its own repository, and most do.** Reading the
target's `config.json` answers what the *checkpoint* carries (MTP via
`num_nextn_predict_layers`, DSpark via `dspark_*`) and says nothing about the
ecosystem: `Qwen/Qwen3-Next-80B-A3B-Instruct` declares no MTP while the pinned
image loads `Qwen3NextMTP` from a separate repo, and there are EAGLE3 and DSpark
heads for most popular models. `speculators.py::head_option` prices one the
operator names -- it is a repo, so the same mapper sizes it and the same weight
index measures it. Three rules there: the class is PREFIX-matched (the image
registers 61 speculator classes and grows every release, so an exact table would
refuse a head the runtime can load), `hidden_size`/`vocab_size` must equal the
target's (a head reads the residual stream directly), and a head whose shards
cannot be measured is refused rather than estimated -- the analytic split for a
head is a floor and lands ~16% low, which is the wrong direction for a gate.
`imageprobe.py` keeps the speculator registry so "can this image load it" is
evidence rather than a claim.

**A `trust_remote_code` checkpoint can pass every gate and die at load.**
The container runs with `HF_HUB_OFFLINE=1`, so transformers cannot
fetch a checkpoint's custom modeling module at startup. `katuni4ka/tiny-random-
deepseek-v3` declares an `auto_map`, and the launch failed with *"We couldn't
connect to huggingface.co ... and couldn't find them in the cached files"* --
after the architecture check passed (`DeepseekV3ForCausalLM` is in the image's
registry) and the fit gate said `fits`. Nothing here asks whether a config's
remote code is already on the box, and that is the gap. Prefer a checkpoint
with no `auto_map` when picking one to test with; `tests/spec_sweep.py`'s
`SMOKE_MODEL` says so where it chooses one.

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

**A vision head passes every dimension check, and only its own config gives it
away.** `AngelSlim/Qwen3-VL-30B-A3B-Instruct_eagle3`,
`nvidia/Qwen3-30B-A3B-Thinking-2507-Eagle3` and `Qwen/Qwen3-30B-A3B` all report
hidden_size 2048, vocab_size 151936 and vision_params 0 -- there is no geometry
to compare. The VL head declares `target_model_type: "qwen3_vl"` and the text
head declares nothing, so `speculators.target_type_conflict` refuses on a
DECLARED MISMATCH only; absence is never a refusal, because most good heads say
nothing. Matching is on SEGMENT boundaries (`qwen3` is consistent with
`qwen3_moe`, `qwen3_vl` is not) -- a bare `startswith` accepts the VL head,
since it never sees the end of the shared `qwen3` stem. Adding the field also
needed `cache.py`'s `SCHEMA_VERSION` bumped AND the field added to its
serializer: an entry written before it existed reads back as `""`, which is
exactly the value that lets the head through.

**The scan states a MULTIPLE; only the card states tok/s.** The scan ranks
every head against `predict_decode_tps` at the node's bandwidth with no context
and no concurrency, while the Verdict card three lines below answers for the
actual plan -- so the screen was showing "up to 150 tok/s" directly above
"speculating 10 to 90 tok/s" for one head. The ratio is the part that does not
depend on the assumption: the ceiling is `base * (k+1) / overhead`, so dividing
by `base` cancels it exactly, and 150/24.7 and 90.2/15.0 are the same 6.1x.
`speculative.ts::speedup` is that division and `speculative.check.mjs` pins both
observed pairs.

**The n a control applies must be the k the number it displayed was computed
at.** The server ranks a head at its `max_tokens`; `refFor` defaulting to
`default_tokens` ticked a box advertising a ceiling at n=8 and launched at n=3.
Same class as everything else here: whatever is shown and whatever is sent are
one value or they will drift.

**The head scan is on its own route, never on `/api/plan`.** That route answers
on every keystroke in the Serve panel and a scan costs a handful of hub searches
plus a resolve per candidate. `GET /api/models/speculative-heads?model_id=` is
on demand and cached for 30 minutes in memory over the durable record above.
The field's pure decisions live in `derate/core/frontend/src/tabs/models/speculative.ts` --
split out because `check.mjs` bundles with esbuild's `platform: 'neutral'`, so a
verifier cannot import a module that pulls in React. That is enforcement, not
convention, and `speculative.check.mjs` is what it buys. Two traps the browser hit,
both worth keeping in mind for any control that lives inside the Verdict card:
selecting "a draft head I will name" used to send a placeholder `eagle3` with no
head, which the coordinator correctly refused, which nulled `result` -- and
since the control renders inside the card that `result` builds, **it unmounted
the instant you selected it**. A mode is not a request. And the mode itself is
local state, not `?head=`: an empty head is dropped by `href`, so the URL round
trip silently lost it.

**`--scan` finds a head; only a launch says which is best.** The hub has 84
candidates for Qwen3-4B and 78 for Qwen3-8B, so naming one by hand is how only
four ever got tried. `tests/spec_sweep.py --scan` searches, prices each through
`speculators.head_option` and ranks them, launching nothing -- it runs on a full
box. Two traps it was built around. A head is trained against the UNQUANTIZED
base and named after it, so searching `Qwen3-4B-AWQ eagle` finds 3 candidates
where `Qwen3-4B eagle` finds 84; `query_stems` strips the quant token using
`quant_detect.from_name` rather than a second list. And the name pre-filter
reads the REPOSITORY, never the org -- `taobao-mnn` publishes ordinary
safetensors heads, and matching `-mnn` against the whole id dropped three good
ones. The ranking is a CEILING, which rewards a small head with a high k and
barely separates anything within a family (nine EAGLE3 checkpoints tie at 426
tok/s), so `--measure-top` shortlists one head per METHOD FAMILY by downloads:
four launches answering four questions instead of three answering one. The
geometry gate cannot tell a VL head from a text head when the dims match --
`Qwen3-VL-4B-Instruct_eagle3` passes -- so the shortlist is a shortlist, not a
verdict.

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

**The measurement that counts finally runs, and it is `nccl-torch`.**
`NcclMeasurer` has called itself that since it was written and has never once
executed here: `available()` needs `mpirun` + nccl-tests, installed nowhere, so
every link fell through to `ib_write_bw` -- raw RDMA scaled by
`IB_TO_NCCL_RATIO` with a latency for a different operation.
`TorchNcclMeasurer` runs a two-rank all_reduce INSIDE the serving image, which
beats nccl-tests as evidence because nccl-tests would measure a different NCCL
than the one that serves. Measured on this fabric: **13.2 us and 19.2 GB/s
against the estimate's 5.728**, in under five seconds, `estimated=False` so the
0.42 ratio does not apply. It sits below nccl-tests (a box that has it keeps
the reference) and above ib_write_bw (an estimate must never beat a
measurement).

**A rung that measures correctly and reports itself unavailable never runs.**
This one shipped that way for an hour: `available()` called
`runner.run(None, argv)` when the protocol is `run(argv)`, so it raised,
returned False, and the ladder would have descended to the estimate for ever
while the rung worked perfectly when called by hand. `test_available_is_true_
when_the_image_is_here` exists for that and fails with `assert False is True`
when the bug returns. Check `available()` against a real box, not only
`measure()`.

**`ib_write_bw` cannot cover two rails and must say so.** perftest takes one
`-d` per process, so on a two-HCA box its figure is about half the fabric.
Running it twice and adding would be inventing an aggregate; `_single_rail_note`
names the rail it drove instead, and the nccl-torch rung is the real fix --
NCCL binds every rail itself (`NET/IB : Using [0]rocep1s0f0 [1]roceP2p1s0f0`).

**A link's tuning is on the screen, and `calibrated` is a separate field from
`env` because the server answers `{}` for two different things.** Nobody has
measured this pair, and somebody measured it and the DEFAULT won -- collapsing
them offers to redo finished work and reads a completed calibration as a gap.
`tabs/cluster/tuning.ts` is the four-state fold (`uncalibrated` /
`default-best` / `tuned` / `failed`) and it is a plain module because
`check.mjs` bundles `platform: 'neutral'` and cannot import React;
`tuning.check.mjs` is the first verifier coverage anything in the cluster rail
has ever had. The evidence rows ride the payload too: the choice is a trade
between two regimes four decades apart, so the winner alone is an assertion and
"=4 was faster in bulk and 24% slower at decode" is the argument.

**`POST /api/links/tune` returns 202 and a thread, and the button reads the
SERVER's `measuring`.** A calibration is one collective per candidate, so it is
minutes: holding the request open would tie up a worker and trip any proxy in
front, and a LOCAL in-flight flag would clear in milliseconds and invite a
second press. That press would not be refused -- `calibrate` and `measure`
share one lock, so it would block silently for minutes. `measuring` finally
wires `LinkService.measuring()`, which `links/README.md` says exists "so the
screen can say a measurement is running" and which nothing had ever called.
It rides `link_payload`, so `/api/cluster`, `/api/topology` and `/api/links`
cannot disagree.

**Auto-calibration made a piece of UI copy false, which is the shape of bug to
expect from it.** `SelectionRail` said measuring "saturates the link for about
a minute"; once `measure()` started calibrating a never-calibrated pair off its
own back, it took several more. Saying a minute and taking five reads as a
hang. Any change to what `measure()` does now has to check that sentence.

**The interconnect calibrates itself, per pair, and the rule is `best in bulk,
no regression at decode`.** `LinkService.calibrate` times a two-rank all_reduce
under each candidate setting and stores an `NcclRecord` per pair, image and
size band (`measurements/nccl`, third instance of the `SpecRecord` pattern);
`measurements.tuning_env` picks the winner and `manager._nccl_env_for` applies
it, with `DERATE_NCCL_ENV` overriding. It fires from `measure()` only when
nothing is stored for that pair and image -- keeping the measurement path's own
discipline, "bring-up and on demand, never on a timer" -- and every pair a plan
spans must agree or nothing is applied.

**Only measured traffic may lift the decode guard, and it is lifted per
served model.** `EngineLoad.prefill_share` is this window's
`vllm:prompt_tokens_total` over the total -- a deployment serving 8k prompts
for 50-token answers is a bandwidth workload wearing a serving workload's
clothes. `measurements.preference_for` turns a stored `WorkloadRecord` into
`"bulk"` above `PREFILL_DOMINANT_SHARE` (0.8, not 0.5, because the trade is
asymmetric: ~5% more bandwidth for 24% on decode), and `tuning_env(prefer=)`
then allows the regression the balanced rule refuses.

**It cannot be per REQUEST, and the reason is worth knowing before anyone
tries.** NCCL reads its environment once at communicator init and vLLM builds
that communicator once at engine startup, so one setting serves every request
for the process's life. The next launch is the only moment the choice exists,
which is why the input is the LAST incarnation's traffic. `context_length`
would be the easy signal and is the wrong one: it is a capacity, not a
workload, and a 131k deployment may serve nothing but short prompts.

The two-size rule is not fussiness. Measured here: `NCCL_MAX_NCHANNELS=4` is
the BULK winner (18.55 GB/s at 4 MiB against 8.09) and a **decode regression**
(21.87 us at 8 KB against 17.69). A launch gets one environment covering both
regimes, so the bulk winner is the wrong answer; `=2` is faster than the
default at both and is what ships. `NCCL_NET_OVERHEAD` is absent from the
candidates because sweeping 1/5/13/25/50 moved nothing outside the repeat
noise, and `NCCL_PROTO` because forcing the small-message protocol costs 6x at
4 MiB -- NCCL already selects by size and a global override throws that away.

**Anything timing this fabric must run the container a real launch runs.**
`--device /dev/infiniband` is not a tuning choice: without it NCCL reports
`NET/IB : No device found` and drops to TCP over the management LAN with no
warning -- 243 us for an 8 KB all-reduce against 17 us over RoCE.
`Drate_infrince/container.py` maps it whenever the node has it (and runs as
the cache owner's uid), so `links/collective.py` posts the same `WorkloadStart`
shape and gets it too. And NCCL picks its own
bootstrap address: on this estate it chose a stray `10.100.0.2/30` on the
peer's RoCE NIC that the coordinator cannot route to, and hung until timeout --
which reads exactly like a fabric fault and is not one. Name the interface.

**NCCL is configured through the container's env file, and derate ships no
defaults for it on purpose.** `DERATE_NCCL_ENV` ("NCCL_PROTO=LL,...") is parsed
per launch and rendered beside the compile-cache env; `NCCL_TUNABLES` is every
variable the image's `libnccl.so.2` honours and `nccl_env_refusal` checks each
name against it, because **NCCL ignores an unknown variable with no warning and
no error** -- a typo would launch, report as tuned, and run the defaults. Single
-rank plans are refused rather than set: there is no communicator. The reason
there is no default value is that nothing has measured a collective on this
fabric, and NCCL already picks a protocol by size -- forcing the small-message
one would help a ~5.6 KB decode all-reduce and hurt the multi-MB prefill.
`tests/nccl_sweep.py` is what turns that into a number; put a value in
`flags.py` only with a row from it behind you.

**Engine options are typed, rendered and refused like `kv_dtype`.**
`EngineOptions` (parsers, prefix caching, batched tokens, async scheduling,
multimodal limits, text only, YaRN, sampling defaults, NCCL env) is parsed by
`_parse_engine_options` inside `_plan_and_fit`, so `/api/plan` and the launch
judge the same object, and an unknown key is a 400 rather than ignored. The
ones that move memory move it in the gate: `language_model_only` shrinks the
shape before planning, `rope_factor` stretches `native_window`,
`max_num_batched_tokens` is the activation chunk, the processor cache is
replicated bytes. A field the runtime's template has no flag for is REFUSED by
`flags.engine_options_refusal`, never dropped -- the verdict was computed with
it. Parser names are checked against lists read off the pinned image, and the
JSON-valued flags go through the same whole-string grammar and YAML double
quoting as `--speculative-config`. `extra_args` stays the escape hatch; a
custom command with any engine option set is refused.

**The users chart is a bandwidth ceiling, and `users=1` equals the card's
number.** `fit/calculator.py::bandwidth_ceiling_tps` is `predict_decode_tps`
called with the per-sequence cache read times `users` -- not a parallel
formula -- so at one user it is the Verdict card's tok/s exactly, and a test
pins that. The wall is the KV budget over one sequence's cache. Past a few
users decode is compute-bound and nothing here models that, which is why the
response carries its own `caveat` and the chart is labelled an estimate. Do not
multiply the ceiling into an aggregate throughput claim beyond the wall.

**Prefetch runs where the launch will download, and that is every node's own
agent.** Each node downloads its own weights (`Drate_infrince/weightjobs.py::
WeightJobs`, behind `/agent/weights`, one job per `(repo, revision,
patterns)`), always through `snapshot_download`, which skips complete blobs
-- so a prefetch into the coordinator node's agent makes the next launch's
download on that node a no-op, and `deploy/prefetch.py` is a client of that
agent, nothing more. The agent downloads into the one cache
`modelcache.cache_dir()` measures, by construction, which is why the old
`DERATE_HF_CACHE` mismatch refusal is gone. Pause signals the worker's process
group; resume respawns and the hub library continues `.incomplete` blobs;
cancel never deletes weights.

**Read the library, not the binding.** `torch.cuda.nccl.version()` reports
**2.29.7** inside the pinned image and every `libnccl.so.2` on its disk is
**2.31.2** -- the first is what torch was compiled against, the second is what
loads and what the runtime's own error text names. `NCCL_TUNABLES` was read off
the loaded library. The same trap explains a stale finding: the IB abort
(`local access violation work queue error`) was reproduced against the HOST's
torch on NCCL 2.28.9, which is neither of those.

**vLLM cannot be told to replicate attention, so derate only prices it.**
`ALLREDUCES_PER_LAYER = 2` halves to 1 if attention is replicated instead of
sharded, and `comm.attention_replicated_is_cheap` says which checkpoints want
that. It stops there: vLLM's mechanism is `disable_tp`, a per-layer
CONSTRUCTOR argument absent from `arg_utils.py`, `config/*.py` and `envs.py`.
There is no flag and no env var, so a knob for it would be one that silently
does nothing. Note also that replication is not merely a duplicated KV cache --
every rank computes every Q head -- and that vLLM ALREADY replicates the KV
head whenever `tp_size > total_num_kv_heads` (linear.py), which a 1-KV-head
checkpoint like DeepSeek-V4-Flash always hits.

**A pipeline at concurrency 1 costs the same at every degree, exactly.**
`comm.pipeline_bubble_fraction` is `(p-1)/(m+p-1)`, so at one in-flight
request the bubble `(p-1)/p` cancels the `1/p` compute saving precisely:
DeepSeek-V3 is 135.53 ms per step at pp=1, 2, 4, 8, 16 AND 32. Adding machines
to a pipeline at single stream buys CAPACITY, never speed. Tensor parallel
halves with every doubling, which is why a huge model at low concurrency wants
TP even though TP's wire costs ~72x more -- and why the opposite is true for a
small one, where the wire dominates. The crossover moves with active
parameters, node count and concurrency, so no scalar threshold can express it;
`TP_VIABLE_THRESHOLD = 40.0` GB/s additionally sits ABOVE this hardware's
23.15 GB/s ceiling and can never be cleared on a two-Spark cluster.

**TP's exchange count does not depend on its degree, so its wire is a FLOOR.**
`num_layers * ALLREDUCES_PER_LAYER` -- 122 for DeepSeek-V3, the same at tp=2
and tp=32. At 40 us that is 4.88 ms whatever the compute behind it, so the
share grows from under a tenth of the step at tp=2 to more than half at tp=32,
and the floor rather than bandwidth is what stops TP scaling. Two levers exist
and neither is compression (measured: zlib 1.08x at 0.05 GB/s against a
13.98 GB/s bar, and at batch 1 the entire payload prize is 0.36% of a step).
Speculation amortises the floor across the accepted tokens of one step --
`estimated_step_seconds(..., speculative_window=k+1)`, payload only.
`attention_replicated_is_cheap` prices the other: sharding only the MLP halves
the count, paid for with a duplicated KV cache, which is a bad trade for dense
GQA (327,680 B/token) and a good one for MLA (70,272 B/token) -- cheapest
exactly on the huge MoE checkpoints that need the most nodes.

**`latency_us` is a COLLECTIVE, and the `ib_write_bw` rung cannot measure one.**
It reports `None` rather than offering `ib_write_lat`, which times a one-sided
2-byte RDMA write -- a different operation from a two-rank all-reduce, which
also carries a kernel launch, a reduction and a synchronisation. Reported as
the collective it recorded 1.44 us against this project's own nccl-tests
fixtures at 40.0, so the planner's most decision-sensitive input was ~28x
optimistic and every plan that turned on the wire was wrong in TP's favour.
`UNMEASURED_COLLECTIVE_LATENCY_US` is charged instead and `_Facts.latency_clause`
says so on screen. Do not "fix" the absence by substituting the write again.

**A restart budget has to survive the relaunch.** `MAX_RESTART_ATTEMPTS = 3`
bounded nothing until 2026-09-11: `restart.py::_handle` minted a fresh
`_RestartState` on every FAILED event, and `_retry_loop` returns on
`"launched"` -- meaning SUBMITTED, not READY -- so a model dying at startup got
a new budget per crash. Measured: 1,094 `launching -> failed` transitions in
two days, every gap exactly `RESTART_BACKOFF_S[0]` because the counter never
reached the second rung. The state is now reused and cleared only on READY,
which is the only evidence a relaunch worked. Giving up is announced from
`_handle`, not just `_retry_loop`, because a crash loop's last attempt exits
through the success path. The underlying launch was never retryable anyway --
`Errno 98` on a fixed port, chosen by a coordinator-side bind test that could
not see a port held on the node it was placing on. The node answers
`GET /agent/ports/free` now, and `_allocate_port` is only the start hint.

**`--ctx-size` is llama.cpp's SHARED pool, and derate multiplies before it
renders.** Measured on the pinned image, not read: `--ctx-size 2048 --parallel
2` prints `n_slots = 2, n_ctx_slot = 1024`, and `--ctx-size 8192 --parallel 4`
prints `n_ctx_slot = 2048`. vLLM and SGLang do the opposite -- `--max-model-len`
is per sequence -- and derate's `context_length` is the per-sequence number
because that is what the fit gate approves and the Verdict card shows. So
`EngineSpec.context_is_shared_pool` makes `engines/llamacpp/command.py` emit
`ctx_size = context x concurrency`, and `adopt.py` divides it back out.
Getting this wrong is the quietest failure available: nothing errors, the
launch comes up READY, and every request gets a fraction of the approved
window while the record, the card and the gate all agree with each other and
disagree with the server. Same shape as the `--kv-cache-dtype` bug below, and
found the same way -- by reading what the server printed.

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

**"Has no GPU" and "cannot serve" are two questions now.** They were one for
the life of the project, asked as `addressable_memory <= 0` in six places.
`RuntimeSpec.memory_pool` (`"gpu"` / `"host"`) is the fact, and
`flags.placement_refusal` is the single predicate -- both directions are
refusals, because `llamacpp` refuses a machine that HAS a GPU.

**That refusal is an ACCOUNTING one, and the tempting reason for it is the
wrong one.** "llama.cpp would not use the card" is a preference, and a
preference is not grounds for a refusal here: it would run on a Spark's CPU
perfectly well, just slowly, and nothing would break. What derate cannot do is
BUDGET it there. `registry.allocatable_bytes` branches on device class --
host memory for `DeviceClass.CPU`, a GPU figure for every other -- so the fit
gate would compare a host-RAM demand against a GPU number, which can approve a
launch that exhausts RAM as easily as refuse one that would have fitted. The
refusal therefore describes THIS BUILD and names what would have to change.
It is also wider than it strictly needs to be: on a discrete-GPU box VRAM and
host RAM are separate pools and a host-pool runtime there is perfectly
budgetable. Narrowing that is a change to `allocatable_bytes`, not to the
placement predicate. `derate/core/frontend/src/state/runtime.ts::
canCarryRank` is the client's mirror and `board.ts` must keep agreeing with it,
or the node board offers a tick the launch answers with 400.

**A container's defaults assume a GPU, and one of them is fatal without
one.** `--gpus all` on a machine with no NVIDIA runtime is a `docker create`
that fails outright rather than a wasted flag, so `ContainerDefaults.needs_gpu`
is a per-engine fact (`False` for llamacpp) and `container.create_args` emits
`--gpus` only when it is set. The engine is the container's `--entrypoint`
(PID 1), so the image's own ENTRYPOINT is never run beside it.

**A GGUF is named by its blob, and the node turns that into a path.** derate's
spelling is `hf://owner/repo/file.gguf` (the form that names the exact blob,
so `resolver/gguf.py` can measure its tensor directory). The launch asks every
node's agent for the file's host path once its weights job is done
(`prepare.gguf_container_path`, over `GET /agent/weights/path`), refuses nodes
that hold different snapshots, and renders `-m <container path>` from it --
which is why `adopt.py` reads `-m`. A blob llama.cpp split
(`-00001-of-0000N.gguf`) may be named by any part: `gguf.read_whole` measures
every part, every part is downloaded, and `-m` is always part 1, the only one
llama.cpp loads a split from.

**vLLM serves a GGUF only through vllm-gguf-plugin, and only with its base
repository.** vLLM removed its own GGUF loader (vllm-project/vllm#39583); the
plugin registers `gguf` from `vllm.general_plugins`, compiled against the
image's own torch by `docker/vllm-gguf.Dockerfile` (`docker/README.md` has the
build line and the upstream fix it carries). Whether an image can is the probe's
`gguf` (`imageprobe.py` runs vLLM's own plugin loader first), and
`support.evaluate_runtime` answers from it. vLLM takes a GGUF's config and
tokenizer from `--tokenizer <base repo>` and refuses the file without one, so
`ModelShape.base_model` is read off the hub's `base_model:quantized:` tag (the
header names only the quantizer) and `prepare_node` downloads that repo's
`TOKENIZER_PATTERNS` -- never its weights -- beside the GGUF, because the
container is offline. The flag, the patterns and `gguf_refusal` live in
`Drate_infrince/engines/vllm/gguf.py`, which refuses a local file, a GGUF with
no single base, and more than one rank (vllm-gguf-plugin#156: TP splits
quant blocks), in `/api/plan` and at launch alike. Every GGUF on vLLM also gets
`--language-model-only` (`gguf.TEXT_ONLY`): vLLM builds the vision tower the
base config declares, 0.87 GiB the gate does not charge, on unsloth/Qwen3.8-27B
(`qwen35`, mapped to `Qwen3_5ForConditionalGeneration` in
`GGUF_ARCHITECTURE_NAMES`), which still loads 3% over its file size. The plugin
also REFUSES that model unless a `*mmproj*.gguf` sits beside the backbone, and
the container cannot fetch one, so the resolver records the one the plugin
would pick (`ModelShape.gguf_projector`, `gguf_names.projector_beside`) and a
vLLM launch downloads it with the GGUF; the flag keeps it unloaded. The first
Spark run passed only because a projector was already cached there -- a clean
AGX cache is what failed. Measured on a Spark:
Qwen3-0.6B Q8_0 READY in ~90 s through derate, 0.61 GiB of weights against
the gate's file-size charge, and a two-part split named by part 1 loaded
whole. A hub GGUF used to read "no architecture on record" on every runtime
-- cached under `hf://`, looked up without it -- which also hid that the plan
route never held a planner-chosen node to `placement_refusal`.

**A RESOLVED id has no scheme, and two functions tested for one.** This is the
bug the paragraph above was describing while not doing, found 2026-09-11 the
first time anything actually launched llamacpp here. `hf://owner/repo/file.gguf`
is what an operator passes; `ModelResolver.resolve_gguf_full` sets
`name = f"{repo}/{filename}"` and the scheme is GONE from `shape.model_id` --
which is exactly what `manager.launch` and the renderer are handed. So
`llamacpp_model_refusal` read every legitimate hub GGUF as a local path and
refused it ("that is a path to a file on this machine"), and the model-spec
translation of the day declined to translate and handed the launcher a
three-segment id naming a repository that does not exist. One root cause,
two symptoms, so one predicate
-- `flags.is_hub_gguf_blob` -- and it is narrow on purpose: the thing it must
not swallow is a genuine local path, which also ends in `.gguf` and also has
slashes. The leading sigil is the whole distinction. Test both spellings of any
id function on this path; the `hf://` one alone is what shipped.

**`llama-server` is not on PATH in the image derate defaults to.** The CUDA
builds have it at `/usr/local/bin`, which is why a bare binary name looks
right -- but derate deliberately does not default to one of those (they link
libcuda, and this runtime exists for machines with no CUDA). The upstream CPU
build `ghcr.io/ggml-org/llama.cpp:server` puts it at `/app/llama-server`, as
the ENTRYPOINT, NOT on PATH -- and derate replaces that entrypoint with the
engine binary itself. So the rendered command died with `llama-server: not
found`. `ContainerDefaults.path_env` for llamacpp prepends `/app` to a
standard PATH, rendered as `PATH=` in the env file, so pointing
`DERATE_LLAMACPP_IMAGE` at a CUDA image with the binary elsewhere still works.

**The llamacpp path cannot be exercised on this estate, and that is two
constants stacking rather than a bug.** `placement_refusal` refuses a host-pool
runtime on a machine that HAS a GPU (an accounting refusal -- see above), so it
can only go to `connor-pi`; the Pi has 1.9 GB of RAM, `cpu_host_reserve` floors
at 1 GiB and `FRAMEWORK_OVERHEAD` is a flat, runtime-blind 1 GiB
(`contracts/constants.py`), so its live budget is ~348 MiB and no GGUF of any
size is ever approved. A CPU node needs ~2 GiB free before the gate will pass
anything. `FRAMEWORK_OVERHEAD` is a frozen contract and describes a CUDA
runtime, not llama.cpp; making it per-runtime is a contract change and is
therefore announced, never done to unblock a test.

**A KV cache has a WIDTH and a CAP, and both have to travel.** The fit gate
halves `kv_bytes_per_token` for `fp8` (`fit/kv.py::KV_ELEM_BYTES`), approves a
context on that basis, and hands the launch the halved byte budget through
`--kv-cache-memory-bytes`. Until 2026-09-10 the width itself went nowhere:
the vllm command had no `--kv-cache-dtype`, and a knob whose flag is absent
from the renderer is dropped in silence. So a request for fp8 sized narrow,
budgeted narrow, and then ran
fp16 -- the budget honoured, so no OOM, no error, and half the approved
context served with nothing on screen to say so. Latent only because
`settings.default_kv_dtype = "fp16"` made gate and engine agree by accident.
`render_kv_cache_dtype` now renders it and `kv_cache_dtype_refusal` refuses it
on an engine whose spec has no such flag, the way `speculative_refusal`
and `graph_capture_refusal` already do -- and this one has to refuse rather
than drop, because the caller has ALREADY been handed a verdict computed at
that width. `VLLM_KV_CACHE_DTYPES` was read off the pinned image's own
`CacheConfig`, not off a changelog; `int8` and `uint8` are priced by the gate
and cannot be served, so they raise. The invariant is in
`tests/unit/test_integration_kv.py`: a dtype the gate prices at anything other
than two bytes must produce a flag or an error, never silence.

**`gpu_memory_utilization` is a claim on the whole device, not a limit.** vLLM
refuses to start unless that share of the GPU is *free*, then fills it with KV
cache. A constant therefore asks for the same slice of the machine for a 0.5B
model as for a 120B one, and fails outright on any node with neighbours --
which is how every launch here died at startup while the fit gate's own record
said `fits`, basis `live`, 1.8 GiB into 24.0 GiB. `deploy/utilization.py`
derives it from `fit.breakdown.total`, capped by what is free and by
`DEFAULT_GUARDRAIL`. The denominator is the live sample, because that is what
the runtime divides by.

**A dead engine is a dead container, and that is by construction.** The
engine is PID 1 (`--entrypoint`), so its exit is the container's `die` event,
which the node agent's one `docker events` subscription turns into
`state="exited", exit_code=N` in its workload table; `Launcher.is_running` is
a dictionary read of that table over HTTP, three-valued (an unreachable node
is `None`, never `False`, and a node whose docker is down answers 503
`docker_unavailable`, which is `None` too), and the head rank decides. The
runtime's own `EngineCore failed to start.` still marks the phase fatal
(`engines/vllm/__init__.py::MARKERS`), and the log is `docker logs -f`
followed into `data_dir()/workloads/<id>/r<rank>.log` on the node -- streamed
to the coordinator through `GET /agent/workloads/{id}/logs?follow=1`, which is
subscribed to, never polled. This paragraph is the home of that fact;
`deploy/README.md` and `Drate_infrince/README.md`'s invariant 4 point here.

**Cross-node data parallel is a flag set, not a launcher version.** Handed
`--enable-expert-parallel --data-parallel-size 2`, vLLM 0.28.1rc1 parses both,
starts its DP coordinator, and serves (`system_fingerprint` ends `-dp2-ep`).
`engines/vllm/command.py` renders `--nnodes/--node-rank/--master-addr/
--master-port` (`--headless` off the head) and the `--data-parallel-*` four
from `cluster.plan_ranks`, with the rendezvous ports chosen by the head node's
agent; every rank is posted in one fan-out, because torch's TCPStore client
retries until its own timeout. The sparkrun-era version gate for this
(`data_parallel_refusal`, fixed upstream in sparkrun 0.3.7) is gone with it.

**The deployment handle is `workload_id`, and a record with `cluster_id` is
from before the cutover.** Store schema 4 writes `{workload_id, port,
head_host, hosts, ranks, image, image_id, engine_version, rendezvous}`;
`manager._evidence` detects a schema-3 handle (`handle.cluster_id`,
`sparkrun_*`) and marks the record FAILED with
`deploy/legacy.py::sparkrun_cutover_error`'s sentence naming the containers
to `docker rm -f`. Delete that file and the branch once no such record exists
under `data_dir()/deployments` on any installation you care about.
`runtime.identity.cluster_id` -- the registry's cluster id -- is a different
fact and stays.

**An engine's image is a pinned, proved release, never a tag somebody typed.**
`Drate_infrince/engines/<name>/releases.json` is the per-engine release
catalog (one row = one image for one platform: os, arch, accel, a compute-
capability range; an operator adds rows under `data_dir()/engines/<name>/
releases.json`), `platform.derive` turns a `NodeProfile` into that key
(`linux/arm64/cuda/12.1`) or into the refusal -- an agent that reports no
architecture is refused, not guessed at, which is what the old per-architecture check used
to do -- and `images.image_source` is the one rule: `DERATE_<ENGINE>_IMAGE`
(a developer's override, bypasses everything), else the current pin when it
was verified on this platform, else the first catalog row. A pin is written
by `pinjob.PinJob` (`POST /api/engines/{engine}/pin`, Settings -> Engines)
and only after every matching node pulled the image and one node per
platform ran `verify_image`: the image's version and model registry, and its
own argparse table held to every flag `RENDERED_FLAGS` can emit -- an image
missing `--kv-cache-memory-bytes` is refused by that sentence and
`engines.json` is untouched. `python3 -m tests.Drate_infrince --image REF
--engine vllm --origin http://localhost:18xxx` is the same check run ahead
of a pin (`POST /api/engines/{engine}/verify`). `engines.json` keeps current
and previous per engine; rollback is the previous row through the same job.
A launch records the pin's `engine_version` in its handle (`GET
/api/deployments` shows it per row) and keys its compile cache by it. A tag
that lives only on a node -- the vllm-audio and tts images here -- answers
`denied` to a pull; the job then verifies the copy the node holds rather
than failing, so this estate's only matching rows stay pinnable.

**"DGX Spark" is an external name.** The project renamed `sparkplane` ->
`derate` on 2026-09-07 as a hard cut, and "Spark" is the hardware. Grep for
`sparkplane`, never for bare `spark`.

**GB10 unified memory: `nvidia-smi` reports aggregate memory as N/A.** Only
per-process accounting works, which is why the container runs `--pid=host`. The
static ceiling overstates what is available by roughly 10x because the OS shares
the model's pool -- never present it as headroom.

**Platform questions are answered with evidence, not `platform.system()`.**
The probe runs `nvidia-smi` and reads what comes back; `detect_bridge_networking`
looks at the interfaces; the host readers fall through when `/proc/meminfo` is
not there, not when the OS has a particular name. A name test is wrong inside a
Linux container on a Mac, under WSL, and on a hardened `/proc` — all cases where
the Linux path still works and should still win. The two exceptions are
deliberate and commented: `fsutil` tests `hasattr(os, "fchmod")`, and `procs.py`
refuses the kill verb off POSIX because `os.kill` there terminates what it is
asked to probe.

**`/data` is not a default any more.** `derate/core/backend/core/paths.py::data_dir()` is
the single resolver: `DERATE_DATA_DIR`, else `/data` when writable, else the
platform's application-state directory. Eleven modules used to re-type the
fallback, and off Linux every one of them failed into a `log.warning` — which
added up to a coordinator that regenerated its cluster token on every restart.

**The logs are one folder, and `proxy.log` is not a grep of `node.log`.**
`derate/core/backend/core/logfiles.py` writes both into `paths.py::logs_dir()` --
`DERATE_LOG_DIR`, else `<project root>/logs`, next to the code rather than
under `data_dir()` like everything else in `paths.py`. In the image that root
is `/opt/derate`, which is a layer and *not* the `derate:/data` volume, so a
deployment that wants logs to survive `docker rm` sets
`DERATE_LOG_DIR=/data/logs`. The narrow file is filtered at the *handler* because a
traceback's continuation lines carry no logger name: `grep gateway.proxy
node.log` keeps `forward failed` and drops the exception under it. Add a logger
to `PROXY_LOGGERS`, never a second file. An unwritable folder is a warning and
no handlers -- this never fails a startup -- and the redacting filter is on the
handler, not on a logger, because the loggers it covers are `gateway.*` and a
`logging.Filter` on a logger is never consulted for another one's records.

**Unsloth Studio is AGPL-3.0-only.** Read it as a spec, reimplement, never
vendor.

**`tts` is a runtime like the other two, and its architecture list is a claim
about `derate/core/backend/models/runtimes/tts.py`.** A name belongs in
`TTS_ARCHITECTURES` once somebody has run that checkpoint through that server,
never because the model card says TTS -- the server calls exactly
`processor(...)`, `generate() -> codes`, `decode_audio(codes)`, and a
checkpoint whose remote code answers something else is a launch that clears
every gate and dies at load. Its binary is `python3 -m
control_plane.runtimes.tts`: that module name is an interface every tts image
already built on a Spark answers to (`docker/tts.Dockerfile` copies the
source back to that path), so it does not follow the package when the source
moves.

## The UI's URL scheme

Added 2026-09-07. The path names the screen (`/dashboard`, `/models`,
`/cluster`, `/chat`, `/apps`, `/usage`, `/settings`, plus `/setup`, which is
a real destination and off the nav) and that screen's own subject
(`/models/<model id>`, `/usage/requests/<id>`, `/usage/keys/<id>`); the query names what is selected (`?node=`, `?link=`,
`?dep=`, `?open=node:spark-01`, `?open=app:hermes`, `?ctx=`/`?seq=`, and `/usage`'s own `?win=`). `/usage`'s pane
(Overview, Requests, Rate limits, Keys) is a path segment, `Route.sub`; the old `/spend`, `/keys` and
`/requests` paths are parse-only aliases since 2026-11-18, rewritten to `/usage...`.
`/settings`'s section (`/settings/connection` ... `/settings/about`, `SETTINGS_SUBS`)
is a path segment too, `Route.section`, and always spelled out -- a bare
`/settings` opens Instance when `?node=` is set, so omitting the default would
not round-trip. `derate/core/frontend/src/state/
routes.ts` is the scheme -- pure, verified by `router.check.mjs` --
`router.tsx` is the provider, and `selection.tsx` reads and writes it so no
call site knows a URL is involved. Selecting replaces, opening pushes. Details
and the reasoning are in `derate/core/frontend/README.md` under **URLs**.
`/usage?dep=<served model or deployment id>` opens Rate limits and canonicalizes
to `/usage/rate-limits?dep=…`. That pane separates live cooldowns from the
durable 429 request log. `?provider=` and `?target=` narrow attribution;
Requests also accepts them and `?status=429`. New upstream failures retain
sanitized reasons and retry delays in `attempt_chain`, including logical
429s received after a translated stream's HTTP 200 headers were sent.

This list said `/storage` and did not say `/setup`. Storage has never been a
destination -- `tabs/storage/*` is four cards composed inside `SettingsTab`
-- and a `Dest` that is not in `SEGMENT` parses as the dashboard and renders
`/undefined`, silently, which is why `router.check.mjs` now walks the whole
`Dest` union rather than a hand-kept list of paths.

`/speech` existed briefly as the only way in the product to send
`POST /v1/audio/speech`, on the argument that the chat picker filtered audio
models out and so a TTS deployment was visible everywhere and reachable from
nowhere. That filter was removed instead: the chat picker now lists every
modality, `ChatTab` posts to the endpoint the picked row advertises (text and
embedding to `/v1/chat/completions`, a speech row to `/v1/audio/speech`), and
the composer grows a voice/format pair or a file chooser to match. `/speech`
was retired on 2026-09-08 once it had nothing left that `/chat` did not
already do.

## This box

- The live coordinator is **one** process on **:8088** (agent :18081,
  `DERATE_UI_DIR=/home/connor/derate/derate/core/frontend/dist`, data in `/home/connor/derate-data`,
  logs in `/home/connor/derate-data/logs`), started from the repo root as
  `PYTHONPATH=derate/core python3 -m backend.node`. A process started before the
  2026-11-30 move to `derate/core/` runs `python3 -m control_plane.node` against
  `ui/dist`; its next restart needs both new values or it will not import, and
  `vite build` output stops reaching it until then. Never start a second process on the
  same data dir: each keeps its own audit row count, so `logs/audit/HEAD` names
  whichever wrote last and the chain stops verifying. `/tmp/derate-live` is the
  retired copy and `/home/connor/derate-evidence-20261118T222901Z` the
  pre-move evidence snapshot (checksummed in `SHA256SUMS`); start nothing on
  either. `:8080` is somebody else's. Boot test instances on **18xxx**.
- `npx vite build` is live on :8088 with no restart, *if* `DERATE_UI_DIR` still
  points at `derate/core/frontend/dist` -- read it off `/proc/<pid>/environ` and confirm with
  `curl -s localhost:8088/ | grep -o 'assets/index-[^"]*\.js'`. Equal hashes is
  the only proof.
- Server-side changes do need a restart. A process built from PR #29 on exits
  on SIGTERM: `kill PID`, then wait for `[ -d /proc/PID ]` to go false. It
  gives open connections `SHUTDOWN_GRACE_S` (30 s) and then runs the
  gateway's lifespan shutdown, which flushes the audit and security-event rows
  and closes the stores. A second `kill PID` aborts every open connection and
  exits at once. `kill -9` only if it is still alive after that: it skips the
  lifespan shutdown, so the last minute's folded security counts are lost.
  A process from before PR #29 does **not** exit on SIGTERM. It closes the
  listening socket and stays alive on its established connections, and the
  browser here comes in through VS Code Remote-SSH port forwarding, which keeps
  its keep-alive connections open. On 2026-11-18 the old process answered the
  operator's browser for 40 minutes after a "restart", running the old code,
  while the new one served nothing. For one of those, `kill -9` after the port
  frees, always. Either way `[ -d /proc/PID ]` is the check, not `ss -ltn`.
  Never `pkill -f backend.node`: the pattern matches the agent's own
  shell.
- **The tts image is not published, and is faked by a local tag.**
  `Drate_infrince/flags.py` defaults the `tts` runtime to
  `ghcr.io/pizzaman213/derate/tts:latest`, which does not exist in the
  registry -- five launches died on `manifest unknown` before anyone noticed.
  It is built from `docker/tts.Dockerfile` on each Spark against that node's
  local `sparkrun-eugr-vllm:latest` base (only the pip layers are new bytes)
  and then **tagged with the ghcr name locally**, which is the same trick the
  vllm-audio default relies on. `DERATE_TTS_IMAGE` also works and is one
  restart away from being lost -- it was, at 22:58 on 2026-09-07, and the next
  launch went straight back to `manifest unknown`. Prefer the tag. Publishing
  the real image is the actual fix and has not been done.
- **Peer Claude sessions edit this checkout at the same time.** Files change and
  are deleted under you; `npm run build` will fail on somebody else's in-flight
  type error in a file you never touched (`npx vite build` bundles without
  typechecking, so you can still tell your breakage from theirs). Before
  declaring UI work done, grep for a marker unique to your edit rather than
  trusting that typecheck passed.
- **Commit with explicit paths only.** A directory-scoped `git add` sweeps a
  peer's uncommitted work into your commit; it has happened more than once.




Dont commit to git or ask unless I ask`s

## Pull requests

**A PR that changes the UI carries pictures of it.** Anything under `derate/core/frontend/`
that renders differently -- a new control, a changed screen, a new state --
gets one image per changed screen or state in the PR description before it is
merged, taken from a running build of THIS branch (a throwaway coordinator on
18xxx, never the live :8088). Crop or navigate to the part that changed; a
full-page shot of the dashboard for a change in Settings → Providers shows the
reviewer nothing. Show each state the change adds (an error row, a warning, a
disabled row), not only the happy one. `npm run screens` captures every
destination; for a pane or state it does not reach, drive Playwright the way
`src/shell/screens.check.mjs` does.

Attach them with

```bash
.github/scripts/pr_screens.sh <pr-number> shot1.png shot2.png
```

which commits the images to the orphan `pr-screens` branch -- never the PR's
own branch, so merging carries no binaries into `dev` -- and replaces the
`Screenshots` section of the PR description with SHA-pinned links. Re-run it
after a UI change to the branch; it replaces the section rather than adding
another. A PR with no UI change says `No UI change.` in that section
(`.github/pull_request_template.md`).

## Design pack

The design pack -- tokens, icons, component registry, specs, UI guardrail
checks, the code graph and the omp tooling -- lives in `.omp/` and nowhere
else. `.omp/RULES.md` is sticky and binding in every session: check the pack
before creating, add to the pack first, register and test what you add.
`cd .omp && npm run check` is the UI design gate (`ui:check` alone skips the
pack's typecheck); `.omp/README.md` is the index of every file and script.

**Every task ends with `cd .omp && npm run validate` and an independent review.**
`.omp/rules/validation.md` says which reviewer agents run on the diff
(`duplication-reviewer` and `repo-steward` and `breaker` always, run together in one parallel batch, `design-reviewer` for UI, `security-reviewer` for
auth and keys) and that each finding is fixed or answered in the report. The
verifiers inside it need `DERATE_CHECK_ADMIN_USER`/`_PASSWORD` set, or they skip and
the gate reports them red. Enable the push gate once per clone with
`git config core.hooksPath .githooks`.
