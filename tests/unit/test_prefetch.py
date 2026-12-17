"""Hub weight prefetch: the download machinery (a real subprocess per job,
paused by signal) and the gateway's client of it on the coordinator's own
node agent."""

from __future__ import annotations

import os
import textwrap
import time
from pathlib import Path

import pytest

from backend.cluster.registry import modelcache
from backend.models.Drate_infrince.agentclient import AgentError
from backend.models.Drate_infrince.weightjobs import WeightJobs
from backend.models.deploy.prefetch import Prefetcher
from tests import fixtures as fx
from tests.unit.fakes import FakeAgentClient, FakeRegistry

REPO = "acme/tiny"

FAKE_WORKER = textwrap.dedent('''
    import argparse, os, sys, time
    p = argparse.ArgumentParser()
    p.add_argument("--repo"); p.add_argument("--revision"); p.add_argument("--cache-dir")
    p.add_argument("--pattern", action="append", default=[])
    a = p.parse_args()
    if os.environ.get("FAKE_FAIL"):
        print("derate-prefetch-error: repo is gated", file=sys.stderr); sys.exit(1)
    blobs = os.path.join(a.cache_dir, "models--" + a.repo.replace("/", "--"), "blobs")
    os.makedirs(blobs, exist_ok=True)
    chunks = int(os.environ.get("FAKE_CHUNKS", "4"))
    for i in range(chunks):
        path = os.path.join(blobs, "b%d" % i)
        if not os.path.exists(path):
            with open(path, "wb") as f:
                f.write(b"x" * 1000)
            time.sleep(float(os.environ.get("FAKE_SLEEP", "0.3")))
    sys.exit(0)
''')


@pytest.fixture
def worker_dir(tmp_path: Path) -> Path:
    d = tmp_path / "mods"
    d.mkdir()
    (d / "fake_prefetch_worker.py").write_text(FAKE_WORKER)
    return d


def _make(tmp_path: Path, worker_dir: Path, **env) -> WeightJobs:
    cache = tmp_path / "hub"
    cache.mkdir(exist_ok=True)
    return WeightJobs(
        cache, worker_module="fake_prefetch_worker",
        poll_s=0.05, env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(worker_dir), **env},
    )


def _wait(pred, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_rate_and_eta_come_from_successive_ticks_and_pause_clears_them(tmp_path, monkeypatch):
    from collections import deque

    import backend.models.Drate_infrince.weightjobs as weightjobs

    cache = tmp_path / "hub"
    cache.mkdir()
    p = WeightJobs(cache)
    sizes = iter([0, 100])
    clock = iter([1000.0, 1001.0])
    monkeypatch.setattr(WeightJobs, "_measure", staticmethod(lambda c, r: next(sizes)))
    monkeypatch.setattr(weightjobs.time, "time", lambda: next(clock))
    p._jobs["dl-x"] = {
        "download_id": "dl-x", "repo_id": REPO, "total": 1100, "completed": 0,
        "status": "running", "error": None, "finished_at": None,
        "rate_bps": None, "eta_s": None, "_cache": str(cache), "_samples": deque(maxlen=5),
    }

    class _Live:
        stderr = None

        def poll(self):
            return None

    p._procs["dl-x"] = _Live()
    p.tick()
    assert p._jobs["dl-x"]["rate_bps"] is None  # one sample is not a rate
    p.tick()
    assert p._jobs["dl-x"]["rate_bps"] == 100
    assert p._jobs["dl-x"]["eta_s"] == 10

    p._procs.pop("dl-x")
    job = p.pause("dl-x")
    assert job["rate_bps"] is None and job["eta_s"] is None
    assert not p._jobs["dl-x"]["_samples"]


def _job(p: WeightJobs, did: str) -> dict:
    return next(j for j in p.list() if j["download_id"] == did)


def test_start_progress_pause_resume_done(tmp_path, worker_dir):
    p = _make(tmp_path, worker_dir, FAKE_CHUNKS="8", FAKE_SLEEP="0.4")
    try:
        job = p.start(REPO, patterns=["*.safetensors"], total_bytes=8000)
        did = job["download_id"]
        assert did.startswith("dl-") and job["status"] == "running"
        assert _wait(lambda: _job(p, did)["completed"] >= 1000)

        proc = p._procs[did]
        paused = p.pause(did)
        assert paused["status"] == "paused"
        assert proc.poll() is not None, "pause must end the worker process"
        frozen = _job(p, did)["completed"]
        time.sleep(0.3)
        assert _job(p, did)["completed"] == frozen and _job(p, did)["status"] == "paused"

        # Starting the same download again hands back the paused job; the
        # whole repository is a different download (invariant 2: one job per
        # repo, revision AND patterns), so it is a job of its own.
        assert p.start(REPO, patterns=["*.safetensors"], total_bytes=8000)["download_id"] == did
        whole = p.start(REPO, total_bytes=8000)["download_id"]
        assert whole != did
        p.cancel(whole)

        assert p.resume(did)["status"] == "running"
        assert _wait(lambda: _job(p, did)["status"] == "done")
        done = _job(p, did)
        assert done["completed"] == 8000 and done["error"] is None
        assert done["finished_at"] is not None
    finally:
        p.shutdown()


def test_worker_error_line_becomes_the_error(tmp_path, worker_dir):
    p = _make(tmp_path, worker_dir, FAKE_FAIL="1")
    try:
        did = p.start(REPO, total_bytes=None)["download_id"]
        assert _wait(lambda: _job(p, did)["status"] == "error")
        assert _job(p, did)["error"] == "repo is gated"
    finally:
        p.shutdown()


def test_cancel_removes_the_record_and_keeps_blobs(tmp_path, worker_dir):
    p = _make(tmp_path, worker_dir, FAKE_CHUNKS="50", FAKE_SLEEP="0.2")
    try:
        did = p.start(REPO, total_bytes=50000)["download_id"]
        assert _wait(lambda: _job(p, did)["completed"] > 0)
        proc = p._procs[did]
        assert p.cancel(did) is True
        assert proc.poll() is not None
        assert all(j["download_id"] != did for j in p.list())
        blobs = tmp_path / "hub" / modelcache.folder_for(REPO) / "blobs"
        assert any(blobs.iterdir())
        assert p.cancel(did) is False
        assert p.pause(did) is None and p.resume(did) is None
    finally:
        p.shutdown()


# -- the client --------------------------------------------------------------


class _LocalRegistry(FakeRegistry):
    local_node_id = "spark-01"


JOB = {"download_id": "dl-7", "repo_id": REPO, "revision": None, "patterns": ["*.gguf"],
       "total": 500, "completed": 0, "status": "running", "error": None,
       "started_at": 1.0, "finished_at": None, "rate_bps": None, "eta_s": None}


def _client() -> tuple[Prefetcher, FakeAgentClient]:
    registry = _LocalRegistry(fx.SPARK_01)
    agent = FakeAgentClient(registry)
    return Prefetcher(registry, client=agent), agent


def test_start_posts_to_the_local_agent_and_answers_the_job():
    p, agent = _client()
    agent.script["POST spark-01 /agent/weights"] = (202, {"job_id": "dl-7", **JOB})
    job = p.start(REPO, patterns=("*.gguf",), total_bytes=500)
    assert job == JOB and "job_id" not in job
    (call,) = agent.of("POST", r"^/agent/weights$")
    assert call[1] == "spark-01"
    assert call[3] == {"repo": REPO, "revision": None, "patterns": ["*.gguf"], "total_bytes": 500}


def test_an_agent_refusal_is_a_value_error_with_its_sentence():
    p, agent = _client()
    agent.script["POST spark-01 /agent/weights"] = (
        409, {"code": "weights_unavailable", "message": "no HuggingFace cache directory is configured on this node."},
    )
    with pytest.raises(ValueError, match="no HuggingFace cache directory is configured on this node."):
        p.start(REPO, total_bytes=1)
    agent.script["POST spark-01 /agent/weights"] = AgentError("spark-01", "unreachable (ConnectError: refused)")
    with pytest.raises(ValueError, match="coordinator's own node agent could not be asked: unreachable"):
        p.start(REPO, total_bytes=1)


def test_pause_resume_cancel_get_and_list_follow_the_agents_answers():
    p, agent = _client()
    agent.script["POST spark-01 /agent/weights/dl-7/pause"] = (200, {**JOB, "status": "paused"})
    agent.script["POST spark-01 /agent/weights/dl-7/resume"] = (200, JOB)
    agent.script["POST spark-01 /agent/weights/dl-x/pause"] = (404, {"code": "unknown_job"})
    agent.script["DELETE spark-01 /agent/weights/dl-7"] = (200, {"cancelled": True})
    agent.script["DELETE spark-01 /agent/weights/dl-x"] = (404, {"code": "unknown_job"})
    agent.script["GET spark-01 /agent/weights/dl-7"] = (200, JOB)
    agent.script["GET spark-01 /agent/weights/dl-x"] = (404, {"code": "unknown_job"})
    agent.script["GET spark-01 /agent/weights"] = (200, {"jobs": [JOB]})
    assert p.pause("dl-7")["status"] == "paused"
    assert p.resume("dl-7")["status"] == "running"
    assert p.pause("dl-x") is None
    assert p.cancel("dl-7") is True and p.cancel("dl-x") is False
    assert p.get("dl-7") == JOB and p.get("dl-x") is None
    assert p.list() == [JOB]
    p.shutdown()
    assert agent.closed


def test_without_a_registry_nothing_can_be_asked():
    p = Prefetcher(None, client=FakeAgentClient(FakeRegistry()))
    with pytest.raises(ValueError, match="the coordinator's own node agent could not be asked"):
        p.start(REPO, total_bytes=1)
    assert p.list() == [] and p.pause("dl-7") is None and p.cancel("dl-7") is False
    # A registry that names a node the client cannot address is the same.
    absent = _LocalRegistry()  # local_node_id set, no such node
    p = Prefetcher(absent, client=FakeAgentClient(absent))
    with pytest.raises(ValueError, match="could not be asked"):
        p.start(REPO, total_bytes=1)
    assert p.list() == []


# -- routes ------------------------------------------------------------------


class _FakeRegistry:
    def __init__(self):
        self.jobs: dict[str, dict] = {}
        self.started: list[tuple] = []

    def start(self, repo_id, *, revision=None, patterns=(), total_bytes):
        self.started.append((repo_id, tuple(patterns), total_bytes))
        job = {"download_id": "dl-abc", "repo_id": repo_id, "revision": revision,
               "patterns": list(patterns), "total": total_bytes, "completed": 10,
               "status": "running", "error": None, "started_at": 1.0, "finished_at": None}
        self.jobs[job["download_id"]] = job
        return dict(job)

    def _set(self, did, status):
        if did not in self.jobs:
            return None
        self.jobs[did]["status"] = status
        return dict(self.jobs[did])

    def pause(self, did):
        return self._set(did, "paused")

    def resume(self, did):
        return self._set(did, "running")

    def cancel(self, did):
        return self.jobs.pop(did, None) is not None

    def list(self):
        return [dict(j) for j in self.jobs.values()]

    def shutdown(self):
        pass


def test_download_routes_and_activity_rows(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.models.deploy import prefetch
    from backend.serving.gateway import create_app, internal_api
    from backend.models.resolver.hf import ModelInfo
    from tests.unit.test_gateway import GIB, _pull_setup

    fake = _FakeRegistry()
    internal_api._DOWNLOADS.clear()
    deps, _, _ = _pull_setup(size=0, free_bytes=GIB)

    class _Client:
        def model_info(self, model_id, revision="main"):
            return ModelInfo(model_id=model_id, sha="s", siblings=(), safetensors=None, gguf=None, tags=(), file_sizes={
                "model.safetensors": 1000, "config.json": 10, "q4.gguf": 500, "README.md": 7,
                "q2-00001-of-00002.gguf": 300, "q2-00002-of-00002.gguf": 400,
            })

    monkeypatch.setattr(deps.resolver, "client", _Client(), raising=False)
    with TestClient(create_app(deps)) as client:
        # After startup: the lifespan configures the real client over deps.registry.
        monkeypatch.setattr(prefetch, "_DEFAULT", fake)
        assert client.post("/api/downloads", json={"model_id": "not a repo"}).status_code == 400
        r = client.post("/api/downloads", json={"model_id": "acme/tiny"})
        assert r.status_code == 202, r.text
        assert fake.started[-1][2] == 1010
        # The files a launch of that GGUF downloads, so the download is the launch's.
        r = client.post("/api/downloads", json={"model_id": "acme/tiny", "gguf_file": "q4.gguf"})
        assert fake.started[-1] == ("acme/tiny", ("q4.gguf", "*.json"), 510)
        split = ("q2-00001-of-00002.gguf", "q2-00002-of-00002.gguf", "*.json")
        r = client.post("/api/downloads", json={"model_id": "acme/tiny", "gguf_file": split[0]})
        assert fake.started[-1] == ("acme/tiny", split, 710)

        assert client.post("/api/downloads/dl-abc/pause").json()["status"] == "paused"
        rows = client.get("/api/activity").json()["downloads"]
        hub = [r for r in rows if r["kind"] == "hub"]
        assert hub and hub[0]["download_id"] == "dl-abc" and hub[0]["paused"] is True
        assert hub[0]["provider"] == "Hugging Face" and hub[0]["model"] == "acme/tiny"
        assert hub[0]["done"] is False
        assert client.post("/api/downloads/dl-abc/resume").json()["status"] == "running"
        assert client.delete("/api/downloads/dl-abc").status_code == 204
        missing = client.post("/api/downloads/dl-abc/pause")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "download_not_found"


def test_the_worker_skips_the_folders_that_hold_the_weights_again(monkeypatch, tmp_path):
    """gpt-oss ships its weights three times: 61 GiB of them was a 182 GiB
    download, and it ran a 35 GB disk down to 7 (3090, 2026-12-15)."""
    import fnmatch

    from backend.models.deploy import prefetch_worker

    asked = {}
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda **kw: asked.update(kw))
    assert prefetch_worker.main(["--repo", "openai/gpt-oss-120b", "--cache-dir", str(tmp_path)]) == 0
    skipped = lambda name: any(fnmatch.fnmatch(name, p) for p in asked["ignore_patterns"])  # noqa: E731
    assert skipped("original/model--00001-of-00007.safetensors") and skipped("metal/model.bin")
    # A folder an engine does load from -- a pipeline's parts -- is kept.
    assert not skipped("text_encoder/model.safetensors")
    assert not skipped("model-00000-of-00014.safetensors")


@pytest.mark.parametrize(("free", "left", "whose", "started"), [
    (300, 0, "wanted", False), (341, 0, "wanted", True), (300, 41, "wanted", True), (300, 41, "another", False)])
def test_a_download_the_disk_cannot_hold_never_starts(monkeypatch, tmp_path, capsys, free, left, whose, started):
    """DeepSeek V4.1 is 341 GiB. Run out of disk at 300 and the machine has no
    model and no disk either. What an interrupted download of the same file left
    counts; another file's, in a repository of many, frees nothing."""
    from types import SimpleNamespace

    from backend.models.deploy import prefetch_worker

    gib, calls = 2**30, []

    def download(dry_run=False, **kw):
        calls.append(dry_run)
        return [SimpleNamespace(file_size=341 * gib, will_download=True, filename="f.gguf", commit_hash="c"),
                SimpleNamespace(file_size=90 * gib, will_download=False)] if dry_run else "there"

    blobs = tmp_path / "models--a--b" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "x.incomplete").write_bytes(b"")
    monkeypatch.setattr("huggingface_hub.get_hf_file_metadata",
                        lambda url: SimpleNamespace(etag="x" if whose == "wanted" else "y"))
    real = Path.stat
    monkeypatch.setattr(Path, "stat", lambda p, **kw: SimpleNamespace(st_blocks=left * gib // 512)
                        if p.name == "x.incomplete" else real(p, **kw))
    monkeypatch.setattr("huggingface_hub.snapshot_download", download)
    monkeypatch.setattr(prefetch_worker.shutil, "disk_usage", lambda p: SimpleNamespace(free=free * gib))
    code = prefetch_worker.main(["--repo", "a/b", "--cache-dir", str(tmp_path)])
    assert (code == 0) is started and (False in calls) is started
    if not started:
        assert capsys.readouterr().err == (
            "derate-prefetch-error: 341.0 GiB still to fetch and 300.0 GiB free on the disk holding "
            f"{tmp_path}. Free 41.0 GiB there, or choose a smaller model.\n")
