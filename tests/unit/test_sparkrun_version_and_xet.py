"""`sparkrun --version` is asked once per binary, and hub downloads skip xet.

The version is read on every launch, plan preview and relaunch
(`internal_api._launcher_version`), and each ask was a Python CLI cold start
with a 15 s leash, run synchronously. The xet default is SPARKRUN-LIMITATIONS.md
section 1: sparkrun's pinned hf_xet measured 4.5 MB/s and then stalled where
plain HTTPS ran at 96 MB/s.
"""

from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace

from backend.models.deploy import prefetch as prefetch_mod
from backend.models.deploy.sparkrun import SparkrunAdapter, sparkrun_env


class _CountingAdapter(SparkrunAdapter):
    def __init__(self, binary, answers):
        super().__init__(binary=binary, env={"PATH": "/usr/bin"})
        self.answers = list(answers)
        self.calls = 0

    def _run(self, argv, *, timeout, env=None):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        out, rc = answer
        return subprocess.CompletedProcess(argv, rc, out, "")


def _binary(tmp_path, body="#!/bin/sh\n"):
    path = tmp_path / "sparkrun"
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


def test_the_version_is_asked_once_per_binary(tmp_path):
    adapter = _CountingAdapter(_binary(tmp_path), [("sparkrun, version 0.2.40", 0)])
    assert adapter.version() == "0.2.40"
    assert adapter.version() == "0.2.40"
    assert adapter.calls == 1


def test_an_upgrade_in_place_is_asked_again(tmp_path):
    binary = _binary(tmp_path)
    adapter = _CountingAdapter(
        binary, [("sparkrun, version 0.2.40", 0), ("sparkrun, version 0.3.8", 0)]
    )
    assert adapter.version() == "0.2.40"
    with open(binary, "a") as f:
        f.write("# upgraded\n")  # size changes, as a reinstall's rewrite does
    assert adapter.version() == "0.3.8"
    assert adapter.calls == 2


def test_a_failed_ask_is_not_kept(tmp_path):
    adapter = _CountingAdapter(
        _binary(tmp_path),
        [
            subprocess.TimeoutExpired(["sparkrun"], 15.0),
            ("", 1),
            ("sparkrun, version 0.2.40", 0),
        ],
    )
    try:
        adapter.version()
    except subprocess.TimeoutExpired:
        pass
    assert adapter.version() is None
    assert adapter.version() == "0.2.40"
    assert adapter.calls == 3


def test_launcher_version_is_asked_through_the_cached_adapter(tmp_path):
    from backend.serving.gateway.internal_api import _launcher_version

    adapter = _CountingAdapter(_binary(tmp_path), [("sparkrun, version 0.2.40", 0)])
    deployments = SimpleNamespace(adapter=adapter)
    for _ in range(5):  # one plan preview asks once per layout option
        assert _launcher_version(deployments) == "0.2.40"
    assert adapter.calls == 1


# -- xet ---------------------------------------------------------------------


def test_sparkrun_downloads_skip_xet_unless_the_operator_says_otherwise():
    assert sparkrun_env({"PATH": "/usr/bin"})["HF_HUB_DISABLE_XET"] == "1"
    assert sparkrun_env({"HF_HUB_DISABLE_XET": "0"})["HF_HUB_DISABLE_XET"] == "0"
    adapter = SparkrunAdapter(env=None, gated_probe=lambda m: False)
    env = adapter._launch_env("org/model", trust_remote_code=False)
    assert env.get("HF_HUB_DISABLE_XET") in ("1", os.environ.get("HF_HUB_DISABLE_XET"))


def test_the_prefetch_worker_skips_xet_too(tmp_path, monkeypatch):
    seen: dict[str, str] = {}

    class FakePopen:
        def __init__(self, argv, *, env, **kw):
            seen.update(env)

    monkeypatch.setattr(prefetch_mod.subprocess, "Popen", FakePopen)
    for env, expected in (({"PATH": "/usr/bin"}, "1"), ({"HF_HUB_DISABLE_XET": "0"}, "0")):
        seen.clear()
        p = prefetch_mod.Prefetcher(cache_dir=tmp_path, measured_dir=tmp_path, env=env)
        p._jobs["dl-x"] = {"repo_id": "acme/tiny", "revision": None, "patterns": [],
                           "_cache": str(tmp_path)}
        p._spawn("dl-x")
        assert seen["HF_HUB_DISABLE_XET"] == expected
