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
| `catalog.py` | `ReleaseRow`, `load(engine)` (shipped rows then the operator's; a malformed file is one problem sentence, never a raise), `select(engine, platform)` (first match: arch equal or multi-arch, accel equal or a `cpu` row, cc within range), `row(engine, id)` |
| `pins.py` | `EnginePinStore` over `data_dir()/engines.json`: per engine a current and a previous `Pin` (row id, image, digest, engine version, the platform keys it was verified on, when); `set_current` moves current to previous; one lock, re-read before every write, written private and atomic; a corrupt file is no pins plus `problems` |
| `images.py` | the one image rule, `image_source(spec, platform, pins=, env=)`: `DERATE_<ENGINE>_IMAGE` wins, else the current pin when it was verified on this platform, else the first catalog row, else the default only when no platform could be derived. `image_for(spec, arch)` is the same rule for a caller that knows an architecture at most |
| `pinjob.py` | `verify_image(engine, image, node=, client=)`: the node's agent runs the image -- version and model registry (`imageprobe.SCRIPTS`), `llama-server --version` where there is no python, and the engine's `FLAG_PROBE` held to `RENDERED_FLAGS` through `flagcatalog.flag_refusal`; a string is the refusal. `PinJob`: pull the row on every healthy node it is built for (a node that already holds a tag the registry refuses to serve keeps its copy), verify on one node per platform, write the pin, prune the compile caches of versions neither current nor previous. `PinJobs`: one job per engine at a time, `rollback` is the previous row through the same job, `verify` is the pre-pin check |

The routes over `host.py`, `imagejobs.py` and `weightjobs.py` are
`cluster/registry/workloads_api.py`, mounted by `startup.NodeRuntime.agent_app`.
The routes over `catalog.py`, `pins.py` and `pinjob.py` are
`serving/gateway/engines_api.py` (`GET /api/engines`, `POST
/api/engines/{engine}/pin|rollback|verify`, `GET /api/engines/{engine}/job`),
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
   lines survive because the container is not `--rm`. `CLAUDE.md` ("A dead
   engine is a dead container") is where this is explained.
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
