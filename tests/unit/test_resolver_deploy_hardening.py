"""R2/R3/R4/R6/R7/E2/E3/E4/SC-05 record side: remote code is opt-in and
announced, local model paths are confined, hub ids are checked before the
network, launches record what they trusted and ran, and the small file/URL
sinks are sanitised."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.models.Drate_infrince.command import check_extra_args_safe, render
from backend.models.deploy.store import safe_deployment_id
from backend.serving.gateway import create_app
from backend.cluster.registry import shell_config
from backend.models.resolver import ModelResolver
from backend.models.resolver.cache import ShapeCache
from backend.models.resolver.hf import is_hub_id
from backend.models.resolver.types import ModelNotFound
from tests import fixtures as fx
from tests.unit.test_deploy import FakeLauncher, make_manager, wait_for
from tests.unit.test_gateway import FakeDeployments, build_deps
from tests.unit.fakes import launch_ctx

DATA = Path(__file__).resolve().parents[1] / "resolver_data"


def _config(name: str) -> dict:
    return json.loads((DATA / f"{name}.config.json").read_text())


def _argv(**kw):
    return render(
        launch_ctx(
            kw.pop("runtime", "vllm"), shape=fx.GPT_OSS_120B, max_concurrent_seqs=8,
            served_name="m", gpu_memory_utilization=0.5, **kw,
        ),
        0,
    ).argv


# -- R2: --trust-remote-code is opt-in -------------------------------------


@pytest.mark.parametrize("runtime", ["vllm", "sglang", "tts"])
def test_serve_command_has_no_remote_code_flag_unless_set(runtime):
    assert "--trust-remote-code" not in _argv(runtime=runtime)
    assert "--trust-remote-code" in _argv(runtime=runtime, trust_remote_code=True)


def test_custom_command_gets_the_flag_only_from_the_field():
    off = _argv(custom_command=("--max-model-len", "4096"))
    on = _argv(custom_command=("--max-model-len", "4096"), trust_remote_code=True)
    assert "--trust-remote-code" not in off
    assert "--trust-remote-code" in on


@pytest.mark.parametrize(
    "token",
    [
        "--trust-remote-code",
        "--trust-remote-code=true",
        # vLLM rewrites _ to -, and argparse takes an unambiguous abbreviation.
        "--trust_remote_code",
        "--TRUST-REMOTE-CODE",
        "--trust-remote",
        "--trust_remote=1",
    ],
)
def test_the_flag_is_refused_as_free_text(token):
    with pytest.raises(ValueError, match="trust_remote_code field"):
        check_extra_args_safe((token,))
    with pytest.raises(ValueError, match="trust_remote_code field"):
        check_extra_args_safe((token,), field="custom_command")


def test_resolver_flags_auto_map(tmp_path):
    resolver = ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))
    plain = resolver.resolve_config(_config("llama-3.3-70b"), "meta-llama/Llama-3.3-70B")
    assert plain.remote_code is False
    assert not any("--trust-remote-code" in w for w in plain.warnings)

    config = dict(_config("llama-3.3-70b"), auto_map={"AutoModel": "x.Model"})
    res = resolver.resolve_config(config, "evil/typosquat")
    assert res.remote_code is True
    assert any(
        w.startswith("this repository ships Python that --trust-remote-code would execute")
        and "auto_map" in w
        for w in res.warnings
    )


def test_resolver_flags_py_files_in_a_local_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DERATE_MODEL_DIRS", str(tmp_path))
    model = tmp_path / "m"
    model.mkdir()
    (model / "config.json").write_text(json.dumps(_config("llama-3.3-70b")))
    (model / "modeling_evil.py").write_text("import os\n")
    resolver = ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))
    res = resolver.resolve_full(str(model))
    assert res.remote_code is True
    assert any("modeling_evil.py" in w for w in res.warnings)


def test_remote_code_survives_the_cache_round_trip(tmp_path):
    from backend.models.resolver.cache import from_dict, to_dict

    resolver = ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))
    config = dict(_config("llama-3.3-70b"), auto_map={"AutoModel": "x.Model"})
    res = resolver.resolve_config(config, "evil/typosquat")
    assert from_dict(json.loads(json.dumps(to_dict(res)))).remote_code is True


@pytest.mark.parametrize("auto_map,needed", [
    ({"AutoConfig": "x.Config"}, True), ({"AutoModel": "x.Model"}, False), (None, False)])
def test_only_an_auto_map_with_its_own_config_class_needs_trust(tmp_path, auto_map, needed):
    """Qwen4 ships Python and no auto_map, and was refused as untrusted code."""
    from backend.models.resolver.cache import from_dict, to_dict

    resolver = ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))
    res = resolver.resolve_config(dict(_config("llama-3.3-70b"), auto_map=auto_map), "a/b")
    assert res.remote_config is needed
    assert from_dict(json.loads(json.dumps(to_dict(res)))).remote_config is needed


# -- R3: local paths are confined ------------------------------------------


@pytest.fixture
def confined(tmp_path, monkeypatch):
    monkeypatch.setenv("DERATE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DERATE_HF_CACHE", str(tmp_path / "hf"))
    monkeypatch.delenv("DERATE_MODEL_DIRS", raising=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "hf").mkdir()
    return ModelResolver(cache=ShapeCache(directory=tmp_path / "c"))


def test_local_path_outside_roots_is_not_found_without_echoing_it(tmp_path, confined):
    outside = tmp_path / "outside-secret"
    outside.mkdir()
    (outside / "config.json").write_text(json.dumps(_config("llama-3.3-70b")))
    for path in (str(outside), str(tmp_path / "missing-secret"), "~/.docker"):
        with pytest.raises(ModelNotFound) as exc:
            confined.resolve_full(path)
        assert "secret" not in str(exc.value)
        assert ".docker" not in str(exc.value)
    # Same refusal for an existing and a missing path: no existence oracle.
    with pytest.raises(ModelNotFound) as a:
        confined.resolve_full(str(outside))
    with pytest.raises(ModelNotFound) as b:
        confined.resolve_full(str(tmp_path / "missing-secret"))
    assert str(a.value) == str(b.value)


def test_local_path_inside_a_root_still_resolves(tmp_path, confined):
    model = tmp_path / "data" / "m"
    model.mkdir()
    (model / "config.json").write_text(json.dumps(_config("llama-3.3-70b")))
    assert confined.resolve_full(str(model)).shape.total_params > 0


def test_traversal_out_of_a_root_is_refused(tmp_path, confined):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "config.json").write_text(json.dumps(_config("llama-3.3-70b")))
    with pytest.raises(ModelNotFound):
        confined.resolve_full(str(tmp_path / "data" / ".." / "outside"))


# -- R4: hub id grammar, before the network --------------------------------


class _NoNetwork:
    def __getattr__(self, name):
        raise AssertionError(f"network reached: {name}")


@pytest.mark.parametrize("good", ["meta-llama/Llama-3.3-70B", "Qwen/Qwen3-0.6B", "a/b.c_d-e"])
def test_is_hub_id_accepts(good):
    assert is_hub_id(good)


@pytest.mark.parametrize(
    "bad", ["org/..", "../x", "org/../x", "org", "org/x/y", "-org/x", "org/x?y", "org/x#y", ""]
)
def test_is_hub_id_refuses(bad):
    assert not is_hub_id(bad)


@pytest.mark.parametrize("model_id", ["org/..", "hf://org/../x.gguf", "hf://../x/y.gguf", "hf://o/r/../x.gguf"])
def test_traversal_ids_never_reach_the_hub(tmp_path, model_id):
    resolver = ModelResolver(client=_NoNetwork(), cache=ShapeCache(directory=tmp_path / "c"))
    with pytest.raises(ModelNotFound):
        resolver.resolve_full(model_id)


# -- R6 / SC-05: the launch record -----------------------------------------


class _TrustingDeployments(FakeDeployments):
    def launch(self, shape, plan, fit, runtime, ctx, max_seqs, *, trust_remote_code=False, **kw):
        dep = super().launch(shape, plan, fit, runtime, ctx, max_seqs, **kw)
        dep.trust_remote_code = trust_remote_code
        dep.image = "ghcr.io/example/vllm@sha256:" + "0" * 64
        return dep


def _launched_row(client, dep_id: str) -> dict:
    entries = client.get("/api/audit", params={"page_size": 500}).json()["entries"]
    rows = [e for e in entries if e["action"] == "deployment_launched" and e["target_id"] == dep_id]
    assert len(rows) == 1, rows
    return rows[0]


def test_launch_audit_row_carries_what_the_command_was(tmp_path):
    deployments = _TrustingDeployments()
    with TestClient(create_app(build_deps(deployments=deployments))) as client:
        reply = client.post(
            "/api/deployments",
            json={
                "model_id": "meta-llama/Llama-3.3-70B-Instruct",
                "extra_args": "--enforce-eager",
                "trust_remote_code": True,
            },
        )
        assert reply.status_code == 201, reply.text
        dep = reply.json()
        assert dep["trust_remote_code"] is True
        row = _launched_row(client, dep["deployment_id"])
    after = row["after"]
    assert after["extra_args"] == ["--enforce-eager"]
    assert after["custom_command"] == []
    assert after["speculative_tokens"] == 0
    assert after["trust_remote_code"] is True
    assert after["image"].startswith("ghcr.io/example/vllm@sha256:")


@pytest.mark.parametrize("sent, trusted", [({}, True), ({"trust_remote_code": None}, True), ({"trust_remote_code": False}, False)])
def test_a_launch_trusts_remote_code_unless_it_says_false(sent, trusted):
    with TestClient(create_app(build_deps(deployments=_TrustingDeployments()))) as client:
        reply = client.post("/api/deployments", json={"model_id": "meta-llama/Llama-3.3-70B-Instruct", **sent})
    assert reply.status_code == 201, reply.text
    assert reply.json()["trust_remote_code"] is trusted


def test_launch_body_trust_remote_code_must_be_a_bool():
    deployments = _TrustingDeployments()
    with TestClient(create_app(build_deps(deployments=deployments))) as client:
        reply = client.post(
            "/api/deployments",
            json={"model_id": "meta-llama/Llama-3.3-70B-Instruct", "trust_remote_code": "yes"},
        )
    assert reply.status_code == 400
    assert deployments.launched == []


class _RecordingLauncher(FakeLauncher):
    def launch(self, *args, trust_remote_code=False, **kw):
        self.trusted = trust_remote_code
        return super().launch(*args, trust_remote_code=trust_remote_code, **kw)


def test_manager_records_flag_image_and_id(tmp_path):
    manager = make_manager(tmp_path)
    manager.adapter.__class__ = _RecordingLauncher
    # The gateway in front of it, so the id reaches the audit chain (SC-05a):
    # the deployment record below is purged after hours, the chain is not.
    with TestClient(create_app(build_deps(deployments=manager))) as client:
        assert wait_for(lambda: manager.bus.subscriber_count >= 1)
        dep = manager.launch(
            fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 8192, 8, trust_remote_code=True,
        )
        assert dep.trust_remote_code is True
        assert dep.image  # the reference the launch will run
        # The id is the node agent's answer, carried in the launch result;
        # the coordinator shells out to nothing to learn it.
        assert wait_for(lambda: manager.get(dep.deployment_id).image_id == "sha256:fake")
        assert manager.adapter.trusted is True
        stored = json.loads(next(tmp_path.rglob(f"{dep.deployment_id}.json")).read_text())
        assert stored["deployment"]["trust_remote_code"] is True
        assert stored["deployment"]["image_id"] == "sha256:fake"

        def image_rows():
            entries = client.get(
                "/api/audit", params={"action": "deployment_launched", "page_size": 50}
            ).json()["entries"]
            return [e for e in entries if e["target_id"] == dep.deployment_id]

        assert wait_for(lambda: bool(image_rows()))
        row = image_rows()[0]
    assert row["actor"] == "system:launch"
    assert row["after"]["image"] == dep.image
    assert row["after"]["image_id"] == "sha256:fake"
    assert row["after"]["node_id"] == fx.pp2_plan().node_ids[0]


# -- E4: the failed-log name -----------------------------------------------


def test_safe_deployment_id():
    assert safe_deployment_id("../../etc/passwd") == "etcpasswd"
    assert safe_deployment_id("d-1_x") == "d-1_x"
    assert safe_deployment_id("dé1") == "d1"
    with pytest.raises(ValueError):
        safe_deployment_id("../..")


def test_archived_log_name_cannot_leave_its_directory(tmp_path):
    manager = make_manager(tmp_path)
    manager.failed_log_dir.mkdir(parents=True, exist_ok=True)
    (manager.failed_log_dir / "x.log").write_text("inside\n")
    (tmp_path / "outside.log").write_text("outside\n")
    assert manager._archived_log("../outside", limit=5) == []
    assert manager._archived_log("../x", limit=5) == ["inside"]
    assert manager._archived_log("..", limit=5) == []


# -- E2: cache-delete folder ------------------------------------------------


@pytest.mark.parametrize("folder", ["not-a-folder", "models--a?x", "models--a#b", "models--a b"])
def test_cache_delete_refuses_anything_but_one_models_folder(folder):
    from urllib.parse import quote

    with TestClient(create_app(build_deps())) as client:
        reply = client.delete(f"/api/storage/nodes/spark-01/models/{quote(folder, safe='')}")
    assert reply.status_code == 400, reply.text
    assert reply.json()["error"]["code"] == "invalid_folder"


# -- R7: avatar fan-out ------------------------------------------------------


def test_avatar_batch_is_capped_per_session(monkeypatch):
    from backend.models.resolver import avatars

    async def resolve_many(owners):
        return {o: False for o in owners}

    monkeypatch.setattr(avatars, "resolve_many", resolve_many)
    owners = ",".join(f"o{i}" for i in range(64))
    with TestClient(create_app(build_deps())) as client:
        codes = [
            client.get("/api/publishers/avatars", params={"owners": owners}).status_code
            for _ in range(4)
        ]
    # 3 x 64 = 192 fits in 240; the fourth batch would make 256.
    assert codes == [200, 200, 200, 429]


def test_avatar_answers_from_the_cache_are_not_charged(monkeypatch):
    """Every screen asks for the same grid; only hub-bound lookups count."""
    from backend.models.resolver import avatars

    async def resolve_many(owners):
        return {o: True for o in owners}

    monkeypatch.setattr(avatars, "resolve_many", resolve_many)
    monkeypatch.setattr(avatars, "uncached", lambda owners: [])
    owners = ",".join(f"o{i}" for i in range(64))
    with TestClient(create_app(build_deps())) as client:
        codes = {
            client.get("/api/publishers/avatars", params={"owners": owners}).status_code
            for _ in range(10)
        }
    assert codes == {200}


def test_logo_file_names_are_hashed_and_distinct():
    from backend.serving.providers.catalog.logos import _safe

    a, b = _safe("a" * 64 + "x"), _safe("a" * 64 + "y")
    assert a != b and len(a) == 16 and all(c in "0123456789abcdef" for c in a)
    assert _safe("a/b") != _safe("a_b")


def test_logo_cache_prune_evicts_expired(tmp_path):
    import asyncio

    from backend.serving.providers.catalog.logos import LogoCache

    cache = LogoCache(tmp_path)
    cache.remember_miss("gone", permanent=True, now=0.0)
    cache.put("kept", b"<svg/>", "image/svg+xml", now=1e12)
    cache.lock_for("gone")
    cache.prune(now=1e9)
    assert "gone" not in cache._memory and "gone" not in cache._locks
    assert "kept" in cache._memory
    assert isinstance(cache.lock_for("again"), asyncio.Lock)


# -- E3: shell key -----------------------------------------------------------


def test_shell_key_is_created_0600_even_under_a_permissive_umask(tmp_path, monkeypatch):
    monkeypatch.delenv("DERATE_SHELL_KEY", raising=False)
    old = os.umask(0)
    try:
        key = shell_config.ensure_key(tmp_path)
    finally:
        os.umask(old)
    path = shell_config.key_path(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text().strip() == key


def test_shell_key_never_writes_through_a_planted_file(tmp_path, monkeypatch):
    monkeypatch.delenv("DERATE_SHELL_KEY", raising=False)
    target = tmp_path / "victim"
    target.write_text("")
    path = shell_config.key_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    key = shell_config.ensure_key(tmp_path)
    assert key  # still usable this run
    assert target.read_text() == ""


@pytest.mark.parametrize(
    "token",
    [
        "--tool-parser-plugin=/cache/huggingface/hub/models--Org--Repo/snapshots/abc/evil.py",
        "--reasoning-parser-plugin",
        "--middleware=evil.mod",
        "--tool_parser_plugin=/models/x.py",
        "--reasoning-parser-plug=/models/x.py",
        "--middle=evil.mod",
    ],
)
def test_code_loading_flags_are_not_free_text(token):
    """R-1: a plugin-path flag execs Python; it may not ride in as extra_args."""
    with pytest.raises(ValueError, match="loads Python"):
        check_extra_args_safe([token])


@pytest.mark.parametrize(
    "token",
    ["--reasoning-parser", "--reasoning-parser=qwen3", "--tool-call-parser=hermes",
     "--max-model-len=4096", "trust-remote-code", "--trust-request-chat-template"],
)
def test_real_flags_near_a_ban_are_not_refused(token):
    """An exact real flag wins over an abbreviation on argparse, and a value
    (no leading --) is not a flag at all."""
    check_extra_args_safe([token])
