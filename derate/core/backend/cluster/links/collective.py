"""Run a real NCCL collective between two nodes, and time it.

This is the measurement the ladder in `measure.py` has always wanted and never
had. `NcclMeasurer` is first in that ladder and its docstring calls itself "the
measurement that counts", but `available()` needs `mpirun`, `all_reduce_perf`
and `sendrecv_perf`, none of which are installed anywhere in this estate -- so
every link falls to the `ib_write_bw` rung, whose figure is raw RDMA scaled by
a constant, and whose latency is a one-sided 2-byte write timed by
`ib_write_lat`.

What runs here instead is a two-rank `torch.distributed.all_reduce` **inside
the serving image**, which needs no MPI and no nccl-tests. It is strictly
better evidence than either: it exercises the same NCCL build, the same
transport and the same rails that vLLM's own collectives will, so the number
describes the thing the planner is planning.

**Both ranks are started the way a real launch is started**: one ephemeral
`WorkloadStart` per node, posted to each node agent's `POST /agent/workloads`
(nothing here opens ssh any more; `runner.py` keeps ssh for the `ib_write_bw`
and nccl-tests rungs only). That is what makes the container match a real
launch, which it has to or the number is fiction. `--device /dev/infiniband`
is not a tuning choice: without it NCCL reports `NET/IB : No device found` and
silently drops to its TCP transport over the management LAN -- measured on
this estate, 243 us for an 8 KB all-reduce against 17 us over RoCE, and
0.12 GB/s against 18 at 4 MiB. The node's container executor
(`Drate_infrince/container.py`) emits that device, `--cap-add IPC_LOCK`,
`--ipc host` and `--network host` for every start, so a calibration gets them
for the same reason a deployment does.

**And the bootstrap interface has to be named.** NCCL picks its out-of-band
address itself, and on this estate it picked `10.100.0.2` -- a stray /30 on the
peer's RoCE NIC that the coordinator has no route to -- and hung until the
timeout, which reads exactly like a fabric fault and is not one. Which
interface carries a node's own address is a fact about that machine, so the
start names it through `IFACE_SENTINEL` and each agent substitutes its own.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from backend.models.Drate_infrince.agentclient import (
    AgentClient,
    AgentError,
    NodeRef,
    error_message,
    fan_out,
)
from backend.models.Drate_infrince.command import IFACE_SENTINEL, RUNNING_STATES, WorkloadStart

log = logging.getLogger(__name__)

#: Rendezvous port for the two ranks. Not a served port and not the agent's;
#: high and fixed so a firewall rule can name it.
DEFAULT_PORT = int(os.environ.get("DERATE_NCCL_PORT", "29555"))

#: How long one configuration gets before it is called a failure. A completing
#: run is seconds; this is the budget for a fabric that will not converge.
DEFAULT_TIMEOUT_S = 150.0

#: How often the two agents are asked whether their rank is still running.
POLL_S = 1.0

#: The deployment id both ranks carry. Ephemeral, so nothing adopts or reaps it.
DEPLOYMENT_ID = "links-calibration"

WARMUP, ITERS = 10, 50

#: The program each rank runs. `set_device` BEFORE `init_process_group`, which
#: is the order torch documents -- the other way round builds the communicator
#: before the rank has a current device and hangs on a bootstrap that never
#: completes.
_WORKER = r'''
import json, os, sys, time
import torch, torch.distributed as dist

sizes = [int(x) for x in sys.argv[1].split(",")]
warmup, iters = int(sys.argv[2]), int(sys.argv[3])

torch.cuda.set_device(0)
dist.init_process_group(backend="nccl")
rank = dist.get_rank()
n = dist.get_world_size()

def loaded_nccl():
    # torch.cuda.nccl.version() reports what torch was COMPILED against and
    # differs from what loads (2.29.7 vs 2.31.2 in this image). Only the live
    # handle describes the code that will actually run.
    try:
        import ctypes
        lib = ctypes.CDLL("libnccl.so.2")
        v = ctypes.c_int(); lib.ncclGetVersion(ctypes.byref(v)); m = v.value
        major = m // 10000 if m >= 20000 else m // 1000
        rest = m - major * (10000 if m >= 20000 else 1000)
        return "%d.%d.%d" % (major, rest // 100, rest % 100)
    except Exception:
        return None

out = {"rank": rank, "world": n, "nccl": loaded_nccl(), "rows": []}
for nbytes in sizes:
    t = torch.ones(max(1, nbytes // 2), dtype=torch.float16, device="cuda")
    for _ in range(warmup):
        dist.all_reduce(t)
    torch.cuda.synchronize()
    start = time.perf_counter()
    for _ in range(iters):
        dist.all_reduce(t)
    torch.cuda.synchronize()
    per = (time.perf_counter() - start) / iters
    # A ring all-reduce moves 2*S*(n-1)/n bytes per rank, which is the same
    # figure comm.py::tensor_bytes_per_step charges.
    moved = 2.0 * nbytes * (n - 1) / n
    out["rows"].append({"bytes": nbytes, "us": per * 1e6,
                        "busbw_gbps": (moved / per) / 1e9})
if rank == 0:
    print("__derate_collective " + json.dumps(out))
dist.destroy_process_group()
'''

#: The ``python3 -c`` token that runs `_WORKER`. A `WorkloadStart` argv token
#: may not carry a newline, so the script travels base64-encoded inside a
#: one-line stub; `sys.argv[1:]` reaches the decoded script unchanged.
_WORKER_STUB = (
    "import base64;exec(base64.b64decode('"
    + base64.b64encode(_WORKER.encode()).decode("ascii")
    + "'))"
)

_MARKER = "__derate_collective "

#: Failures worth naming rather than reporting as "no result". Each of these
#: has cost this project real time being mistaken for something else.
_SIGNATURES = (
    ("local access violation work queue error", "IB queue-pair fault"),
    ("No device found", "the container cannot see /dev/infiniband"),
    ("Network is unreachable", "NCCL chose an unroutable bootstrap address"),
    ("unhandled system error", "NCCL system error"),
    ("Multiple Ranks are using the same GPU", "both ranks landed on one GPU"),
)


@dataclass
class CollectiveResult:
    """One configuration, timed at several sizes, or the reason it did not run."""

    rows: list = field(default_factory=list)
    nccl: str | None = None
    error: str | None = None
    env: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.rows)

    def at(self, nbytes: int) -> dict | None:
        return next((r for r in self.rows if r["bytes"] == nbytes), None)


def workload_start(
    workload_id: str,
    rank: int,
    *,
    image: str,
    sizes: list,
    master_addr: str,
    port: int,
    env: dict,
) -> WorkloadStart:
    """The start one rank is posted with. Rank 0 is the master."""
    return WorkloadStart(
        workload_id=workload_id,
        deployment_id=DEPLOYMENT_ID,
        rank=rank,
        engine="",
        engine_version="",
        image=image,
        argv=("python3", "-c", _WORKER_STUB,
              ",".join(str(s) for s in sizes), str(WARMUP), str(ITERS)),
        env=(
            ("MASTER_ADDR", master_addr),
            ("MASTER_PORT", str(port)),
            ("WORLD_SIZE", "2"),
            ("RANK", str(rank)),
            ("NCCL_SOCKET_IFNAME", IFACE_SENTINEL),
            *sorted(env.items()),
        ),
        gpu_ids=None,
        needs_gpu=True,
        shm_size="2g",
        mount_hf_cache=False,
        port=None,
        path_env=None,
        ephemeral=True,
    )


def _parse(text: str) -> dict | None:
    for line in (text or "").splitlines():
        if line.startswith(_MARKER):
            try:
                return json.loads(line[len(_MARKER):])
            except ValueError:
                return None
    return None


def _classify(output: str) -> str:
    for needle, said in _SIGNATURES:
        if needle in output:
            return said
    return "the collective did not complete"


def run_collective(
    *,
    image: str,
    sizes: list,
    local: NodeRef,
    peer: NodeRef,
    env: dict | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    port: int = DEFAULT_PORT,
    client: AgentClient,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> CollectiveResult:
    """Time an all_reduce between *local* (rank 0) and *peer* (rank 1).

    `local.host` is the rendezvous address and must be one the PEER can reach
    back on -- not `127.0.0.1`, which makes rank 1 dial its own loopback and
    both ranks wait out the timeout.

    Never raises. A fabric that will not converge is a result, and it comes
    back as `error` with the signature named where one is recognised; an
    agent that refused or could not be asked is an `error` in its own words.
    Whatever happened, both ranks are DELETEd before this returns.
    """
    env = dict(env or {})
    if not local.host or local.host.startswith("127."):
        return CollectiveResult(
            error="master_addr must be an address the peer can reach, not loopback", env=env
        )

    workload_id = "dw-" + secrets.token_hex(6)
    refs = (local, peer)
    starts = [
        (ref, workload_start(workload_id, rank, image=image, sizes=sizes,
                             master_addr=local.host, port=port, env=env))
        for rank, ref in enumerate(refs)
    ]
    deadline = clock() + timeout_s
    path = f"/agent/workloads/{workload_id}"
    try:
        posted = fan_out(
            starts,
            lambda item: client.post(item[0], "/agent/workloads", item[1].to_dict(), timeout=timeout_s),
            deadline=deadline,
            clock=clock,
        )
        refused = _refusal(starts, posted)
        if refused is not None:
            return CollectiveResult(error=refused, env=env)

        finished = _wait_for_exit(client, refs, path, deadline, clock, sleep)
        text = _tail(client, local, workload_id, 0)
        blob = _parse(text)
        if blob is not None:
            return CollectiveResult(rows=blob["rows"], nccl=blob.get("nccl"), env=env)
        # No result line: let `_classify` see NCCL's own words from both ranks.
        text = "\n".join((text, _tail(client, peer, workload_id, 1)))
        error = _classify(text)
        if not finished:
            log.info("collective %s: still running after %.0fs", workload_id, timeout_s)
        return CollectiveResult(error=error, env=env)
    except Exception as exc:  # noqa: BLE001 -- the contract is "never raises"
        log.warning("collective %s failed", workload_id, exc_info=True)
        return CollectiveResult(error=str(exc), env=env)
    finally:
        fan_out(
            refs,
            lambda ref: client.delete(ref, path, params={"grace": 5}),
            deadline=clock() + DEFAULT_TIMEOUT_S,
            clock=clock,
        )


def _refusal(starts: list, posted: list) -> str | None:
    """The first rank an agent did not accept, in the agent's words."""
    for (ref, start), outcome in zip(starts, posted):
        if isinstance(outcome, Exception):
            return str(outcome) if isinstance(outcome, AgentError) else f"{ref.node_id}: {outcome}"
        status, payload = outcome
        if status != 202:
            return f"{ref.node_id}: refused rank {start.rank}: {error_message(payload)}"
    return None


def _wait_for_exit(
    client: AgentClient,
    refs: tuple[NodeRef, NodeRef],
    path: str,
    deadline: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> bool:
    """True once neither rank is running any more; False at the deadline."""
    while True:
        answers = fan_out(
            refs, lambda ref: client.get(ref, path), deadline=deadline, clock=clock
        )
        if all(_rank_done(a) for a in answers):
            return True
        if clock() >= deadline:
            return False
        sleep(POLL_S)


def _rank_done(answer: object) -> bool:
    """A rank that has left `running`, or a row the agent no longer has."""
    if isinstance(answer, Exception):
        return False
    status, payload = answer
    if status == 404:
        return True
    if status != 200 or not isinstance(payload, dict):
        return False
    rows = [r for r in payload.get("ranks") or [] if isinstance(r, dict)]
    return bool(rows) and all(r.get("state") not in RUNNING_STATES for r in rows)


def _tail(client: AgentClient, ref: NodeRef, workload_id: str, rank: int) -> str:
    """The rank's whole log, or the sentence for a node that could not be read."""
    text = client.tail(ref, workload_id, rank, 2000)
    return text if text is not None else f"{ref.node_id}: its log could not be read\n"
