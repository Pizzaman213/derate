"""`WeightJobs`, the node's weight downloads: dedup, the cache walk, and the
identity the worker runs as. No daemon and no network: the worker module is a
name that does not exist, or Popen is replaced outright."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from backend.models.Drate_infrince.weightjobs import WeightJobs
from backend.models.Drate_infrince.launcher import LaunchError
from tests import fixtures as fx
from tests.unit.test_launcher import IMAGE, _Clock, _launch, _launcher


def test_weights_jobs_dedup_on_repo_revision_and_patterns(tmp_path):
    """Invariant 2: one job per (repo, revision, patterns). The same triple
    joins the running job; another pattern set for the same repo (the GGUF
    blob beside the whole repository) is its own download."""
    import subprocess

    (tmp_path / "hub").mkdir()
    jobs = WeightJobs(tmp_path / "hub", worker_module="nonexistent_worker", poll_s=0.05)
    # A worker that stays up for the length of the test, so every job is
    # still `running` when the next request arrives.
    jobs._spawn = lambda did: jobs._procs.__setitem__(  # type: ignore[method-assign]
        did, subprocess.Popen(["sleep", "30"], start_new_session=True))
    try:
        whole = jobs.start("acme/tiny", revision=None, patterns=(), total_bytes=None)
        again = jobs.start("acme/tiny", revision=None, patterns=[], total_bytes=None)
        blob = jobs.start("acme/tiny", revision=None, patterns=["q4.gguf", "*.json"], total_bytes=None)
        pinned = jobs.start("acme/tiny", revision="a" * 40, patterns=(), total_bytes=None)
        assert again["download_id"] == whole["download_id"]
        assert len({whole["download_id"], blob["download_id"], pinned["download_id"]}) == 3
        assert jobs.start("acme/tiny", revision=None, patterns=("q4.gguf", "*.json"), total_bytes=None)[
            "download_id"] == blob["download_id"]
    finally:
        jobs.shutdown()


@pytest.fixture
def controlled_jobs(tmp_path, monkeypatch):
    jobs = WeightJobs(tmp_path)
    spawned = []
    monkeypatch.setattr(jobs, "_spawn", spawned.append)
    monkeypatch.setattr(jobs, "_ensure_thread", lambda: None)
    return jobs, spawned


@pytest.mark.parametrize("mode", [None, False, True])
def test_paused_start_resumes_only_with_opt_in(controlled_jobs, mode):
    jobs, spawned = controlled_jobs
    first = jobs.start("acme/tiny", revision="v1", patterns=["*.gguf"], total_bytes=4096)
    did = first["download_id"]
    jobs.pause(did)
    options = {} if mode is None else {"resume_paused": mode}
    joined = jobs.start("acme/tiny", revision="v1", patterns=("*.gguf",), total_bytes=4096, **options)
    assert joined["download_id"] == did
    assert joined["status"] == ("running" if mode else "paused")
    assert spawned == ([did, did] if mode else [did])
    if mode:
        assert jobs.start("acme/tiny", revision="v1", patterns=["*.gguf"], total_bytes=None,
                          resume_paused=True)["download_id"] == did
        assert spawned == [did, did]  # A running match never respawns.


def test_opt_in_still_distinguishes_revisions_and_patterns(controlled_jobs):
    jobs, spawned = controlled_jobs
    first = jobs.start("acme/tiny", revision="v1", patterns=["a.gguf"], total_bytes=None)
    jobs.pause(first["download_id"])
    other_revision = jobs.start("acme/tiny", revision="v2", patterns=["a.gguf"],
                                total_bytes=None, resume_paused=True)
    other_patterns = jobs.start("acme/tiny", revision="v1", patterns=["b.gguf"],
                                total_bytes=None, resume_paused=True)
    assert len({first["download_id"], other_revision["download_id"], other_patterns["download_id"]}) == 3
    assert jobs.get(first["download_id"])["status"] == "paused"
    assert len(spawned) == 3


def test_failed_opt_in_respawn_returns_error_and_explicit_resume_can_retry(controlled_jobs, monkeypatch):
    jobs, spawned = controlled_jobs
    first = jobs.start("acme/tiny", total_bytes=None)
    did = first["download_id"]
    jobs.pause(did)

    def denied(_did):
        raise OSError("worker refused")

    monkeypatch.setattr(jobs, "_spawn", denied)
    failed = jobs.start("acme/tiny", total_bytes=None, resume_paused=True)
    assert failed["download_id"] == did and failed["status"] == "error"
    assert failed["error"] == "worker refused" and failed["finished_at"] is not None
    assert failed["rate_bps"] is None and failed["eta_s"] is None
    monkeypatch.setattr(jobs, "_spawn", spawned.append)
    resumed = jobs.resume(did)
    assert resumed["status"] == "running" and resumed["error"] is None
    assert resumed["finished_at"] is None and spawned == [did, did]


def test_pause_after_atomic_acquisition_wins(controlled_jobs, monkeypatch):
    jobs, spawned = controlled_jobs
    did = jobs.start("acme/tiny", total_bytes=None)["download_id"]
    jobs.pause(did)
    spawning, release, pausing = Event(), Event(), Event()

    def spawn(download_id):
        spawned.append(download_id)
        spawning.set()
        assert release.wait(5)

    def pause():
        pausing.set()
        return jobs.pause(did)

    monkeypatch.setattr(jobs, "_spawn", spawn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        acquisition = pool.submit(jobs.start, "acme/tiny", total_bytes=None, resume_paused=True)
        try:
            assert spawning.wait(5)
            later_pause = pool.submit(pause)
            assert pausing.wait(5)
        finally:
            release.set()
        assert acquisition.result(timeout=5)["status"] == "running"
        assert later_pause.result(timeout=5)["status"] == "paused"
    assert jobs.get(did)["status"] == "paused"
    assert jobs.start("acme/tiny", total_bytes=None)["status"] == "paused"
    assert spawned == [did, did]


def test_the_download_worker_runs_as_the_caches_owner_when_the_agent_is_root(tmp_path, monkeypatch):
    """A root agent (the node container) must not leave root-owned blobs in
    the operator's cache: the worker is spawned as the MOUNTED root's owner
    (hub/'s parent -- hub/ may not exist yet, and a root-made one would pin
    every later download to root), with HOME and a default HF_HOME following
    the uid and root's supplementary groups dropped. A non-root agent, a
    root-owned cache or a missing one add nothing."""
    import os
    import pwd

    from backend.models.Drate_infrince import container

    root = tmp_path / "huggingface"
    cache = root / "hub"
    cache.mkdir(parents=True)
    jobs = WeightJobs(cache)
    asked: list[Path] = []

    def owner(path):
        asked.append(path)
        return (1234, 5678)

    monkeypatch.setattr(container, "cache_owner", owner)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("pw", (), {"pw_dir": "/home/op"})())
    kwargs, env = jobs._worker_user(cache)
    assert asked == [root]
    assert kwargs == {"user": 1234, "group": 5678, "extra_groups": []}
    assert env == {"HOME": "/home/op", "HF_HOME": str(root)}
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: (_ for _ in ()).throw(KeyError(uid)))
    assert jobs._worker_user(cache)[1]["HOME"] == str(root)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert jobs._worker_user(cache) == ({}, {})
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(container, "cache_owner", lambda path: (0, 0))
    assert jobs._worker_user(cache) == ({}, {})
    # A root that is not there is an OSError from the real helper, not a crash.
    monkeypatch.undo()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert jobs._worker_user(tmp_path / "absent" / "hub") == ({}, {})




def test_snapshot_path_walks_the_cache_layout(tmp_path):
    repo = tmp_path / "hub" / "models--Qwen--Qwen2.5-0.5B-Instruct-GGUF"
    snap = repo / "snapshots" / "abcdef0123"
    snap.mkdir(parents=True)
    (repo / "refs").mkdir()
    (repo / "refs" / "main").write_text("abcdef0123\n")
    (snap / "q4.gguf").write_bytes(b"GGUF")
    jobs = WeightJobs(tmp_path / "hub")
    assert jobs.snapshot_path("Qwen/Qwen2.5-0.5B-Instruct-GGUF") == snap
    assert jobs.snapshot_path("Qwen/Qwen2.5-0.5B-Instruct-GGUF", "abcdef0123", "q4.gguf") == snap / "q4.gguf"
    assert jobs.snapshot_path("Qwen/Qwen2.5-0.5B-Instruct-GGUF", "abcd", "q4.gguf") == snap / "q4.gguf"
    assert jobs.snapshot_path("Qwen/Qwen2.5-0.5B-Instruct-GGUF", None, "missing.gguf") is None
    assert jobs.snapshot_path("acme/absent") is None
    with pytest.raises(ValueError, match="no HuggingFace cache"):
        WeightJobs(None).snapshot_path("acme/x")


def test_a_worker_that_cannot_be_spawned_leaves_no_phantom_job(tmp_path, monkeypatch):
    """Root without CAP_SETUID: Popen's privilege drop raises in the child.
    `start` must answer with the refusal the route turns into 409, not a 500
    with a `running` job no process backs; `resume` turns the same failure
    into the job's own error."""
    import subprocess

    (tmp_path / "hub").mkdir()
    jobs = WeightJobs(tmp_path / "hub", worker_module="nonexistent_worker", poll_s=0.05)
    monkeypatch.setattr(jobs, "_worker_user", lambda cache: ({"user": 1000, "group": 1000, "extra_groups": []}, {}))

    def denied(*a, **k):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(subprocess, "Popen", denied)
    with pytest.raises(ValueError, match="cannot run the download as uid 1000"):
        jobs.start("acme/tiny", revision=None, patterns=(), total_bytes=None)
    assert jobs.list() == []
    jobs._jobs["dl-000000000001"] = {
        "download_id": "dl-000000000001", "repo_id": "acme/tiny", "revision": None, "patterns": [],
        "total": None, "completed": 0, "status": "paused", "error": None, "started_at": 0.0,
        "finished_at": None, "rate_bps": None, "eta_s": None, "_cache": str(tmp_path / "hub"), "_samples": [],
    }
    resumed = jobs.resume("dl-000000000001")
    assert resumed["status"] == "error" and "uid 1000" in resumed["error"]


def test_a_job_started_without_a_total_is_sized_off_the_hub_once(tmp_path, monkeypatch):
    """`POST /agent/weights` from a launch carries no total (the coordinator
    has not asked the hub), so the poll thread asks once and the job gains the
    fraction the launch's progress bar fills by. A hub that cannot answer
    leaves `total` None and the download untouched."""
    import subprocess

    from backend.models.Drate_infrince import weightjobs

    (tmp_path / "hub").mkdir()
    jobs = WeightJobs(tmp_path / "hub", worker_module="nonexistent_worker", poll_s=0.05)
    jobs._spawn = lambda did: jobs._procs.__setitem__(  # type: ignore[method-assign]
        did, subprocess.Popen(["sleep", "30"], start_new_session=True))
    asked: list[tuple] = []

    def fake_total(repo, revision, patterns):
        asked.append((repo, revision, patterns))
        return 6_000_000_000 if repo == "acme/big" else None

    monkeypatch.setattr(weightjobs, "hub_total", fake_total)
    try:
        big = jobs.start("acme/big", revision=None, patterns=(), total_bytes=None)
        unknown = jobs.start("acme/unknown", revision="a" * 40, patterns=["*.gguf"], total_bytes=None)
        given = jobs.start("acme/given", revision=None, patterns=(), total_bytes=123)
        jobs._fill_totals()
        jobs._fill_totals()
        assert sorted(asked) == [("acme/big", None, ()), ("acme/unknown", "a" * 40, ("*.gguf",))]
        assert jobs.get(big["download_id"])["total"] == 6_000_000_000
        assert jobs.get(unknown["download_id"])["total"] is None
        assert jobs.get(given["download_id"])["total"] == 123
    finally:
        jobs.shutdown()


def test_hub_total_sums_the_siblings_the_patterns_allow(monkeypatch):
    import types

    from backend.models.Drate_infrince import weightjobs

    class Api:
        def model_info(self, repo, revision=None, files_metadata=False):
            assert files_metadata
            sib = lambda n, b: types.SimpleNamespace(rfilename=n, size=b)  # noqa: E731
            return types.SimpleNamespace(siblings=[sib("a.safetensors", 100), sib("b.safetensors", 200),
                                                   sib("config.json", 1), sib("q4.gguf", 50), sib("README.md", None),
                                                   # Never fetched, so never in the total.
                                                   sib("original/a.safetensors", 300), sib("metal/model.bin", 300)])

    monkeypatch.setattr("huggingface_hub.HfApi", lambda: Api())
    assert weightjobs.hub_total("acme/x", None, ()) == 351
    assert weightjobs.hub_total("acme/x", None, ["q4.gguf", "*.json"]) == 51
    assert weightjobs.hub_total("acme/x", None, ["*.bin"]) is None
    # A file named inside one of those folders is what was asked for.
    assert weightjobs.hub_total("acme/x", None, ["original/a.safetensors", "*.json"]) == 301


def _paused_weights(tmp_path, monkeypatch, agent, *, ignore_option=False):
    """Real job acquisition/pause/resume; only worker execution is synthetic."""
    jobs = WeightJobs(tmp_path / "hub")
    spawns = []
    monkeypatch.setattr(jobs, "_spawn", spawns.append)
    monkeypatch.setattr(jobs, "_ensure_thread", lambda: None)
    job = jobs.start(fx.LLAMA_3_3_70B.model_id, total_bytes=10)
    did = job["download_id"]
    jobs.pause(did)
    spawns.clear()
    default = agent._default

    def answer(method, ref, path, params, body):
        if ref.node_id == "spark-01":
            if method == "POST" and path == "/agent/weights":
                job = jobs.start(
                    body["repo"], revision=body.get("revision"),
                    patterns=body.get("patterns") or (), total_bytes=None,
                    resume_paused=False if ignore_option else body.get("resume_paused", False),
                )
                return 202, {"job_id": job["download_id"], **job}
            if method == "GET" and path == f"/agent/weights/{did}":
                job = jobs.get(did)
                return (200, job) if job else (404, {"code": "unknown_job"})
        return default(method, ref, path, params, body)

    monkeypatch.setattr(agent, "_default", answer)
    return jobs, did, spawns


@pytest.mark.parametrize("two_nodes", [False, True])
@pytest.mark.parametrize("pulling", [False, True])
def test_launch_resumes_the_existing_paused_job_before_creating_containers(
    tmp_path, monkeypatch, two_nodes, pulling,
):
    profiles = (fx.SPARK_01, fx.SPARK_02) if two_nodes else (fx.SPARK_01,)
    launcher, agent = _launcher(*profiles)
    jobs, did, spawns = _paused_weights(tmp_path, monkeypatch, agent)
    if pulling:
        agent.script["GET spark-01 /agent/images"] = [
            (200, {IMAGE: {"present": False}}),
            (200, {IMAGE: {"present": True, "image_id": "sha256:pulled"}}),
        ]
        agent.script["GET spark-01 /agent/images/pull/pj-1"] = [
            (200, {"state": "running", "layers_total": 2, "layers_done": 1}),
            (200, {"state": "done", "layers_total": 2, "layers_done": 2}),
        ]
    before_completion = []

    def complete(reading):
        if reading.status.startswith("spark-01: downloading "):
            before_completion.append((
                jobs.get(did)["status"], len(agent.of("POST", r"^/agent/workloads$")),
            ))
            with jobs._lock:
                jobs._jobs[did].update(status="done", completed=10)

    plan = fx.pp2_plan() if two_nodes else fx.single_node_plan()
    result = _launch(launcher, plan, on_progress=complete)
    assert spawns == [did] and jobs.get(did)["status"] == "done"
    assert before_completion == [("running", 0)]
    assert len(agent.of("POST", r"^/agent/workloads$")) == len(profiles)
    assert len([c for c in agent.of("POST", r"^/agent/weights$") if c[1] == "spark-01"]) == 1
    assert agent.of("GET", rf"^/agent/weights/{did}$")
    assert bool(agent.of("POST", r"^/agent/images/pull$")) == pulling
    if pulling:
        weight_polls = [i for i, call in enumerate(agent.calls)
                        if call[:3] == ("GET", "spark-01", f"/agent/weights/{did}")]
        pull_polls = [i for i, call in enumerate(agent.calls)
                      if call[:3] == ("GET", "spark-01", "/agent/images/pull/pj-1")]
        assert weight_polls[0] < pull_polls[-1]
    assert result.workload_id


@pytest.mark.parametrize("failure", ["respawn", "ignored-option"])
def test_a_failed_paused_job_acquisition_refuses_before_polling_or_workloads(
    tmp_path, monkeypatch, failure,
):
    launcher, agent = _launcher(fx.SPARK_01)
    jobs, did, _ = _paused_weights(
        tmp_path, monkeypatch, agent, ignore_option=failure == "ignored-option",
    )
    if failure == "respawn":
        def denied(_did):
            raise OSError("worker denied")
        monkeypatch.setattr(jobs, "_spawn", denied)
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan())
    assert str(said.value).startswith(f"spark-01: the download of {fx.LLAMA_3_3_70B.model_id}")
    if failure == "respawn":
        assert "error: worker denied" in str(said.value)
        assert jobs.get(did)["status"] == "error"
    else:
        assert "paused" in str(said.value) and "resume the download before launching" in str(said.value)
        assert jobs.get(did)["status"] == "paused"
    assert not agent.of("GET", rf"^/agent/weights/{did}$")
    assert not agent.of("POST", r"^/agent/workloads$")


@pytest.mark.parametrize("outcome", ["external-resume", "deadline", "cancel"])
def test_a_later_operator_pause_is_not_undone_by_the_launch(
    tmp_path, monkeypatch, outcome,
):
    clock = _Clock()
    launcher, agent = _launcher(fx.SPARK_01, clock=clock, launch_timeout_s=4.0)
    jobs, did, spawns = _paused_weights(tmp_path, monkeypatch, agent)
    sleeps = []
    readings = []

    def sleep(seconds):
        assert not agent.of("POST", r"^/agent/workloads$")
        assert jobs.get(did)["status"] == "paused"
        sleeps.append(seconds)
        clock.sleep(seconds)
        if len(sleeps) == 2:
            if outcome == "external-resume":
                jobs.resume(did)
                with jobs._lock:
                    jobs._jobs[did].update(status="done", completed=10)
            elif outcome == "cancel":
                jobs.cancel(did)

    launcher._sleep = sleep

    def pause(reading):
        readings.append(reading.status)
        if reading.status.startswith("spark-01: downloading "):
            jobs.pause(did)

    if outcome == "external-resume":
        _launch(launcher, fx.single_node_plan(), on_progress=pause)
        assert len(agent.of("POST", r"^/agent/workloads$")) == 1
        assert spawns == [did, did]
    else:
        with pytest.raises(LaunchError) as said:
            _launch(launcher, fx.single_node_plan(), on_progress=pause)
        assert ("vanished" if outcome == "cancel" else "deadline") in str(said.value)
        assert not agent.of("POST", r"^/agent/workloads$")
        assert spawns == [did]
        if outcome == "deadline":
            assert jobs.get(did)["status"] == "paused"
    assert len(sleeps) >= 2
    assert any(line.startswith("spark-01: download paused for ") for line in readings)
    assert len(agent.of("POST", r"^/agent/weights$")) == 1
    assert not agent.of("POST", r"/agent/weights/.*/resume$")


