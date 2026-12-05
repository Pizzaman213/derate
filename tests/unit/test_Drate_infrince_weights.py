"""`WeightJobs`, the node's weight downloads: dedup, the cache walk, and the
identity the worker runs as. No daemon and no network: the worker module is a
name that does not exist, or Popen is replaced outright."""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.models.Drate_infrince.weightjobs import WeightJobs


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
                                                   sib("config.json", 1), sib("q4.gguf", 50), sib("README.md", None)])

    monkeypatch.setattr("huggingface_hub.HfApi", lambda: Api())
    assert weightjobs.hub_total("acme/x", None, ()) == 351
    assert weightjobs.hub_total("acme/x", None, ["q4.gguf", "*.json"]) == 51
    assert weightjobs.hub_total("acme/x", None, ["*.bin"]) is None
