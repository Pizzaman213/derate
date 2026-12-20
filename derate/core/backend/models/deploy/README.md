# deploy

Turns an approved plan into a running backend through derate's own launcher
(`../Drate_infrince/`), watches it, and tears it down. It launches nothing the
fit gate refused, it renders the exact argv before it runs it, and every phase
a person sees during a twenty-minute launch is a line one of two programs
actually printed or a reading the launcher made about its own work.

Four rules the package exists to enforce, and they are `manager.py`'s own list:
the fit verdict gates every launch and its refusal is carried unedited; one
node runs one copy of a model; illegal transitions raise rather than being
corrected; and memory pressure sheds load, never kills.

## Layout

Sizes are not kept here -- `wc -l` is the source, and `.omp/line-budget.json`
is the ceiling.

| File | What it owns |
|---|---|
| `manager.py` | `DeploymentManager`: the FSM, the launch worker, the health and memory watch, `reconcile()` |
| `legacy.py` | `sparkrun_cutover_error`: the one sentence a schema-3 (pre-cutover, `handle.cluster_id`) record gets at reconcile |
| `progress.py` | which of the four slow steps a launch is on, from the engine's own literal markers |
| `../Drate_infrince/flags.py` | the render_*/refusal functions (moved out of this package; the engine table itself is `../Drate_infrince/engines/`) |
| `stub.py` | the day-0 manager: same FSM, same events, nothing launched |
| `store.py` | one atomic JSON file per deployment, plus its launcher handle (schema 4) |
| `health.py` | is the backend answering -- and is it ours |
| `events.py` | the thread-safe fan-out bus, drop-oldest for slow subscribers; the event names and `OPERATOR_STOP_REASON` |
| `utilization.py` | `--gpu-memory-utilization` derived per deployment, not a constant |
| `__init__.py` | the export surface: both managers, the events, the errors |
| `fsm.py` | the transition table. Illegal transitions raise |
| `adopt.py` | a serve command line back into the pieces a `Deployment` needs; `workload_id_from_container` |
| `autoadopt.py` | the 30 s scan that adopts a labelled container no record holds |
| `reap.py` | the operator's survey of what derate left running; dry run by default |

## `manager.py`

`DeploymentManager.launch(shape, plan, fit, runtime, ctx, max_seqs, ...)`
refuses, renders, runs, and returns the moment the deployment is `LAUNCHING` --
a 120B model takes minutes to load and readiness is settled on a worker thread.
`WONT_FIT` starts nothing: not a subprocess, not a recipe file. It emits
`launch_refused` and raises `LaunchRefused`, whose `str()` is the fit gate's
reason character for character.

Everything unsafe is checked before a record exists. `check_identifiers` and
`check_extra_args_safe` (both in `Drate_infrince/command.py`, the module that
builds the argv they protect) run synchronously in `launch()` and again inside
`synthesize()`, because without the first pass a malformed `model_id` produced a
`LAUNCHING` deployment that only failed when the worker thread reached
`synthesize()` several steps later -- reported as an ordinary launch failure
rather than a refusal.

`DuplicateDeployment` carries `clash="model"` or `clash="served_name"` and
explains itself in the sentence: a second copy of a model on one node shares
unified memory the gate budgeted for one, and a second deployment answering to
one served name leaves two things to stop and no way to tell which served a
reply.

`stop()` waits for confirmation, and `is_running()` being three-valued is what
makes the wait honest -- "confirmed" means an explicit `False`, never merely the
absence of a `True`. Unconfirmed after `stop_confirm_timeout_s` it escalates to
the node agents (`_kill_through_agents`, `include_local=True`, because on a
single-Spark cluster the workload is on the coordinator's own node), then lands
in `STOPPED` with a `last_error` naming the cluster id and hosts and a
`stop_escalated` event. A stop during `LAUNCHING` has no FSM edge, so it tears
the container down and lands in `FAILED` with a `last_error` saying this was a
request rather than a crash -- orphaning a workload because the diagram lacks an
arrow is worse than the labelling question.

`_launch_utilization` divides by the node's **live** total, not
`profile.total_memory`, because the live sample is what the runtime itself
divides by; the tightest node in the plan decides, since one flag covers them
all. `_check_memory` divides by `profile.addressable_memory` and says why: on
GB10 addressable (119.7 GiB) is about 7% below the 128 GiB nameplate, so the
nameplate under-reads pressure by that much and this watch and the gateway's
admission controller would trip at different real occupancy.

`_probe_backends` probes serving deployments concurrently on plain daemon
threads, up to `MAX_PROBE_WORKERS` (64) at once; past that the `_probe_offset`
cursor rotates which window gets probed each tick, and the source says out loud
that `DEATH_BOUND_S` stops being provable by construction there -- an accepted
limit rather than an unbounded thread pool. A `ThreadPoolExecutor` was rejected
outright: its shutdown defaults to `wait=True` and blocks on a genuinely stuck
worker whatever timeout a future was given, which is the exact hang the method
exists to bound. Serial probing was worse than the arithmetic suggested -- with
`MIN_PROBE_TIMEOUT_S` (0.25) flooring a per-deployment share, the *sum* across
deployments grew without bound past six watched (16s at six, 30s at twenty,
against a `DEATH_BOUND_S` of 15.0). Each
thread also gets a hard join deadline, because a probe's timeout bounds each
socket operation and not the call's wall time.

`_allocate_port` counts its own records and hands the launcher a START hint,
never a port: the node that will bind it answers `GET /agent/ports/free?start=`
and its answer is what the handle and `backend_url` store. The counter knows
only what this control plane started; the node sees everything on the machine,
which closes the `Errno 98` gap a coordinator-side bind check could not.

`reconcile()` is the only place a state is set without an FSM check, once per
record, and `_evidence` chooses it. Three branches are load-bearing. A healthy
port serving a *different* model returns `FAILED` with the probe's own sentence,
because leaving it `LAUNCHING` keeps the url, the ready-waiter keeps finding the
stranger, and the next restart re-adopts it. A record with no workload id is
`LAUNCHING`, not `FAILED`: it is the youngest record there is, and reading it as
dead reported "launch did not survive the control plane restart" about an
engine that was alive and still loading -- observed on the live box, leaving
an orphan holding GPU memory on a machine whose aggregate memory reads N/A.
And `running is None` -- a node agent could not be asked -- adopts as
`LAUNCHING` with a reason saying so, because absence of evidence is not evidence
of death.

`handles()`, `progress()` and `log_tail()` sit deliberately off the frozen
`DeploymentPort` and the gateway reaches all three through `getattr`, so a port
without them degrades to "nothing attributable" / "no phase reported" / "no log"
rather than a 500. `progress()` reports only `LAUNCHING` records: a phase left
over from how a serving deployment got there would be a stale sentence rendered
as a live one.

`LOG_TAIL_LINES` is 300 and was 60. A real failed launch here ended
`RuntimeError: Engine core initialization failed. See root cause above.` with
the root cause -- a `ValueError` about GPU memory -- some 40 lines further back,
past the tail. A traceback that tells you to look above is worthless if the
buffer starts below it, and this is one transfer per launch rather than a poll.
`LOG_BUFFER_LINES` (500) is the other window and not the same one: it is the
per-deployment ring `log_tail()` serves from, sized to hold a whole vLLM
startup. A `PLANNED`/`LAUNCHING` record answers `buffer` even while that ring
is empty (held behind another launch on its node, or just adopted): it is
being followed, so the free source is the true one, and `none` or `read` there
froze a polling screen or cost a read. Once READY the ring is frozen and
`log_tail` answers `read`: one GET of the node agent's own log file, which
outlives the container, so a crash after READY is read from the node rather
than from a snapshot this process used to take every minute (that timer, its
`serving-logs/` folder and the `snapshot` source are gone).

The launcher's own half of a launch -- the image pull and the weight download
on every node -- reaches the ring as one line per change (`on_output`) and the
phase ladder as a `LaunchProgress` reading (`on_progress`, `source="launcher"`),
both from `Drate_infrince/prepare.Reporter`; no text is parsed for them. The
runtime's own lines still arrive through the log follower, where tqdm's
interleaved bars end every frame in a cursor-up `\x1b[A` with no newline
(`TQDM_POSITION=-1` in the container's env file), so `_note_line` splits each
chunk with `progress.clean_lines` and keeps it through `progress.frame_slot`,
which collapses a frame onto its own bar's last frame through a run of bar
frames only, never above a line printed after it. `_fail_launch` keeps the
agent's refusal as `last_error` under `LAUNCHER_OUTPUT_MARK`, through
`progress.collapse_frames` first.

The handle written after a launch is `{workload_id, port, head_host, hosts,
ranks, image, image_id, engine_version, rendezvous, runtime_api_key}`;
`handles()` projects `{workload_id, port, hosts, engine_version}` for the
callers that match a container back to a deployment. A record whose handle
still says `cluster_id` was written by the sparkrun-era manager (store schema
3): `_evidence` loads it straight into `FAILED` with
`legacy.sparkrun_cutover_error`, which names the containers to `docker rm -f`,
and asks the launcher nothing about it. `_post_mortem` reads every rank's tail
through `launcher.post_mortem` and writes rank 0 first, then `--- rank N on
<host> ---` sections, because a multi-node death is usually written on the
worker that died first.

`_emit_fit_miss` is described in the file as the most valuable telemetry the
system produces: a launch that OOMs after passing the gate means the estimate was
low, so the whole six-term breakdown goes out beside the actual error.

## The launcher lives in `../Drate_infrince/`

This package used to hold `sparkrun.py` (the adapter over the external
`sparkrun` CLI), `recipes.py` (its YAML recipes and the command grammars) and
`flags.py`. All three went with the cutover to derate's own launcher on
2026-12-04. The manager drives
`backend.models.Drate_infrince.launcher.Launcher`, whose surface (`preview`,
`launch`, `is_running`, `logs`, `stream_logs`, `stop`, `post_mortem`,
`version`) and nine invariants are documented in `../Drate_infrince/README.md`;
`OOM_SIGNATURES`, `is_oom`, `backend_origin`, `default_served_name` and
`BASE_PORT` live there too. `is_running` is still three-valued on purpose:
`None` when a node could not be asked, never a hard `False` that would retire
a live deployment. The command grammars (`check_identifiers`,
`check_extra_args_safe`, `check_image_safe`) are `../Drate_infrince/command.py`;
the `render_*`/`*_refusal` functions -- KV dtype, quantization, speculative
config, graph capture, engine options, NCCL env, placement, sharding -- are
`../Drate_infrince/flags.py`, and the engine table they render from is
`../Drate_infrince/engines/` (`EngineSpec`, `ENGINES`, `spec_for`, one
subpackage per engine). Two of them are worth restating here because the
manager leans on them: `sharding_refusal()` answers before a launch what a
single-process engine would otherwise discover during one (TP, PP, EP or DP
above 1 on an engine with `shards=False` is refused, because a `tts`
deployment handed TP=2 passes the fit gate, commits two machines, starts one
server and sits in `LAUNCHING` until the health timeout), and
`engine_options_refusal()` names the first `EngineOptions` field an engine's
`engine_options_supported` does not include rather than dropping it, because
the verdict was computed with it.

**Each step of a launch has its own clock.** `adapter.launch` bounds the image
pull and the weights by `launch_timeout_s`; `_wait_for_ready` gives the engine
`ready_timeout_s` from when its container exists, and the refusal says "of its
container starting". One clock for both stopped Nemotron 3 Super on 2026-12-15:
19 of its 30 minutes went to the download and it was still loading.

## `progress.py`

`from_runtime_log(text, markers)` classifies container-log text into
`PHASES = ("preparing", "downloading", "loading", "starting", "serving")` and
returns a `LaunchProgress` whose `status` is the program's own line, passed
through; the launcher's own phases (the pull, the download) arrive ready-made
from `Drate_infrince/prepare.Reporter` with `source="launcher"`, so there is
no launcher marker table any more. `advance()` folds a reading into the
current one, forwards only.

**Nothing here invents a number or a sentence.** An unrecognised line changes
*nothing* -- the phase stands and the previous sentence stands -- because the
newest line is not necessarily the current activity, and treating it as such puts
a stack-trace fragment or a tokenizer warning on screen captioned as progress.
`advance()` also refuses to walk the phase backwards: a log tail is a window, not
a stream, and a slow poll can return an older marker than the one before it.
Within a phase the newest sentence always wins, so "5/11" replaces "3/11". A
`fatal` reading is the one thing the ladder never holds back -- it does not say
where the launch has got to, it says the launch is over -- and `from_runtime_log`
scans every line for a death before it classifies anything, so a shard count
printed after the traceback does not undo it.

**The only `fraction` that exists comes from a program counting itself.**
The engine's `Markers.shards_re` reads the checkpoint loader's own `5/11`;
`_FETCHING_RE` reads huggingface_hub's `Fetching 16 files: 19%`. `eta_s` is
tqdm's own remaining field, never computed here. There is no fraction and no
ETA for the image pull, the compile or the graph capture, because none of them
reports a total, and a bar filling at a rate this file made up gets planned
around.

`Markers.fatal` is read *before* any progress marker, and each engine's list
is deliberately short. vLLM's (`engines/vllm/__init__.py`) is two lines from
`run_engine_core`'s except block, the `RuntimeError` the API server raises when
the core is gone, and the frame `File "/usr/local/bin/vllm"`, which is what a
config error that no handler caught prints on its way out (that is the marker
that catches a `max_model_len` past the model's `max_position_embeddings`,
rejected inside `create_engine_config` before `EngineCore` ever forked); tts's
(`engines/tts/__init__.py`) is a verbatim copy of `runtimes.tts.FATAL_MARKER`,
a copy rather than an import because nothing outside a model container may
import that module, and `tests/unit/test_tts_runtime.py` asserts the two
strings match. "Looks like an error" is not the bar; "this line means the
process is on its way out" is.

The engine marker tables live with each engine
(`../Drate_infrince/engines/<name>/__init__.py::MARKERS`), cited to the launch
they were read from. SGLang's markers are absent rather than guessed, because
that image is not on the box this was written on.

## What the manager hands the launcher

**Every engine requires a per-deployment key.** The engine listens on `0.0.0.0`
on the host network, so `DeploymentManager.launch` mints `secrets.token_hex(32)`,
keeps it in the record's persisted handle (never on `Deployment`, so no
serializer can reach it) and the renderer puts it in the container's env file
as `VLLM_API_KEY` / `SGLANG_API_KEY` (plus `--api-key`) / `DERATE_TTS_API_KEY`
-- the env file travels on the `docker create` stdin, so the key is in neither
`docker inspect`'s argv nor the process list. The gateway is the only holder:
`gateway/targets.py` puts it on the LOCAL `RouteTarget`, `proxy.py` and the
voices listing send it, and `health.probe(api_key=)` sends it to `/v1/models`.
vLLM's middleware guards `/v1`, `/v2`, `/inference` and `/cohere` only
(`vllm/entrypoints/serve/middleware/authenticate.py::GUARDED_PREFIX`, read out
of the pinned image), so `/health` and `/metrics` stay open. A deployment
launched before keys existed has none and is called without a header. Launch
output is still scrubbed of the key before it is kept (`_scrub_key`), because
SGLang's `--api-key` is on its command line.

**The approved revision is the one that runs.** A 40-hex `revision` appends
`--revision --code-revision --tokenizer-revision` (vLLM) or `--revision`
(SGLang, tts) and nothing otherwise (logged as unpinned), so remote code, when
it is trusted, is the code the resolver read, not whatever `main` is at launch.

**Remote code is on by default** (the operator's choice, 2026-12-20; it was
opt-in before). The launch body's `trust_remote_code` is true unless it says
false, which runs the repository's own Python in the engine's container. The
page and `relaunch.py` always send the value, so a launch that had it off stays
off across a restart. `launch(..., trust_remote_code=True)` adds `EngineSpec.trust_remote_code_arg` as one of the pins
rendered LAST, on the generated and the custom command alike;
`check_extra_args_safe` refuses the flag as an `extra_args`/`custom_command`
token, so the only way to set it is the field the `deployment_launched` audit
row records. The resolver says which repos need it: `Resolution.remote_code`
and a warning naming `auto_map` or the repo's `.py` files. A model that needs
it and was launched without it fails at load. The page's "Trust remote code"
box shows only for a repository that ships code, and starts ticked. Every launch also records `image` (the
reference run, env override included), `image_id` (what the head node's agent
reports for it) and `engine_version`.

**Speculative decoding is one generated flag.** `launch(..., speculative_tokens=N)`
(0..8, vllm only, refused otherwise before any record exists) renders
`--speculative-config {"method": "mtp", "num_speculative_tokens": N}` as one
argv token after the KV argument and before `extra_args`. It is generated, so
it never meets `check_extra_args_safe`. `custom_command` replaces the generated
flags, this one included. The plan charges the MTP module
(`param_breakdown["mtp"]`) that the resolver otherwise excludes.

**Containers are not privileged, and the engine's environment is only what the
renderer wrote.** `../Drate_infrince/container.py` emits `--cap-add IPC_LOCK
--security-opt no-new-privileges`, never `--privileged`, and the env file is
built from the render alone: no `DERATE_TOKEN`, provider key or
`DERATE_SECRET_*` can reach a model container.

## Second-pass pieces

- `relaunch.py::launch_request_from(dep)` -- the `POST /api/deployments` body
  that reproduces a record, absent keys omitted. `restart.py`'s crash relaunch
  uses it (it used to send four keys and drop `kv_dtype`, `dtype`,
  `speculative`, `served_name`, `enforce_eager` and `trust_remote_code`).
- `manager.preview_launch` -- the launch's refusal block (`_refuse`), derived
  utilization, kv bytes and NCCL env, and the rendered argv for a
  throwaway record that is never stored. Backs `/api/plan/command`.
- `manager.set_lifecycle` and `stop(..., reason=)` -- the reason rides the
  STOPPED `state_changed` event.
- `store.py` encodes `engine_options`, `lifecycle` and `original_window`; a
  record written before they existed decodes to the defaults.
- `_nccl_env_for(..., override=)` merges `engine_options.env` over
  `DERATE_NCCL_ENV`; the request wins.
- `prefetch.py` / `prefetch_worker.py` -- weight download without a launch.
  The worker asks the hub what is still to fetch and refuses before the first
  byte when the disk cannot take it, naming how much to free. A launch's
  download is the same worker, so it is refused the same way.
  `Prefetcher` is the gateway's client of the coordinator node's OWN agent:
  `configure(registry)` (called from the gateway lifespan) builds the one
  client, `_ref()` resolves `registry.local_node_id`, and `start` / `pause` /
  `resume` / `cancel` / `get` / `list` are `POST`/`GET`/`DELETE /agent/weights…`
  with the shapes `/api/downloads` and `/api/activity` already read: a 400 or
  409 from the agent is a `ValueError` carrying its sentence, a 404 is None or
  False, an agent that cannot be asked is a `ValueError` from `start` and an
  empty `list()`. The job body -- one `prefetch_worker` process per job in its
  own session, pause as SIGTERM to the group (SIGKILL after 5 s), resume as a
  respawn that continues `.incomplete` blobs, cancel that never deletes blobs,
  progress as the cache folder's `blobs/` bytes -- is
  `Drate_infrince/weightjobs.py::WeightJobs`, which every node agent runs behind
  `/agent/weights` and which measures the cache it downloads into, so there is
  no cache-mismatch refusal any more. Process-local on the node, not persisted.
  `DUPLICATE_WEIGHTS` names the folders never fetched, the same weights again
  in a format no engine opens (`original/`, `metal/`); the progress total
  leaves them out too.

## `stub.py`

`StubDeploymentManager` fakes the lifecycle with timers: `LAUNCHING` for
`LAUNCH_SECONDS` (3.0), then `READY` with a fake backend url. It is a stub in
exactly one respect -- nothing is launched. The FSM is the same, the refusal on
`WONT_FIT` carries the same reason verbatim, the event names and payloads are the
same on the same bus, and it imports `_Record` and `LaunchRefused` from
`manager.py` rather than reimplementing them. A stub that returns a shape the
real thing does not is worse than no stub.

`simulate_memory`, `simulate_node_unhealthy` and `simulate_backend_death` are the
test hooks: they drive the same `node_severity` bookkeeping and emit the same
`memory_critical` / `node_unhealthy` / `backend_lost` events the real watch
would, so admission control and failover can be exercised before there is a
cluster to exercise them on.

## `store.py`

One JSON file per deployment under `<state_dir>/deployments/`, written through
`_atomic_write` -- `mkstemp`, `fsync`, `os.replace` -- so a half-written file can
never be read back as a deployment. `_path()` filters the deployment id down to
alphanumerics, `-` and `_` and raises `ValueError` when nothing survives, so an
id is a filename and never a path. Records carry the full `ModelShape`,
`ParallelismPlan` and `FitResult`, because `reconcile()` has to hand the gateway
a complete `Deployment` without re-running the resolver, the planner or the fit
gate against a cluster that may have changed shape while the control plane was
down.

The codec is hand-written rather than a dataclass walker: the contracts are
frozen, so the shape is known, and an explicit codec fails loudly when a contract
changes instead of silently dropping a field. `SCHEMA_VERSION` is 2 and
`decode()` defaults `modality` to `TEXT`, so a v1 record still loads -- a record
written before the field existed was necessarily a text deployment, which makes
the default also the truth.

`purge_expired()` deletes `FAILED`/`STOPPED` records untouched for
`TERMINAL_RETENTION_S` (7 days), keyed on mtime because `save()` rewrites the
file on every state change. `delete()` had no caller, so terminal records
accumulated forever and were reloaded into memory on every restart.
`load_all()` skips an unreadable file with a warning: one bad record must not
stop the control plane adopting the deployments that are still running.

## `health.py`

`probe(backend_url, *, timeout=3.0, expect_model=None)` returns
`(healthy, reason_when_not)`. `HEALTH_PATHS` is `("/health", "/v1/models")` --
both runtimes serve health at the origin, not under `/v1`. urllib rather than
httpx so the probe has no dependency of its own and runs from a watchdog thread
with no event loop.

**Answering is not the same as being ours.** A 200 says a server is there, not
that it is the server we started. `_allocate_port` hands ports out from a counter
and cannot see what a machine is already running, so a runtime somebody else left
on 8100 was adopted as a healthy deployment: the floor drew it ready, routing sent
it traffic, and a request for `Qwen2.5-0.5B-Instruct` came back from a llama.cpp
build serving `ling-3.0-flash`. Nothing could notice, because nothing had asked
the port what it was serving. With `expect_model`, `/v1/models` is consulted
**first** and a mismatch is unhealthy -- falling through to `/health` afterwards
would restore the bug, since a mismatched server answers `/health` perfectly
well.

`_models` reads at most `_MAX_BODY` (256 KiB) rather than to EOF, because this
runs on a watchdog thread against a port that may belong to anything at all and
an unbounded read from a stranger is a hang. `_names` reads three shapes out of
what comes back (`data[].id`, vLLM's `data[].root`, and the top-level `models[]`
Ollama and llama-server emit) and `serves()` is the comparison. `_tail` matches
on the last path segment, so a runtime reporting the repository it loaded is agreeing with
us rather than contradicting us. A port that answers but names nothing readable
falls back to liveness: that is the pre-existing situation, and refusing it would
kill deployments behind proxies that never spoke this dialect. `wrong_model()`
and `_MISMATCH_MARK` keep the distinction greppable in one place -- a dead port
is a deployment to restart, a stranger's port is a deployment whose url is a lie,
and restarting that one just re-adopts the stranger.

## `adopt.py`, `autoadopt.py`, `reap.py`

Three views of one population: the containers the launcher started that this
coordinator has no record for. **Candidates come from the node agents'
workload tables, never from `docker ps` or a container's name.** The launcher
labels every container it starts `io.derate.workload=<dw-...>` (plus
`io.derate.rank`, `io.derate.engine`, `io.derate.ephemeral`), the agent keeps a
table of them fed by `docker events` (`GET /agent/workloads`; `workloads_api.py`),
and the label is the identity the deployment record holds as
`handle["workload_id"]`. The name, `derate-<workload>-r<rank>`, is derived from
the label and nothing parses it back; `adopt.workload_id_from_container` reads
the `workload_id` field off an agent row and refuses anything that is not
`^dw-[0-9a-f]{12}$`.

`autoadopt.ContainerAutoAdopter.scan_once` fans one `GET /agent/workloads` out
to every roster node through `Drate_infrince/agentclient.AgentClient`. A row is
a candidate when it is rank 0, `running`, not `ephemeral`, and its workload id
is not in `DeploymentManager.handles()` -- a set lookup, so a port two nodes
both allocated can no longer alias one node's orphan to the other's record,
which the old port-based dedup did live. The command comes from
`GET /agent/workloads/{id}/command?rank=0` (what docker holds for the
container, since the engine is PID 1 -- no ancestor walk), `parse_serve_command`
turns it back into a shape, and the identity probe (`health.probe` with
`expect_model`) must answer before `manager.adopt(..., workload_id=)` runs.
Every rank parses to the same shape: the multi-node block (`--nnodes`,
`--node-rank`, `--master-*`, `--headless`, `--dist-init-addr`, the
`--data-parallel-*` four) is read past by name. A workload is adopted on the
node its head runs on; nothing on a command line says which other nodes it
spans, so the reconstructed plan does not guess.

`reap.read_containers` reads the same tables (one `ContainerFacts` per workload,
keyed on its head rank, carrying every node that holds a rank of it) and
`classify` keeps its veto order: not the launcher's label, ephemeral, exited
(kept under a live record, whose post-mortem removes it, and kept inside the
readiness window, because FAILED is written before the exit code is read;
reapable otherwise, because nothing else ever would -- the agent's
`workloads/<id>/r0.log` keeps the log), a live record, inside the readiness
window, an unrecognised command,
and last the identity probe -- a backend that answers as itself is never
reaped, with or without a record. `stop_container` is `Launcher.stop(workload_id, hosts=...)`.
The stranded-`tail -f` sweep is gone with the log followers that caused it:
the launcher's logs live under `data_dir()/workloads/<id>/` on the node and
nothing follows them inside the container. `python3 -m backend.models.deploy.reap`
builds its client from the coordinator's own roster in `--data-dir`.

The gateway's `gpu_procs.attribute` and the manager's `_kill_through_agents`
use the same label first: `/agent/processes` rows carry `workload_id` (the
agent joins `containers.workload_ids_for` onto nvidia-smi's list), and
`core/procmatch.matches_deployment(..., container_workload_id=)` matches on it
before falling back to the command line and the port. A `sparkrun_*`-named
container from before the cutover is in no agent's table and is therefore
neither adopted nor reaped; `legacy.sparkrun_cutover_error` tells the operator
what to `docker rm -f`.

## `events.py`

`EventBus` fans out to any number of async subscribers. `subscribe()` is an
async generator yielding from a private `asyncio.Queue` capped at `_QUEUE_MAX`
(512) -- cancel the consuming task to unsubscribe -- and `recent()` replays the
last `_HISTORY` (256) events for a UI that connected after the fact. Producers
are background threads and consumers are asyncio tasks, so `emit()` is
thread-safe and never blocks the producer: `_offer` drops a full queue's
*oldest* event rather than stalling the health watch. The eleven type names --
`STATE_CHANGED`, `MEMORY_CRITICAL`, `FIT_MISS`, `STOP_ESCALATED` and the rest --
are constants
because consumers code against them, not against string literals.

`add_tap()` exists because a subscriber is the right shape for a UI, which can
miss an event and redraw, and the wrong shape for a durable record: the queue
drops its oldest under burst, and the burst is exactly when the events matter. A
tap runs synchronously on the producer's thread and cannot be outrun; the
contract is that it must be non-blocking, and one that raises is logged and
ignored, because recording an event must never break delivering it.

`MEMORY_WARN_FRACTION` is 0.90 and `MEMORY_CRITICAL_FRACTION` is 0.95. Critical
means the gateway stops admitting. Nothing here kills: shedding load is
recoverable, killing a loaded 120B model is not.

## `utilization.py`

`utilization_for(*, needed_bytes, device_total_bytes, free_bytes=None, ceiling)`
derives `--gpu-memory-utilization` per deployment from the fit gate's own
per-node total. **The flag is a claim on the whole device, not a limit**: vLLM
refuses to start unless that share is free *right now*, then fills it with KV
cache, so a constant 0.90 asks for ninety percent of the machine identically for
a 0.5B model and a 120B one.

Three launches in a row died thirty seconds in on the box this was written on:

```
ValueError: Free memory on device cuda:0 (34.26/120.56 GiB) on startup is
less than desired GPU memory utilization (0.9, 108.51 GiB).
```

One of them was `Qwen2-0.5B-Instruct-int4`, which the fit gate had passed
correctly against the live budget -- **1.8 GiB predicted into 24.0 GiB usable,
basis "live"** -- and then the launch asked for 108.5 GiB, because the flag had
nothing to do with any of that. The node was holding 84 GiB in ordinary
neighbours.

Three bounds, in the order they bind: what the plan needs times `REQUEST_MARGIN`
(1.05, deliberately slight -- erring low costs KV cache, erring high costs the
whole launch); what is free times `FREE_HEADROOM` (0.92, covering the moment
between reading the number and the runtime checking it), with unknown free memory
degrading to no cap at all; and `DEFAULT_GUARDRAIL` as the ceiling it always was.
`MIN_UTILIZATION` (0.05) is applied last and deliberately wins over the free cap
on a machine with less free memory than that: nothing can start there anyway, and
the runtime's own refusal names the actual problem where a smaller ask would fail
later and less legibly inside the KV cache allocator.

## `__init__.py`

The import path, and the reason `backend.models.deploy` is imported lazily
everywhere. `from backend.models.deploy import DeploymentManager,
StubDeploymentManager` -- both satisfy `DeploymentPort` plus `reconcile()`,
`preview_launch()` and `events()`, so swapping one for the other changes nothing
downstream. `__all__` is 24 names and nothing downstream reaches into a submodule for any
of them: the eleven event constants plus `MEMORY_WARN_FRACTION` and
`MEMORY_CRITICAL_FRACTION`; `LEGAL`, `SERVING` and `TERMINAL`; the three
exceptions (`IllegalTransition`, `LaunchRefused`, `DuplicateDeployment`); the
types a caller constructs or annotates against (`DeploymentStore`, `EventBus`);
and `probe`. `LaunchError`, `LaunchResult`, `backend_origin` and
`default_served_name` are the launcher's and are imported from
`backend.models.Drate_infrince.launcher`.

## `fsm.py`

The transition table, and the whole of the lifecycle:

```
PLANNED -> LAUNCHING -> READY -> DEGRADED -> READY
                     \         \          \
                      -> FAILED -> FAILED  -> STOPPING -> STOPPED
READY   -> STOPPING -> STOPPED
```

`check(deployment_id, source, target)` raises `IllegalTransition` unless the edge
exists, and the exception names every legal target from where it stands. A
self-transition is a no-op. Illegal transitions are bugs, not conditions: a
manager that "corrects" one hides the bug and ships a deployment record that lies
about what is running.

`DEGRADED -> FAILED` is an adopted deviation from the original diagram, which
drew only `DEGRADED -> READY` and `DEGRADED -> STOPPING`. Forcing a `STOPPING`
detour before a degraded deployment that died outright reached `FAILED` would
misrecord a crash as an operator-requested stop.

`TERMINAL` is `{FAILED, STOPPED}`, `SERVING` is `{READY, DEGRADED}`, and
`PERSISTED` is everything past `PLANNED` -- a `PLANNED` deployment launched
nothing, so there is nothing on disk worth reconciling against.

## The seam with the gateway, node.py and telemetry

`derate/core/backend/serving/gateway/states.py` spells `TERMINAL` and `SERVING` a second time
rather than importing `deploy.fsm`, because `from backend.models.deploy import
fsm` runs the package `__init__` and pulls the manager, the launcher and
the event bus into a request-handling module to obtain one frozenset.
`derate/core/backend/contracts/derived.py` names
`backend.models.deploy.fsm:TERMINAL`, `backend.models.deploy.fsm:SERVING` and
`backend.models.Drate_infrince.engines:SUPPORTED` as canonical, and
`tests/unit/test_single_source.py` fails when the copy stops matching.

- **`derate/core/backend/node.py`** is the composition root and imports lazily inside
  `build_gateway_deps`, so a worker process never pulls the package in. It builds
  the one `EnginePinStore` and `AgentClient`, hands both to the `Launcher` it
  gives the one real `DeploymentManager` as `adapter=` and to the `PinJobs`
  behind `/api/engines`, and asks `Drate_infrince.images.image_source` for the
  image this node would launch (its platform, its pin) to seed the resolver's
  image probe -- because the composition root is the only thing that knows
  which images this build launches.
- **`derate/core/backend/serving/gateway/internal_api.py`** imports
  `Drate_infrince.flags.sharding_refusal` inside the function that needs it, for the same
  package-`__init__` reason, and reaches `handles`, `log_tail` and `progress`
  off the manager through three separate `getattr` calls.
- **`derate/core/backend/serving/gateway/app.py`** calls `deployments.reconcile` as an optional
  startup step, and `_consume_deployment_events` subscribes to the bus.
- **`derate/core/backend/serving/gateway/restart.py`** is a *second* independent consumer on
  the same fan-out, watching `STATE_CHANGED` for a crash and relaunching. It is
  deliberately entirely in the gateway layer and never touches `manager.py`.
- **`derate/core/backend/cluster/telemetry/`** taps rather than subscribes, so a burst cannot
  lose the events worth keeping. `events.py` defines `journal_events` and
  `SOURCE_DEPLOY`, imports `EventBus` under `TYPE_CHECKING` and constructs one
  through a deferred `_new_bus()`; `service.py` is what actually attaches it,
  `journal_events(bus, self.sink, SOURCE_DEPLOY)`.

```python
from backend.models.deploy import DeploymentManager, LaunchRefused

manager = DeploymentManager(adapter, registry, state_dir=data_dir())
manager.reconcile()                       # adopt what is still running
try:
    deployment = manager.launch(shape, plan, fit, "vllm", ctx, max_seqs)
except LaunchRefused as exc:
    refuse(exc.reason)                    # the fit gate's words, verbatim
```

## Things that look like details and are not

**The engine is PID 1 of its container, and its own words are still read
first.** `../Drate_infrince/README.md` ("A dead engine is a dead container") is the home of that
fact and why; what it means here is that `is_running` answers `False` on the
poll after a death (`READY_LIVENESS_EVERY` is 1: the check is a dictionary
read on the agent) while each engine's `Markers.fatal` is still read on every
pass and still wins, because the runtime's own line names what to change and
"backend exited during startup" does not.

**The four slow things are not slow in the order you would guess.** Measured on
a 0.5B launch with image and weights already local: CUDA graph capture 40s+,
python/vLLM import twice (APIServer, then the EngineCore fork) ~26s, image check
and `docker create` a few seconds, cold `torch.compile` 7.5s, and weight load **5.6s**. The
shard-counting progress bar -- the only real fraction in the whole launch --
covers the cheapest step. That is why `Loading weights took` is classified as
`starting` rather than `loading`: it announces that loading *finished*, and the
engine work after it was the least visible part of the launch.

**Expert and data parallel are sent only when above 1.** `engines/render.py`
appends `expert_parallel_arg` only for `plan.expert_parallel > 1` and the
`--data-parallel-*` block only for `dp > 1`, so a single-replica plan's argv
has no parallelism flag it did not ask for and the pin-time flag check holds an
image only to flags a launch can emit.

**The preview is the launch, rendered.** `preview_launch` goes through the same
`_refuse` block, the same derived utilization and KV budget, and the same
`Launcher.preview` renderer as the launch worker, so the argv a person reads
before committing is the argv rank 0 will run -- the port and the per
-deployment key are the two things chosen at launch, and the preview says so
in `notes` and exposes only the env NAMES.

**`RUNTIME_CACHE_DIR` is beside `hub/`, never inside it.**
`registry/modelcache.py` measures and deletes by walking `hub/models--*`, so a
compile cache or a reference voice clip placed inside would be billed as model
weights on the storage screen.

## Failure behaviour

- **A node cannot start a container.** The agent's `POST /agent/workloads`
  answers 409 with docker's own last line; the launcher tears down any rank it
  already started and raises `LaunchError` with that line as `raw`, which
  `explain_failure` turns into `DOCKER_UNREACHABLE`/`IMAGE_MISSING` when it
  recognises it. `is_running` answers `None`, never a false negative, for a
  node that cannot be asked.
- **The fit gate says `WONT_FIT`.** Nothing starts. `launch_refused` is emitted
  and `LaunchRefused` carries the reason unedited.
- **The runtime OOMs after passing the gate.** `is_oom()` tags it, a `fit_miss`
  event carries the whole predicted breakdown beside the actual error, and the
  manager logs the predicted-vs-usable byte counts at `error`.
- **The node agents do not confirm the stop.** Escalate to a process kill
  through the agents, then land in `STOPPED` regardless -- with `last_error`
  naming the workload id, the hosts and the `docker ps --filter
  label=io.derate.workload=<id>` to run, and a `stop_escalated` event.
  A stop that killed rather than exited gracefully still says so, because that is
  where a half-written cache comes from.
- **An operator stops a deployment that is still LAUNCHING.** There is no
  LAUNCHING -> STOPPING edge, so the record lands in FAILED -- with
  `events.STOP_DURING_LAUNCH_ERROR` as `last_error` and
  `events.OPERATOR_STOP_REASON` as the transition's reason, whichever path
  noticed the death first: `stop()` sets `_Record.stop_requested` under the
  lock before it asks the launcher, and `_fail_launch` reads it, so the
  SIGTERM traceback the engine prints (a fatal marker) does not turn the
  operator's request into a crash the restart policy would relaunch.
- **The stop arrives before there is a container.** Image and weights still
  arriving, there is no workload to stop, and the engine used to start a minute
  after its record said "torn down". `stop()` sets the flag under the lock that
  reads `workload_id`, and `_launch_and_wait` reads it under the lock that
  records one, so one of the two always stops it. If the node does not confirm,
  `last_error` says the workload may still be running (`_stop_launching`).
- **A node is missing from the registry during the watch.** Skipped, not flapped
  on: a node not yet enrolled must not degrade a healthy deployment at startup.
- **A node is removed from the roster while a record still references it.**
  The record stays where it was (LAUNCHING, with the `could not confirm
  liveness` sentence) by the unknown-is-not-dead rule: nobody can be asked,
  so nothing is known. A `DELETE` of such a record returns after the 30 s
  stop budget (`STOP_CONFIRM_TIMEOUT_S`) with `last_error` naming what may be
  left and where.
- **A backend probe hangs.** The per-path timeout is derived every tick from
  `DEATH_BOUND_S`, floored at `MIN_PROBE_TIMEOUT_S`, and each probe thread has a
  hard join deadline. A thread still stuck is a daemon and cannot block process
  exit.
- **A deployment record is corrupt.** `load_all()` logs and skips it;
  `purge_expired()` leaves anything it cannot evaluate alone rather than guessing.
- **The container log cannot be followed.** `LOG_STREAM_ATTEMPTS` (5) retries at
  `LOG_STREAM_RETRY_S` (6.0) and then stops. The launch loses a caption, not a
  subprocess started every few seconds for half an hour.
- **No node has a live memory reading.** `_launch_utilization` returns `None` and
  the adapter's own default stands. Never a refusal for want of a live number.
- **No free port in the 200-port window.** Warn and hand out the counter's
  answer. The identity probe is what protects the deployment.

## Deliberately not built

**A cancel for a launch in flight.** The lifecycle has no `LAUNCHING ->
STOPPING` edge and none was added. `stop()` during a launch tears the container
down and lands in `FAILED` with a `last_error` saying it was requested, because
the labelling question is smaller than the orphaned workload.

**A kill on memory pressure.** `MEMORY_CRITICAL_FRACTION` tells the gateway to
stop admitting and nothing more. Shedding load is recoverable; killing a loaded
120B model is twenty minutes of reload. The one place this package signals a
process is `_kill_through_agents`, reached only from an explicit operator stop.

**SGLang launch markers.** They are absent rather than guessed, because that
container is not on the box `progress.py` was written against. The cost is one
phase caption -- the manager still seeds `loading` when the container comes up --
and the alternative was reporting something untrue.

## Rules that used to live in `CLAUDE.md`

Each paragraph here was a rule in the root `CLAUDE.md` until 2026-12-08. It was moved,
word for word, because it only matters while you are editing this package.
Dates and measurements in it are from when it was written.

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

**`gpu_memory_utilization` is a claim on the whole device, not a limit.** vLLM
refuses to start unless that share of the GPU is *free*, then fills it with KV
cache. A constant therefore asks for the same slice of the machine for a 0.5B
model as for a 120B one, and fails outright on any node with neighbours --
which is how every launch here died at startup while the fit gate's own record
said `fits`, basis `live`, 1.8 GiB into 24.0 GiB. `deploy/utilization.py`
derives it from `fit.breakdown.total`, capped by what is free and by
`DEFAULT_GUARDRAIL`. The denominator is the live sample, because that is what
the runtime divides by.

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
