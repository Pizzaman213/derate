---
name: derate-testbed
description: Use when a derate change has to be proved on real hardware -- a launch (single node, TP/PP across both Sparks), the fit gate's numbers against what memory actually did, a /v1 request through a real deployment -- without touching the live :8088 coordinator. Builds a throwaway two-node derate cluster in containers running THIS checkout's code (coordinator on spark-26af :18690, worker on spark-4d38), plans and launches through its API, traces both nodes' MemAvailable at 1 Hz, compares the trough to what the gate charged, and tears it all down.
---

# derate testbed

A second, disposable derate cluster on the same two Sparks, made of containers.
It runs the code in this checkout, so a Python change is live after
`testbed.sh restart`, with no image build. It has its own data volume, its own
admin and its own ports, and it never touches the live coordinator, its data
directory or its containers.

Everything goes through `.omp/skills/derate-testbed/testbed.sh`. Run it from
anywhere: it finds the repo from its own path.

```bash
T=.omp/skills/derate-testbed/testbed.sh
$T up                 # coordinator container on this box, :18690 (agent :18691)
$T join               # worker container on spark-4d38, joined with a 15-min enrollment token
$T plan '{"model_id":"Qwen/Qwen3-4B","node_ids":["spark-26af","spark-4d38"],"parallelism":{"tensor_parallel":2}}'
$T launch '<same JSON>'   # POST /api/deployments, watch to ready/failed, trace memory, compare
$T chat Qwen3-4B          # one /v1 request with the bed's own key
$T status
$T stop d-xxxxxxxx
$T restart            # after editing backend code
$T down               # remove both containers and both volumes
$T stub              # build the stub engine image here and load it on the worker
```

The state lives in `~/.cache/derate-testbed/<name>/`, mode 0700:

- the admin password and API key (0600, never printed);
- the cookies;
- the last plan, launch and deployment JSON;
- `trace.csv`, one `epoch node kB` row per node per second.

## Before you start

- **Never the live :8088, its data dir, or its containers.** The live
  coordinator, `derate-prodcheck`, `derate-tester`, the `derate-ux-*` set,
  anyone's `derate-dw-*` model containers and anything named `derate` belong
  to the operator or to peer sessions. The bed labels everything
  `derate.testbed=<name>` and touches nothing else. To run a second bed beside
  it, set `TESTBED_NAME` and `TESTBED_PORT`, and pick another 18xxx port.
- **Two coordinators on one docker host adopt each other's containers.**
  Every node agent lists every `io.derate.workload` container on its host,
  whoever launched it, and `ContainerAutoAdopter` takes any it can identify.
  Measured 2026-12-04: a bed at the default adopted the live coordinator's
  model within seconds, and `down` -- which stops every deployment the bed
  holds -- would then have stopped it. The bed now runs with
  `DERATE_AUTO_ADOPT_CONTAINERS=0`. The other direction is the live
  coordinator's setting: unless it runs with the same flag it adopts the
  bed's launches, sees them FAIL when the bed stops them, and its restart
  policy relaunches them on the REAL engine images. Check before launching
  anything: `tr '\0' '\n' < /proc/$(ss -ltnp | grep -oP ':8088\b.*pid=\K[0-9]+')/environ | grep AUTO_ADOPT`.
- **Memory is shared with everything else on the box.** The gate plans against
  live MemAvailable, so a launch that fit ten minutes ago can be refused now
  because a peer started a model. That refusal is correct, not a bed bug. Read
  `grep MemAvailable /proc/meminfo` and `nvidia-smi --query-compute-apps=pid,used_memory --format=csv`,
  then pick a model that fits. Do not stop somebody else's workload to make
  room.
- **The trace is honest only on a quiet node.** A peer's launch on the same
  node moves the trough too. Report the node's trough beside what else was
  running, never as the launch's own figure.

## Stub engine: every model type in minutes, no GPU inference

`tests/Drate_infrince_data/stub_engine/` is one image that answers to all
four engines' argv (`vllm serve`, `python3 -m sglang.launch_server`,
`llama-server`, `python3 -m control_plane.runtimes.tts`) and infers nothing.
It reads the launch's weights off the mounted cache (and dies with the
engine's own fatal marker when they are not there), prints each engine's
real progress markers paced so the UI draws every phase, then serves
`/health`, `/metrics` and every `/v1` endpoint family with the runtime key
enforced. Every answer names the engine, the served model and the
checkpoint's architecture and echoes what it was sent, so a reply proves
which container spoke -- never that a model produced it.

```bash
$T stub
TESTBED_NAME=derate-stubbed TESTBED_ENGINE_IMAGE=derate-local/stub-engine:latest $T up
export DERATE_CHECK_ORIGIN=http://localhost:18690 DERATE_CHECK_ADMIN_USER=testbed \
  DERATE_CHECK_ADMIN_PASSWORD=$(cat ~/.cache/derate-testbed/derate-stubbed/creds) \
  DERATE_CHECK_API_KEY=...        # POST /api/keys once, as `chat` does
python3 -m tests.Drate_infrince --live  --origin $DERATE_CHECK_ORIGIN   # L1-L13 per engine, ~5 min
python3 -m tests.Drate_infrince --types --origin $DERATE_CHECK_ORIGIN   # one model per type, ~5 min
(cd derate/core/frontend && node src/check/launchwalk.mjs)              # the same types through the UI
```

`--types` and `launchwalk.mjs` read one table, `tests/Drate_infrince_data/types.json`
(dense, sglang, GPTQ, AWQ, MoE, vision, embedding, transcription, speech,
GGUF, and an engine that dies at load), all models this box's HF cache
already holds. Both refuse a coordinator whose `/api/runtimes` images are not
the stub. `launchwalk.mjs` is deliberately not a `*.check.mjs`: it launches,
and `check.mjs` would run it against :8088. Its screenshots land in
`derate/core/frontend/screens/launchwalk/`.

`tests/unit/test_Drate_infrince_stub.py` holds the stub's startup lines to
each engine's `MARKERS` through `progress.from_runtime_log`, and its parser to
every serve argv in `EXPECTED.json`, so the stub cannot drift from the words
and the command lines it stands in for. A change to a marker or a flag that
breaks the stub fails there first. Rebuild the image (`$T stub`) after
editing `derate_stub.py`.

## What `up` does

`docker/README.md`'s run line, with this checkout's `derate/` mounted read-only
over the image's copy so a Python change is live after `restart`. Since the
Drate_infrince launcher the coordinator reaches the worker over HTTP, so the
bed mounts no ssh identity and installs nothing into the container: what a
multi-node launch needs is the docker socket and the HF cache at the host's
own path (`HF_HOME` names it, as `install.sh` does), so the path the node
agent hands the daemon as the model container's bind mount is one the daemon
can see. `sync-code` + `join` give the worker the same code mount. One trap
that predates the launcher and still holds: the residency probe
(`resolver/residency.py`, planner step 1) sends its inputs on stdin, because
the coordinator container's temp dir is not a path on the docker host.

`join` takes a short-lived token from `POST /api/enroll` (`auto_admit`,
900 s), not the cluster token. The install line that comes with it would
create a container named `derate` on the worker, which is the production name,
so the bed uses only the token. The token reaches the worker over ssh stdin
into a temp env file that is deleted after `docker run`; it is never printed
and never left on the command line.

## Request shapes the API actually takes

- Degrees go under `"parallelism"`, e.g. `{"tensor_parallel": 2}`, not
  `"degrees"`. Nodes go under `node_ids`. Without forcing TP, the planner picks
  a single node whenever one can hold the model.
- `/api/plan` answers both `fit` (static) and `fit_live`. The launch is judged
  on live, and the bed prints live first.
- Creating a key needs `current_password` and `expiry_days` (one of 1, 10, 20,
  30, 50, 100, 365). `chat` does that once and keeps the key 0600.
- The served name is the repo's last segment (`Qwen3-4B`). A TP launch's
  `system_fingerprint` ends `-tp2`, which proves which deployment answered.

## Reading a launch

`launch` prints the deployment's state changes and the gate's per-rank total,
then this for each node:

```
spark-4d38: start 116.6 GiB available, trough 106.3 (+234s), used at trough 10.4, at end 10.3
```

- **`used at trough` above `gate charged`** means the gate under-priced the
  peak. That is the bug the phase model exists to prevent: collect the trace
  and the terms and add a row to `tests/fixtures/phases/launches.json`.
- **`used at trough` far below the charge** is the cautious default doing its
  job. `runtime_setup` and `transient` are defaults until a measured record
  replaces them.
- **On failure:** the tail of `last_error` is printed, and the whole log is
  in the bed at `/data/failed-launches/<id>.log`
  (`docker exec derate-testbed cat ...`). The engine is PID 1 of its
  container (`derate-<workload id>-r<rank>`), so `docker logs` on either host
  is its own output, and the node agent keeps a copy under
  `/data/workloads/<workload id>/r<rank>.log` after the container is gone.
- **A failed launch's containers must disappear.** Check with
  `docker ps -a --filter label=io.derate.workload` on both hosts. If any
  survive, that is a teardown bug, and the place to look is the failure path
  in `deploy/manager.py` and `Drate_infrince/launcher.py`.

## Results so far

Recorded 2026-12-04, through the Drate_infrince launcher:

- `python3 -m tests.Drate_infrince --live --nodes spark-26af,spark-4d38`:
  TP=2 across both Sparks reached READY (L13 PASS), rank 1 with `--headless`,
  both nodes' workload tables showing a rank, stop removing both.

Recorded 2026-12-02, through sparkrun (before the cutover):

- `Qwen/Qwen3-4B` at TP=2 across spark-26af and spark-4d38 reached READY in
  3m41s and served `/v1` (`-tp2`).
  - The gate charged 20.5 GiB per rank.
  - spark-4d38's trough was 10.4 GiB used.
  - spark-26af's trough was confounded by peers' workloads.
- Two derate bugs found here, both retired with sparkrun: the image lacked
  `nc` and rsync, and a launch that failed after printing `Cluster:` left both
  ranks running.

## Tear down

`$T down` stops every live deployment through derate, so the node agents
remove their containers on both hosts. It then removes the coordinator, the
worker, both volumes and the local state folder. Confirm with
`docker ps --filter label=derate.testbed` and
`docker ps -a --filter label=io.derate.workload` on both hosts.
