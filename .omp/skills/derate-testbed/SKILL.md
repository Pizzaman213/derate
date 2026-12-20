---
name: derate-testbed
description: Use when a derate change has to be proved on real hardware -- a launch (single node, TP/PP across both Sparks), the fit gate's numbers against what memory actually did, a /v1 request through a real deployment -- without touching the live :8088 coordinator. Builds a throwaway two-node derate cluster in containers running THIS checkout's code (coordinator on spark-26af :18690, worker on spark-4d38), plans and launches through its API, traces both nodes' MemAvailable at 1 Hz, compares the trough to what the gate charged, and tears it all down.
---

# derate testbed

A second, disposable derate cluster on the same two Sparks, made of containers.
It runs the code in this checkout, so a Python change is live after
`testbed.sh restart`, with no image build. It has its own data volume, its own
admin and its own ports, and it never touches the live coordinator, its data
directory or its containers. Apps are the one exception: see below.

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
- **Apps are shared with every derate on the machine.** An app's container is
  named after the app, so a bed lists the live coordinator's apps as running,
  and Stop and Remove on its Apps screen act on the real ones. Install and
  remove apps only through the skill `derate-add-app`.
- **Memory is shared with everything else on the box.** The gate plans against
  live MemAvailable, so a launch that fit ten minutes ago can be refused now
  because a peer started a model. That refusal is correct, not a bed bug. Read
  `grep MemAvailable /proc/meminfo` and `nvidia-smi --query-compute-apps=pid,used_memory --format=csv`,
  then pick a model that fits. Do not stop somebody else's workload to make
  room.
- **The trace is honest only on a quiet node.** A peer's launch on the same
  node moves the trough too. Report the node's trough beside what else was
  running, never as the launch's own figure.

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
- Context and concurrency are `"context"` and `"concurrency"`. A
  `context_length` key is ignored, and the plan sizes at the model's full
  window. A GGUF is named by its blob: `hf://owner/repo/file.gguf`.

## The 3090 bed

The RTX 3090 rig (`ssh 3090-lan`, one 3090 Ti, x86, sm86) is the bed for an x86
card. Its firewall blocks a Spark coordinator from probing a worker there, so
the whole bed runs on the rig, and you drive it from here through a tunnel:

```bash
B=.omp/skills/derate-testbed/bed3090.sh
$B up      # copy derate/, start derate-planner-bed on :18740, tunnel it, make the admin
TESTBED_NAME=derate-planner-bed TESTBED_PORT=18740 $T plan '{"model_id":"Qwen/Qwen3-4B","context":8192,"concurrency":4}'
$B sync    # after a code change
$B down    # stops its deployments, removes the container and volume, closes the tunnel
```

- **Never touch the operator's containers.** `derate` (a node of the live
  cluster) and `isaac-sim` belong to the operator.
- **Disk is about 7 GB free.** Delete any model you download for a test from
  `~/.cache/huggingface/hub`.
- **Read memory on the rig.** `launch`'s trace reads the Sparks; on the 3090
  use `nvidia-smi --query-compute-apps=pid,used_memory --format=csv`.
- **Auto-adopt is off.** With it on, a bed adopts other people's model
  containers, and `down` would stop them.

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

Recorded 2026-12-10, planner rewrite (PR #102), no engine named, through the
default image of that day, `vllm-gguf:latest`:

- **Sparks:**
  - Qwen3-4B, one GPU: READY in ~5 min.
  - Qwen3-30B-A3B-GPTQ-Int4: served.
  - Llama-3.2-1B Q4_K_M GGUF on vLLM: READY in 5m11s; the engine held 2.37 GiB
    against a 2.8 GiB charge.
  - Qwen3-0.6B with both Sparks named: PP=2, READY in 4m10s; the ranks held
    4.0 and 3.8 GiB against 5.0.
- **3090:**
  - Qwen3-4B: READY in 60 s, 12.5 GiB against 13.1.
  - Qwen3-0.6B Q4_K_M GGUF: 81 s, 4.48 GiB against 4.9.
  - Qwen3.8-27B Q2_K GGUF (with the projector): ~3 min, 15.3 GiB against 15.4.
  - Qwen3-4B-AWQ: 2 min, 7.5 GiB against 8.1.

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
