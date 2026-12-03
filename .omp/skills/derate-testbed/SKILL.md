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
```

The state lives in `~/.cache/derate-testbed/<name>/`, mode 0700:

- the admin password and API key (0600, never printed);
- the cookies;
- the last plan, launch and deployment JSON;
- `trace.csv`, one `epoch node kB` row per node per second.

## Before you start

- **Never the live :8088, its data dir, or its containers.** The live
  coordinator, `derate-prodcheck`, `derate-tester`, the `derate-ux-*` set,
  anyone's `sparkrun_*` and anything named `derate` belong to the operator or
  to peer sessions. The bed labels everything `derate.testbed=<name>` and
  touches nothing else. To run a second bed beside it, set `TESTBED_NAME`
  and `TESTBED_PORT`, and pick another 18xxx port.
- **Memory is shared with everything else on the box.** The gate plans against
  live MemAvailable, so a launch that fit ten minutes ago can be refused now
  because a peer started a model. That refusal is correct, not a bed bug. Read
  `grep MemAvailable /proc/meminfo` and `nvidia-smi --query-compute-apps=pid,used_memory --format=csv`,
  then pick a model that fits. Do not stop somebody else's workload to make
  room.
- **The trace is honest only on a quiet node.** A peer's launch on the same
  node moves the trough too. Report the node's trough beside what else was
  running, never as the launch's own figure.

## What `up` does, and why each piece is there

`docker/README.md`'s run line is enough for a single-node coordinator. It is
not enough for a multi-node launch from inside a container. Each fix below was
a failed launch first:

| Symptom (sparkrun output) | Cause | What the bed does |
|---|---|---|
| `Bad owner or permissions on /root/.ssh/config` | `~/.ssh` is bind-mounted owned by uid 1000; root's ssh refuses it | mounts it at `/host-ssh` and copies it in root-owned |
| `root@host: Permission denied (publickey)` | sparkrun builds `user@host` from `$USER`; plain ssh uses root; sparkrun also dials the IB addresses (`10.100.x.x`) | `USER=$SSH_USER`, plus `Host *` / `User $SSH_USER` in root's ssh config |
| 21 GB of weights in the container's writable layer; then `rsync: mkdir "/root/.cache/huggingface/..." Permission denied` on the hosts | sparkrun derives every cache path from `$HOME`, locally and on the remote end | `HOME=/home/<user>`, with the host's HF cache and sparkrun config mounted at the same paths (ssh still reads `/root/.ssh`, which it gets from passwd, not `$HOME`) |
| `[Errno 2] No such file or directory: 'rsync'` | sparkrun syncs weights with rsync; the image had none | installed by the wrapper (now also in the `Dockerfile`) |
| `Head node failed to become ready` after 128 s while vLLM is listening on :25000 | sparkrun checks the master port with `nc -z localhost 25000`. When the head is this machine it runs that LOCALLY, inside the coordinator container, which had no `nc` | installed by the wrapper (now also in the `Dockerfile`) |
| residency probe: `ValidationError for ModelConfig` | the probe used to bind-mount a temp dir, a container path that does not exist on the docker host | `resolver/residency.py` (planner step 1) must send them on stdin: the coordinator container's temp dir is not a path on the docker host |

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
  (`docker exec derate-testbed cat ...`). While sparkrun's containers are up,
  `docker exec <sparkrun_..._node_0> tail /tmp/sparkrun_serve.log` is the
  engine's own output: a solo or cluster rank logs there, not to `docker logs`.
- **A failed launch's containers must disappear.** Check with
  `docker ps | grep sparkrun_` on both hosts. If any survive, that is a
  teardown bug, and the place to look is the failure path in `deploy/manager.py`.

## Results so far

Recorded 2026-12-02:

- `Qwen/Qwen3-4B` at TP=2 across spark-26af and spark-4d38 reached READY in
  3m41s and served `/v1` (`-tp2`).
  - The gate charged 20.5 GiB per rank.
  - spark-4d38's trough was 10.4 GiB used.
  - spark-26af's trough was confounded by peers' workloads.
- Two derate bugs found here:
  - the image lacked `nc` and rsync, which broke every multi-node launch whose
    head is the coordinator's own machine (fixed in the `Dockerfile`);
  - a sparkrun run that exits 1 after printing `Cluster:` leaves both ranks
    running, because `LaunchError` drops the id. The fix extends the
    failed-launch teardown in the uncommitted deploy rewrite and lands with it.

## Tear down

`$T down` stops every live deployment through derate, so sparkrun removes
its containers on both hosts. It then removes the coordinator, the worker,
both volumes and the local state folder. Confirm with `docker ps --filter label=derate.testbed` and
`docker ps | grep sparkrun_` on both hosts.
