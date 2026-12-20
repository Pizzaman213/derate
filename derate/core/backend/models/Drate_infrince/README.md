# `Drate_infrince/` -- derate's own inference launcher

The name is the operator's, spelled exactly so: the package is
`backend.models.Drate_infrince`, the conformance harness is
`tests/Drate_infrince.py`, its data is `tests/Drate_infrince_data/` and its
gate is `tests/unit/test_Drate_infrince.py`. Do not "correct" it anywhere.

This package replaces the external `sparkrun` CLI as the thing that starts a
model: one engine table, one command renderer per engine, one container
executor that runs on every node agent, and one coordinator-side launcher that
talks to those agents over HTTP. The wire keeps saying `runtime`
(`Deployment.runtime`, the `/api` payloads, the UI) because `contracts/` is
frozen; "engine" is the word for the thing itself.

## Layout

| Path | What it owns |
|---|---|
| `__init__.py` | the docstring. Nothing is re-exported: consumers import submodules, so one constant never drags the launcher in |
| `engines/` | the only engine table. `spec.py` is `EngineSpec` (plus `Markers`, `MultiNode`, `ContainerDefaults`); `__init__.py` is `ENGINES`, `SUPPORTED`, `spec_for`; `flagcatalog.py` reads an image's argparse table. Standard library and `contracts` only -- `tests/unit/test_engine_registry.py` enforces the firewall |
| `engines/<name>/__init__.py` | one subpackage per engine: its `SPEC`, its `MARKERS` (the literal log lines it prints, cited to the launch they were read from) and, where it has one, its `FLAG_PROBE` |
| `engines/<name>/releases.json` | the engine's shipped release catalog: `{"engine", "rows": [{"id", "image", "platform": {"os", "arch", "accel", "cc_min", "cc_max"}, "note"}]}`, first matching row wins. An operator's own rows go in `data_dir()/engines/<name>/releases.json`, same schema, merged after these |
| `engines/functions.py`, `engines/<name>/functions.py` | what each engine can do: one answer for every name in `REQUIRED`, plus the engine's own. The first file also decides what a launch may be asked for, what it is charged, and which request a running engine is never sent |
| `engines/<name>/proofs.json` | what the live check saw each function do, on which model and which image. `python3 -m tests.Drate_infrince --live --functions --record --origin <a test coordinator>` writes it |
| `engines/ds4/models.json` | what ds4 loads: one row per file launched here, with its commit, peaks, speed and flags. `python3 -m tests.ds4_models` writes and checks it |
| `engines/<name>/command.py` | `argv(ctx, rank)`, `env(ctx, rank)` and `RENDERED_FLAGS` for that engine: the shared composition plus what is the engine's own -- vLLM's torch rendezvous (`--nnodes/--node-rank/--master-addr/--master-port`, `--headless` off the head, the `--data-parallel-*` four), SGLang's `--dist-init-addr`, llama.cpp's `-m <container path>`, vLLM's `serve <GGUF container path> --tokenizer <base repo>`. `RENDERED_FLAGS` is derived from the spec and is what the pin-time flag check holds an image to |
| `engines/vllm/gguf.py` | a GGUF on vLLM (vllm-gguf-plugin): `TOKENIZER` (`--tokenizer <ModelShape.base_model>`), `TOKENIZER_PATTERNS` and `tokenizer_request` (the base repository's config and tokenizer, downloaded beside the GGUF because the container is offline), and `gguf_refusal` -- a local file, no single base model, more than one rank -- which `/api/plan`, `manager.launch` and the renderer all ask. Whether the IMAGE carries the plugin is the image probe's `gguf`, answered in `resolver/support.py` |
| `engines/render.py` | the one composition every engine module builds on: binary, model, served name, host/port, the plan flags the engine has, `fixed_args`, expert parallel, the engine's multi-node block, the conditional flags in their historical order, MTP, the typed engine options, `extra_args`, then the pins (trust_remote_code, revision, api key) LAST so they win over operator text. `base_env` is the compile cache keyed by engine version and model, the multi-node env with the `IFACE_SENTINEL` socket names, the measured NCCL settings, the API key |
| `flags.py` | the `render_*` and `*_refusal` functions: KV dtype, quantization, speculative config, graph capture, engine options, NCCL env, placement, sharding. Renders FROM the engine table and never defines one |
| `command.py` | three things. `WorkloadStart`, the wire shape of one container start (`POST /agent/workloads`): image, argv, env pairs, GPU set, shm, whether to mount the cache, port, PATH, `ephemeral`; validated when built, `from_dict` is the same check over a request body, labels derived and never sent, `IFACE_SENTINEL` the env value a node replaces with its own NCCL interface. The M-22 grammars (`check_identifiers`, `check_extra_args_safe`, `check_image_safe`, `_COMMAND_SAFE`, `_EXTRA_ARG_SAFE`, `IMAGE_REF_RE` -- the one image grammar, which `workloads_api`, `engines_api`, `imagejobs` and `catalog` all ask) that every token on a command line passes. And `LaunchContext` (frozen: everything one launch decided, plus the image and where it came from, version, hosts, `Rendezvous` and GGUF container path the launcher adds), `check_context` (every pre-check, with the sentences the recipe synthesis used) and `render(ctx, rank) -> WorkloadStart`, which asks `engines/<name>/command.py` for the rank's argv and env |
| `container.py` | the `docker create` argv for one start and its `--env-file` bytes. Pure. Host network, host IPC, `IPC_LOCK`, `memlock`/`stack` ulimits, `/dev/infiniband` when the DOCKER HOST has it, the cache at `/cache/huggingface` with the owner's uid, the engine as `--entrypoint` (PID 1); never `--rm`, `--pid host` or `--privileged`. The env always carries `HOME=/tmp`, and `HF_HUB_OFFLINE=1` only with the cache mounted. Whether the host has the device is the daemon's answer, not the agent's own `/dev`: the agent runs in a container that does not map it (install.sh, compose, the testbed), and a launch that trusted the agent's `/dev` ran NCCL over TCP on the management LAN -- 195 us per 8 KB all-reduce against 24 us over RoCE, measured on the two Sparks 2026-12-04. `host.py` names the device on the first start, reads docker's `error gathering device information` refusal as "the host has none", remakes that one container without it and keeps the answer |
| `host.py` | the node side: `HostWorkloads` (the rank table, fed by one `docker events` subscription and seeded from `docker ps` at boot and on every reconnection; `start`/`stop`; one `docker logs -f` follower per running rank into a 2000-line ring and `data_dir()/workloads/<id>/r<rank>.log`, rotated at 10 MiB; `tail`, `follow`, `command`), `free_port`, `local_interface_for`. A row is matched to its events by container **id**, because a restarted rank reuses the name |
| `imagejobs.py` | `ImageJobs`: one pull job per reference with docker's own layer counts, `present` in one `docker image inspect`, `probe` (`python3 -c` inside an image) and the compile-cache prune a pin change asks for |
| `weightjobs.py` | `WeightJobs`: the download jobs that were `deploy/prefetch.py::Prefetcher` -- one `prefetch_worker` process per job in its own session, pause by signal, resume by respawn, progress off the cache's `blobs/`; `snapshot_path` for a GGUF's container-side path. `deploy/prefetch.py` is now a client of the coordinator node's own agent over `/agent/weights` |
| `agentclient.py` | the coordinator's side of the node agent's verbs: `NodeRef` (node id, address, agent URL, token), `AgentClient` (one synchronous `httpx.Client`; `get`/`post`/`delete` answer `(status, body)` and `AgentError` is the one thing raised -- a node that could not be asked, which stays distinguishable from every answer a node gives), `LogStream` (a followed `GET …/logs?follow=1` on a daemon thread, reopened with `tail=0` after a quiet `STREAM_READ_TIMEOUT_S`, so `close()` is honoured within it), and `fan_out` (`ThreadPoolExecutor` over at most `AGENT_FANOUT_LIMIT` nodes under one deadline; a late node is an `AgentError`, never a wait) |
| `prepare.py` | the launch before a container exists, per node: `prepare_node` starts the image pull and the weights download together and polls both (`Reporter` feeds `on_output` lines and `on_progress` readings once per change); when the image came from a pin, a node whose copy of the tag is a different build than the pin's `image_id` is refused rather than launched; `weights_request` is the whole repository, or one file plus its JSON for a hub GGUF blob (every part of a split one, the first first, which is the file `-m` names), plus whatever `engines/vllm/gguf.py::tokenizer_request` asks for (a GGUF on vLLM: its base repository's config and tokenizer); `gguf_container_path` asks every node where the file landed and refuses nodes that hold different snapshots. Failures are `AgentError`s naming the node; `launcher.py` turns the first into a `LaunchError` |
| `cluster.py` | where each container goes: one per `plan.node_ids` entry, rank `r` on node `r`, the first the head. A rank is a container, not a GPU -- each drives `world_size // len(node_ids)` engine ranks on its own cards -- so `placement_refusal` refuses only a world size that does not divide across the nodes |
| `launcher.py` | `Launcher`, the surface `deploy/manager.py` drives: `hosts_for`, `preview` (one `WorkloadStart` per node, no agent asked), `launch` (refuse, prepare on every node at once, let the head pick its ports, resolve a GGUF's path, render, post every rank, tear the started ones down on the first refusal), `is_running` (three-valued; the head decides, an unreachable node is `None`), `logs`/`log_snapshot`/`stream_logs`/`post_mortem`, `stop` (every node, one line each), `image_for`/`engine_version`/`version` (off the pin store). `LaunchResult`, `LaunchError`, `OOM_SIGNATURES`, `is_oom`, `backend_origin`, `default_served_name` and `BASE_PORT` live here |
| `platform.py` | `Platform(arch, accel, cc)` with its key (`linux/arm64/cuda/12.1`); `derive(profile)` -- the platform a `NodeProfile` describes, or the sentence saying why it cannot be placed on (no architecture reported, no compute capability, Apple Silicon -> issue #75, unidentified); `platform_refusal(engine, profile, pins=)`, the one predicate the plan path, the launcher and the harness ask after `flags.placement_refusal`. Replaced the per-architecture refusal that lived in `flags.py` |
| `catalog.py` | `ReleaseRow`, `load(engine)` (shipped rows then the operator's; a malformed file is one problem sentence, never a raise), `select(engine, platform)` (first match: arch equal or multi-arch, accel equal or a `cpu` row, cc within range; a `pin_only` row is never selected), `row(engine, id)`, `add_operator_row`/`remove_operator_row` (the operator's file only, atomic; a file that does not parse is refused, never overwritten) |
| `upstream.py` | Find versions: `UPSTREAM` (one registry repository per published engine -- Docker Hub `vllm/vllm-openai` and `lmsysorg/sglang`, GHCR `ggml-org/llama.cpp`; TTS has none) and `search(engine, query, nightlies=)`, the engine's own release tags (and immutable nightlies on request) newest first, with what the registry states: push time, compressed size, architectures. GHCR states no time or size, and those stay `None`. No registry states a compute capability, so no result carries one. Cached 10 min; an unreachable registry is a sentence |
| `pins.py` | `EnginePinStore` over `data_dir()/engines.json`: per engine a current and a previous `Pin` (row id, image, digest, engine version, the platform keys it was verified on, when); `set_current` moves current to previous; one lock, re-read before every write, written private and atomic; a corrupt file is no pins plus `problems` |
| `images.py` | the one image rule, `image_source(spec, platform, pins=, env=)`: `DERATE_<ENGINE>_IMAGE` wins, else the current pin when it was verified on this platform, else the first catalog row, else the default only when no platform could be derived. `image_for(spec, arch)` is the same rule for a caller that knows an architecture at most |
| `pinjob.py` | `verify_image(engine, image, node=, client=)`: the node's agent runs the image -- version and model registry (`imageprobe.SCRIPTS`), `llama-server --version` where there is no python, and the engine's `FLAG_PROBE` held to `RENDERED_FLAGS` through `flagcatalog.flag_refusal`; a string is the refusal. `PinJob`: pull the row on every healthy node it is built for (a node that already holds a tag the registry refuses to serve keeps its copy), verify on one node per platform, write the pin, prune the compile caches of versions neither current nor previous. `PinJobs`: one job per engine at a time, `rollback` is the previous row through the same job, `verify` is the pre-pin check |

The routes over `host.py`, `imagejobs.py` and `weightjobs.py` are
`cluster/registry/workloads_api.py`, mounted by `startup.NodeRuntime.agent_app`.
The routes over `catalog.py`, `pins.py` and `pinjob.py` are
`serving/gateway/engines_api.py` (`GET /api/engines`, `POST
/api/engines/{engine}/pin|rollback|verify`, `GET /api/engines/{engine}/job`,
and Find versions' `GET .../versions`, `POST .../releases {tag}`, `DELETE
.../releases/{id}`),
and `node.py` builds the one `EnginePinStore` the `Launcher` and the
`PinJobs` share.

Reasoning and tool parser choices come from `flags.py`'s static, image-verified
allowlists, exposed by `GET /api/runtimes` in `serving/gateway/capacity_api.py`;
`GET /api/engines` is the pin catalog, not the parser registry. The API validates
the selected parser against the same list the command renderer uses. `qwen4`
was verified in `derate-local/qwen4-dflash:f8d35134`
(`vllm.parser.qwen4`); this does not imply every vLLM image contains it.
An explicit selection renders `--reasoning-parser qwen4`; changing it does
not alter a container that is already running.

## How a pin works

A pin is a row of the catalog that has been proved on this estate. `POST
/api/engines/{engine}/pin {"id"}` starts a `PinJob`: every healthy node whose
platform the row is built for pulls the image (the others are listed as
skipped -- a pin is per platform, and `images.image_source` serves it only to
the platforms it records); one node per platform then runs `verify_image`,
which is the same function `python3 -m tests.Drate_infrince --image REF`
reaches through `POST /api/engines/{engine}/verify`; only when every node
pulled and every platform verified is `engines.json` written, current moving
to previous. A refusal -- an image whose parser lacks a flag this build
renders, a probe that printed no registry, a node that could not pull --
fails the job with that sentence and leaves the file as it was. Rollback is
the previous row through the same job. The next launch reads the store: its
handle records the pin's `engine_version`, which `GET /api/deployments` shows
per row, and its compile cache is keyed by it, so the previous version's
cache survives for a rollback.

### A found version

Settings -> Engines -> Find versions reads `upstream.search`. "Add as
release" sends only the tag: the route searches the registry again and
writes the image it read back -- never a reference the operator typed -- to
the operator's `releases.json` as `upstream-<tag>`, `pin_only: true`, with no
compute-capability range (no registry states one) and an architecture only
when the manifest lists exactly one. `catalog.select` skips `pin_only` rows,
so the row reaches a launch only through a pin job, which is what proves it
on each platform. A row that is the current or previous pin cannot be
removed.

## The seam with `deploy/manager.py`

`DeploymentManager` holds one `Launcher` as `adapter` and calls exactly the
surface above; `tests/unit/test_deploy.py::FakeLauncher` is the test double
with the same surface over the real `preview`. What the manager keeps per
deployment is the handle `launch` returns -- `{workload_id, port, head_host,
hosts, ranks, image, image_id, engine_version, rendezvous}` plus its own
`runtime_api_key` -- and `handles()` projects `{workload_id, port, hosts,
engine_version}` for `autoadopt`, `reap` and the GPU process attribution. Three
things the swap removed from the manager rather than moved: the pre-launch
binary check (there is none; a node whose docker is down answers
`available: false` and the launcher's `LaunchError` carries its reason), the
coordinator-side port bind (`_allocate_port` is a START hint; the node's
`/agent/ports/free` answer is the port), and the once-a-minute serving-log
snapshot (the agent keeps the log beside the container, so `log_tail`'s `read`
source is one GET of that file, and `post_mortem` reads every rank's tail from
it after a death). `deploy/legacy.py::sparkrun_cutover_error` is the one
sentence a record from before the cutover (store schema 3, `handle.cluster_id`)
gets at reconcile: FAILED, naming the containers to `docker rm -f`; delete
that file and the `cluster_id` branch in `manager._evidence` once no such
record exists under `data_dir()/deployments` on any installation you care
about.

The existing launch log buffer explains startup-slot acquisition before
preparation starts, then carries node/repository download bytes, bounded
percentages and measured rates. A paused reading has no rate or ETA, even if
the agent retained a stale sample; only `done` means the weights are local.
Engine output follows in that same history until READY switches log reads
back to the node. The terminal needs no separate progress endpoint.

## Who reads the label back

`io.derate.workload` is the one fact every consumer of "what derate containers
run here" keys on, and nothing parses the container name. The node agent's
workload table (`GET /agent/workloads`) is the source for
`deploy/autoadopt.py` (a running, non-ephemeral head rank no record holds is
a candidate; its command is `GET /agent/workloads/{id}/command?rank=0`) and
`deploy/reap.py` (the same rows, judged; ephemeral rows are never reaped --
the links calibration and the harness delete their own). The agent also reads
the label off `docker ps` for the GPU process list
(`cluster/registry/containers.py::workload_ids_for`), so each `/agent/processes`
row carries `workload_id` and `core/procmatch.matches_deployment` can attribute
a process by label before it falls back to the command line and the port.
`deploy/README.md` has the detail.

## Adding an engine

One new subpackage under `engines/` with a `SPEC` and a `MARKERS`, one line in
`ENGINES`. The spec's `binary`, `model_arg`, the `*_arg` flags, `fixed_args`,
`container` and `markers` are what the renderer and the executor read; a flag
the engine does not have is `None`, and the matching `*_refusal` in `flags.py`
refuses the request rather than dropping it. A marker belongs in `MARKERS`
once it has been read off a real launch of that engine -- cite the image and
the date beside it.

An engine has to meet this list before it goes in the table. The order to prove
it in is the `derate-add-engine` skill; `tests/unit/test_engine_requirements.py`
holds every entry in `ENGINES` to the rows that can be read off the code.

| An engine must | Otherwise |
|---|---|
| serve OpenAI chat (or the route its modality needs), streamed, with token usage | not added |
| run as its container's main process, and exit non-zero by itself when a start fails | not added |
| answer its health path only once the model is loaded | not added |
| list the name it was given in `/v1/models` | patched: that is how derate tells its own engine from a stranger on the port |
| take a context length and a limit on concurrent requests | not added |
| use an amount of memory derate can measure and see again | not added |
| have a pinned image for each kind of machine it claims | refused on the others, with the reason |
| say which models it loads, from its image or from a list of files somebody launched (`EngineSpec.proved`) | refused for the rest |
| ask for the deployment's key on every route but health | patched, or a row in the test's `KNOWN_GAPS` |
| load from the machine's own model cache, with no network | not added |
| answer for every function in `engines/functions.py::REQUIRED`: it works here, it is refused, or it is not offered | a test fails: the first needs a proof, the other two a reason |
| report metrics; split a model across machines | optional: `metrics_path=None`, `shards=False` |

**An engine that cannot describe itself** has `EngineSpec.proved`: one row per
file launched here, with the most memory each run took. ds4 is the one so far
(`engines/ds4/models.json`). `resolver/support.py` supports those files and no
others, `fit/proved.py` charges the measured peak and refuses past the longest
run, and a launch fetches the commit the row was measured on. It takes no
`extra_args` and no custom command (`flags.own_flags_refusal`): the peaks are of
derate's own flags, and ds4's others open a second port with no login. A split is
refused, and the Models list prices such a file for this engine, not for vLLM.

**A model bigger than memory** is the same kind of row with `args`: the flags
every run had, rendered on every launch. DeepSeek V4.1 is
341 GiB and is served in under 90 with a 64 GB cache of experts and the rest read
from disk. An 80 GB cache took 14 GiB more and replied no faster; 48 GB was 8%
slower (spark-26af, 2026-12-16). The size is fixed because ds4's own choice
depends on what is free that minute, and then no charge would be true twice.

## What an engine can do

`EngineSpec.functions` answers for every function, so nobody learns by accident
what an engine ignores. Found on ds4 on 2026-12-16, with every test green: MTP
never ran, because derate started ds4 in the mode that does not draft, and a JSON
schema came back as the wrong fields with a 200.

- **works** needs an entry in `proofs.json`: a live launch where the *effect* was
  seen. A flag on the command line proves nothing. The proof names the image, and
  the test fails when the engine's default becomes another one. A tag that moved
  (`:latest`) is not noticed, so run the live check again after pulling one (a digest cannot move). ds4's
  tag is local, so its proofs name the commit in `docker/ds4.Dockerfile` as well.
- **refused** and **not_offered** need a reason, which the operator reads.
- A function with `choices` is picked in Advanced -> Functions and travels as
  `EngineOptions.functions`. `functions.refusal` refuses what this engine, this
  model or this number of users cannot have, for the plan and the launch alike.
- A proved engine's choice also needs a row for that model
  (`models.json`, `functions`): the file it downloads, the flags, the memory it
  added and the speed off and on, or `why_not`. The gate charges the model's peak
  plus each added figure, so a launch with everything on has to stay under that sum.
  `not_with` names a function the engine quietly drops beside this one, and why:
  the pair is refused.
- `render.serve_argv` puts every choice on the command line for every engine, and
  a test looks for each one there. An engine with no measured models has nothing
  to charge a choice by, so it may not have any: the same test refuses that.
- What a function keeps on disk goes to `flags.saved_dir`, and deleting the model
  deletes it. Every engine container on the machine can read that folder.
- `automatic` is turned on for the operator only when nobody spoke of it, every
  kind of answer measured got faster, and the memory is there.
- `functions.request_refusal` answers a JSON schema with a 400 before it reaches
  an engine that would ignore it.

## Invariants the launcher keeps

1. The coordinator's launch, stop, liveness and log paths spawn no subprocess
   and open no ssh: they are HTTP calls to node agents, fanned out under one
   deadline per phase, so a launch across N nodes costs the slowest node.
2. Per node, work is deduplicated: one pull per image, one weights job per
   `(repo, revision, patterns)`, one `docker events` subscription, one log
   follower per rank. A second request joins the running job.
   An explicit launch sets `resume_paused: true` on `POST /agent/weights`:
   acquiring an exact paused match atomically resumes the same job. Ordinary
   prefetch starts leave it paused, and a pause after acquisition takes
   precedence; polling never resumes or recreates a job. An older agent that
   returns paused is refused with an update/resume instruction.
3. No polled path runs `docker ps`/`docker inspect`: the node's workload table
   is fed by events and seeded once at boot.
4. The engine is PID 1 of its container: no `sleep infinity`, no `docker
   exec`, no `/tmp/*.log`. Death is a `die` event; the exit code and the last
   lines survive because the container is not `--rm`. "A dead engine is a dead
   container", under the last section below, is where this is explained.
5. Logs persist on the node (`data_dir()/workloads/<id>/r<rank>.log`); the
   coordinator fetches a tail on failure or on request, never on a timer.
6. Ports are allocated by the node that will bind them. That is a bind test
   at the moment of asking, not a reservation: two coordinators sharing one
   dev box can both be answered 8102 inside one image-pull window, and the
   second launch dies on `Errno 98` -- a reservation table that a crashed
   coordinator would never release was judged worse than that dev-box caveat.
7. Images are pulled at pin time on every node of the matching platform.
8. Compile caches are keyed by engine version and model; a pin change never
   loads a stale tree and the previous version's cache survives for rollback.
9. `docker create` + `docker start` on the node replaces sparkrun's three to
   five ssh round trips per host.

## What the agent token now authorises

Every verb above is gated on the node's agent token and nothing else. Before
the launcher, that token authorised reads, a shell behind its own key and one
narrow kill verb; it now authorises starting any container the launcher can
describe on that node -- any present or pullable image, any argv and
environment, host network, every GPU, the HuggingFace cache mounted
read-write as its owner -- and running the fixed probe scripts inside any
present image. It travels over cleartext LAN HTTP, as the cluster token always
has. Keep it as you keep the cluster token (`cluster/registry/README.md`,
"The trust boundary these routes move").

## Testing

`python3 -m pytest -q -m "not slow"` from the repo root covers the table, the
renderers and the refusals. `python3 -m tests.Drate_infrince` is the
conformance harness: hermetic by default (every engine x every render
function against `tests/Drate_infrince_data/EXPECTED.json`), `--image REF`
to verify an image before pinning it, `--live` to launch each engine against
a running coordinator and exercise it end to end. A `SKIP` or a `REFUSED` is
printed as its own column and is never a `PASS`.

## Rules that used to live in `CLAUDE.md`

Each paragraph here was a rule in the root `CLAUDE.md` until 2026-12-08. It was moved,
word for word, because it only matters while you are editing this package.
Dates and measurements in it are from when it was written.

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
`speculative_refusal()` refuses tts, and sglang for anything but a named
DFlash head on a Qwen4 checkpoint, up front rather than let a launch quietly
decode one token per step; the four slow things on a 0.5B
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

**Engine options are typed, rendered and refused like `kv_dtype`.**
`EngineOptions` (parsers, prefix caching, batched tokens, async scheduling,
multimodal limits, text only, YaRN, sampling defaults, NCCL env, weight and KV
offloading) is parsed by
`_parse_engine_options` inside `_plan_and_fit`, so `/api/plan` and the launch
judge the same object, and an unknown key is a 400 rather than ignored. The
ones that move memory move it in the gate: `language_model_only` shrinks the
shape before planning, `rope_factor` stretches `native_window`,
`max_num_batched_tokens` is the activation chunk, the processor cache is
replicated bytes, and offloaded bytes are charged to the host (`fit/offload.py`). A field the runtime's template has no flag for is REFUSED by
`flags.engine_options_refusal`, never dropped -- the verdict was computed with
it. Parser names are checked against lists read off the pinned image, and the
JSON-valued flags go through the same whole-string grammar and YAML double
quoting as `--speculative-config`. `extra_args` stays the escape hatch; a
custom command with any engine option set is refused.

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
`engines/vllm/gguf.py`, which refuses a local file, a GGUF with no single base,
and more than one rank (vllm-gguf-plugin#156: TP splits quant blocks), in
`/api/plan` and at launch alike. Every GGUF on vLLM also gets
`--language-model-only` (`gguf.TEXT_ONLY`): vLLM builds the vision tower the
base config declares, 0.87 GiB the gate does not charge. The plugin also
REFUSES a Qwen3.5/3.8 GGUF unless a `*mmproj*.gguf` sits beside the backbone,
and the container cannot fetch one, so the resolver records the one the plugin
would pick (`ModelShape.gguf_projector`) and a vLLM launch downloads it with the
GGUF; the flag keeps it unloaded. Measured on a Spark: Qwen3-0.6B Q8_0 READY in
~90 s, 0.61 GiB of weights against the gate's file-size charge.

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
