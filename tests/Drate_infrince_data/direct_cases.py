"""The ``--direct`` variant of ``tests/Drate_infrince.py --live``: one rank
started through the local node agent, with no coordinator record.

For an engine the coordinator correctly refuses to place here (llama.cpp on
a GPU estate: `flags.placement_refusal` is an accounting refusal, Drate_infrince/README.md),
the live matrix would otherwise be REFUSED in every cell. This renders the
same ``WorkloadStart`` the launcher would (``command.render`` over a
synthetic one-node context), posts it to ``POST /agent/workloads`` itself
with ``needs_gpu=False`` and ``ephemeral=True``, and runs L2-L10 against the
rank's own port. The shared assertions (`live_cases._read_cells`,
`_engine_pid`) are the ones the coordinator path uses; only the driving
differs. Every rank is deleted in a ``finally``.
"""

from __future__ import annotations

import dataclasses
import os
import signal
import time

from backend.models.Drate_infrince import container
from backend.models.Drate_infrince.command import WorkloadStart, render
from backend.models.Drate_infrince.images import image_for
from tests.Drate_infrince_data import cases, function_cases
from tests.Drate_infrince_data.access import Agent, LiveError, docker, raw
from tests.Drate_infrince_data.cases import FAIL, PASS, SKIP, Cell
from tests.Drate_infrince_data.live_cases import GGUF_FILE, GGUF_REPO, Live, _engine_pid, _read_cells


def _await_job(agent: Agent, job_id: str, *, timeout: float = 1800.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, job = agent.call(f"/agent/weights/{job_id}")
        if status != 200 or not isinstance(job, dict):
            raise LiveError(f"GET /agent/weights/{job_id} answered {status}")
        # weightjobs.py writes exactly these: running, paused, done, error.
        if job.get("status") == "done":
            return job
        if job.get("status") == "error":
            raise LiveError(f"weights job ended in error: {job.get('error')}")
        time.sleep(2.0)
    raise LiveError("the weights job did not finish in time")


def direct_start(live: Live, agent: Agent, *, context: int, seqs: int, repo: str = GGUF_REPO,
                 file: str = GGUF_FILE, key: str | None = None) -> tuple[WorkloadStart, dict]:
    """Render one llamacpp rank for this node and start it through the agent."""
    status, job = agent.call("/agent/weights", method="POST",
                             body={"repo": repo, "revision": None, "patterns": [file, "*.json"]})
    if status not in (200, 202):
        raise LiveError(f"POST /agent/weights answered {status}: {job}")
    _await_job(agent, job["job_id"])
    status, found = agent.call(f"/agent/weights/path?repo={repo}&file={file}")
    host_path = (found or {}).get("path") if isinstance(found, dict) else None
    if not host_path or "/hub/" not in host_path:
        raise LiveError(f"the node has no cached {file}: {found}")
    status, port = agent.call("/agent/ports/free?start=8100")
    if status != 200:
        raise LiveError(f"GET /agent/ports/free answered {status}")
    defaults, _ = cases.load_cases()
    image = image_for(live.spec, live.arch)
    ctx = cases.build_context(live.engine, {"context_length": context, "max_concurrent_seqs": seqs,
                                            "port": int(port["port"]), "image": image,
                                            "served_name": "direct"}, defaults)
    container_path = container.HF_CACHE_MOUNT + "/hub/" + host_path.split("/hub/", 1)[1]
    ctx = dataclasses.replace(
        ctx, model_path_in_container=container_path, engine_version="direct", runtime_api_key=key or ctx.runtime_api_key,
        deployment_id=f"direct-{int(time.time()) % 100000}", workload_id=f"dw-{os.urandom(6).hex()}")
    start = dataclasses.replace(render(ctx, 0), needs_gpu=False, ephemeral=True)
    status, row = agent.call("/agent/workloads", method="POST", body=start.to_dict())
    if status != 202:
        raise LiveError(f"POST /agent/workloads answered {status}: {row}")
    live.say(f"started {start.workload_id} on :{start.port}")
    return start, row


def _direct_wait(agent: Agent, start: WorkloadStart, backend: str, *, timeout: float = 600.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, _, _ = raw(backend + "/health", timeout=5)
        if status == 200:
            return
        st, ranks = agent.call(f"/agent/workloads/{start.workload_id}")
        if st == 200 and isinstance(ranks, dict):
            row = (ranks.get("ranks") or [{}])[0]
            if row.get("state") in ("exited", "removed"):
                raise LiveError(f"rank 0 exited with code {row.get('exit_code')}")
        time.sleep(2.0)
    raise LiveError(f"{backend}/health did not answer 200 within {timeout:.0f}s")


def _direct_logs(agent: Agent, workload_id: str, tail: int) -> list[str]:
    status, text = agent.call(f"/agent/workloads/{workload_id}/logs?tail={tail}")
    return text.splitlines() if status == 200 and isinstance(text, str) else []


def run_direct(live: Live) -> dict[str, Cell]:
    """L1-L11 for an engine the coordinator cannot place here, through the
    local agent. L12/L13 need a coordinator record and are SKIP."""
    agent = live.local_agent()
    skip = {"L12": Cell(SKIP, "direct mode has no coordinator record to relaunch"),
            "L13": Cell(SKIP, "direct mode starts one rank on this node")}
    if agent is None:
        return {**{f"L{i}": Cell(SKIP, "no agent token: pass --data-dir") for i in range(1, 12)}, **skip}
    try:
        start, _ = direct_start(live, agent, context=2048, seqs=1)
    except LiveError as exc:
        return {**{f"L{i}": Cell(FAIL, str(exc)) for i in range(1, 12)}, **skip}
    backend = f"http://127.0.0.1:{start.port}"
    cells: dict[str, Cell] = dict(skip)
    try:
        try:
            _direct_wait(agent, start, backend)
            cells["L1"] = Cell(PASS, "health answered on the agent-started rank")
        except LiveError as exc:
            cells["L1"] = Cell(FAIL, str(exc))
            return {**{f"L{i}": Cell(FAIL, f"L1: {exc}") for i in range(2, 12)}, **cells}
        lines = _direct_logs(agent, start.workload_id, 500)
        name = container.container_name(start.workload_id, 0)
        cells.update(_read_cells(live, backend, "direct", lines, name, False))
        cells.update(_direct_kill(live, agent, start, name))
    finally:
        agent.call(f"/agent/workloads/{start.workload_id}", method="DELETE", timeout=120)
    cells.update(_direct_option(live, agent))
    status, _ = agent.call(f"/agent/workloads/{start.workload_id}")
    rc, left = docker("ps", "-a", "--filter", f"label=io.derate.workload={start.workload_id}", "-q")
    cells["L11"] = Cell(PASS) if status == 404 and not left else Cell(
        FAIL, f"after DELETE: GET /agent/workloads/{start.workload_id} answered {status}, containers {left!r}")
    return cells


def run_direct_functions(live: Live) -> dict[str, Cell]:
    """L14 for an engine the coordinator cannot place here."""
    agent, cells = live.local_agent(), {}
    for run in function_cases.RUNS[live.engine]:
        if agent is None:
            cells |= {f"L14/{c}": Cell(SKIP, "no agent token: pass --data-dir") for c in run.checks}
            continue
        repo, _, file = run.model.removeprefix("hf://").rpartition("/")
        try:
            start, _ = direct_start(live, agent, context=run.over["context"], seqs=run.over["concurrency"],
                                    repo=repo, file=file, key=live.api_key)
        except LiveError as exc:
            cells |= {f"L14/{c}": Cell(FAIL, str(exc)) for c in run.checks}
            continue
        backend = f"http://127.0.0.1:{start.port}"
        try:
            _direct_wait(agent, start, backend)
            cells |= function_cases.check(
                function_cases.Asked(live, start.deployment_id, "direct", backend, backend), run)
        except LiveError as exc:
            cells |= {f"L14/{c}": Cell(FAIL, str(exc)) for c in run.checks}
        finally:
            agent.call(f"/agent/workloads/{start.workload_id}", method="DELETE", timeout=120)
    return cells


def _direct_kill(live: Live, agent: Agent, start: WorkloadStart, name: str) -> dict[str, Cell]:
    pid = _engine_pid(live, name, start.workload_id)
    if not pid:
        return {"L10": Cell(FAIL, "could not find the engine's PID")}
    os.kill(pid, signal.SIGKILL)
    deadline = time.time() + 15.0
    while time.time() < deadline:
        status, ranks = agent.call(f"/agent/workloads/{start.workload_id}")
        row = (ranks.get("ranks") or [{}])[0] if status == 200 and isinstance(ranks, dict) else {}
        if row.get("state") == "exited":
            return {"L10": Cell(PASS if row.get("exit_code") == 137 else FAIL,
                                "" if row.get("exit_code") == 137 else f"exit_code {row.get('exit_code')}")}
        time.sleep(1.0)
    return {"L10": Cell(FAIL, "the agent's table did not show the rank exited within 15 s")}


def _direct_option(live: Live, agent: Agent) -> dict[str, Cell]:
    key = "L9/context 2048 x seqs 2"
    try:
        start, _ = direct_start(live, agent, context=2048, seqs=2)
    except LiveError as exc:
        return {key: Cell(FAIL, str(exc))}
    try:
        _direct_wait(agent, start, f"http://127.0.0.1:{start.port}")
        if "--ctx-size" not in start.argv or start.argv[start.argv.index("--ctx-size") + 1] != "4096":
            return {key: Cell(FAIL, f"--ctx-size is not 4096 in {start.argv}")}
        # The pool is context x seqs (4096) and llama.cpp divides it by its
        # slots, so each sequence gets the 2048 the operator asked for. `1024`
        # is what a launch that forgot to multiply would print.
        if not any("n_ctx_slot = 2048" in line for line in _direct_logs(agent, start.workload_id, 2000)):
            return {key: Cell(FAIL, "the log never printed n_ctx_slot = 2048")}
        return {key: Cell(PASS)}
    except LiveError as exc:
        return {key: Cell(FAIL, str(exc))}
    finally:
        agent.call(f"/agent/workloads/{start.workload_id}", method="DELETE", timeout=120)
