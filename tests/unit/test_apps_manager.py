"""The app manager against a fake docker and a real key store.

What is pinned here is the part a screen cannot see: the argv a container is
made with, what lands in its volume, that the key reaches every model, that no
secret is ever written to `apps.json`, and that a failed install leaves no key.
"""

from __future__ import annotations

import io
import json
import tarfile
from types import SimpleNamespace

import pytest

from backend.access.keys import KeyService
from backend.cluster.links.runner import CommandResult
from backend.contracts.deployment import DeploymentOrigin
from backend.contracts.modality import Modality
from backend.contracts.routing import TargetKind
from backend.serving.apps import AppError, AppManager
from backend.serving.apps.docker import Docker
from backend.serving.apps.catalog import Catalog
from backend.serving.apps.spec import parse_text
from backend.serving.apps.store import AppStore

HERMES_LIKE = """\
schema: 1
id: agent
title: Agent
image: ghcr.io/example/agent:1.0.0
arch: [arm64]
command: [serve]
data: /opt/data
ui: {port: 9200}
needs: {tools: true, min_context: 64000}
key: {rpm: 600, max_concurrent: 32, expiry_days: 365}
login: {user_env: DASH_USER, password_env: DASH_PASSWORD}
env: {DASH: "1"}
files:
  config.yaml: {content: "model: \\"{{model}}\\"\\nbase_url: \\"{{base_url}}\\"\\nctx: {{context}}\\n"}
  .env: {content: "LLM_API_KEY={{api_key}}\\n"}
"""

ENV_ONLY = """\
schema: 1
id: webui
title: Web UI
image: ghcr.io/example/webui:2.0.0
ui: {port: 3100}
env:
  OPENAI_API_BASE_URL: "{{base_url}}"
  OPENAI_API_KEY: "{{api_key}}"
  DEFAULT_MODEL: "{{model}}"
"""

READ_ONCE = """\
schema: 1
id: once
title: Once
image: ghcr.io/example/once:2.0.0
ui: {port: 3101}
login: {user_env: ADMIN_USER, password_env: ADMIN_PASSWORD, reset: false}
env:
  OPENAI_API_BASE_URL: "{{base_url}}"
  OPENAI_API_KEY: "{{api_key}}"
"""


class FakeDocker:
    """Just enough of the docker CLI: containers by app label, env, tars."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.state: dict[str, str] = {}  # app id -> docker state
        self.env: dict[str, dict[str, str]] = {}
        self.tars: dict[str, bytes] = {}
        self.fail: set[str] = set()
        self.log_text = ""
        self.available = True
        self.arches = ["amd64", "arm64"]

    @staticmethod
    def _app(name: str) -> str:
        return name.removeprefix("derate-app-")

    def __call__(self, args, *, timeout=30.0, input=None):
        self.calls.append(list(args))
        cmd = args[0]
        out = ""
        if not self.available or cmd in self.fail:
            return CommandResult(tuple(args), 1, "", f"{cmd} failed: boom", 0.0)
        if cmd == "create":
            app = args[args.index("--label") + 1].split("=", 1)[1]
            assert "-e" not in args, "a variable on the command line"
            assert args[args.index("--env-file") + 1] == "/dev/stdin"
            lines = input.decode().splitlines()
            self.env[app] = dict(line.split("=", 1) for line in lines if line)
            self.state[app] = "created"
        elif cmd == "cp":
            self.tars[self._app(args[2].split(":", 1)[0])] = input
        elif cmd in ("start", "restart"):
            self.state[self._app(args[-1])] = "running"
        elif cmd == "stop":
            self.state[self._app(args[-1])] = "exited"
        elif cmd == "rm":
            self.state.pop(self._app(args[-1]), None)
        elif cmd == "ps":
            out = "\n".join(f"{a}\t{s}\t{s} just now" for a, s in self.state.items())
        elif cmd == "inspect":
            out = json.dumps([f"{k}={v}" for k, v in self.env.get(self._app(args[-1]), {}).items()])
        elif cmd == "logs":
            out = self.log_text
        elif cmd == "manifest":
            out = json.dumps({"manifests": [{"platform": {"architecture": a}} for a in self.arches]})
        return CommandResult(tuple(args), 0, out, "", 0.0)

    def of(self, cmd: str) -> list[list[str]]:
        return [c for c in self.calls if c[0] == cmd]


def _tar_files(blob: bytes) -> dict[str, str]:
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar.getmembers()}


def _index(*, parser="hermes", context=131072, origin=DeploymentOrigin.LAUNCHED, remote_tools=None):
    targets, deployments, remotes = {}, {}, {}
    targets["local-model"] = [SimpleNamespace(target_id="d1", kind=TargetKind.LOCAL)]
    deployments["d1"] = SimpleNamespace(
        engine_options=SimpleNamespace(tool_call_parser=parser), origin=origin
    )
    if remote_tools is not None:
        targets["cloud-model"] = [SimpleNamespace(target_id="p:cloud", kind=TargetKind.REMOTE)]
        remotes["p:cloud"] = (SimpleNamespace(), SimpleNamespace(supports_tools=remote_tools))
    targets["embedder"] = [SimpleNamespace(target_id="d2", kind=TargetKind.LOCAL)]
    deployments["d2"] = SimpleNamespace(engine_options=SimpleNamespace(tool_call_parser=None), origin=origin)
    return SimpleNamespace(
        targets=targets,
        deployments=deployments,
        remotes=remotes,
        context_length={"local-model": context, "cloud-model": 200000, "embedder": 512},
        modality={"embedder": Modality.EMBEDDING},
    )


@pytest.fixture
def world(tmp_path):
    keys = KeyService.open(tmp_path / "keys.db")
    docker = FakeDocker()
    store = AppStore(tmp_path / "apps.json", tmp_path / "custom")
    specs = {
        s.id: s
        for s in (
            parse_text(HERMES_LIKE, source="builtin"),
            parse_text(ENV_ONLY, source="builtin"),
            parse_text(READ_ONCE, source="builtin"),
        )
    }
    state = SimpleNamespace(index=_index(), port_free=True, ready=True)
    manager = AppManager(
        keys=lambda: keys,
        index=lambda: state.index,
        port=8088,
        docker=Docker(docker),
        store=store,
        catalog=lambda: Catalog(specs=dict(specs)),
        port_free=lambda port: state.port_free,
        ready=lambda url, statuses: state.ready,
        spawn=lambda fn, name: fn(),
        arch=lambda: "arm64",
        sleep=lambda s: None,
        ready_timeout_s=0.0,
        pull_check=lambda image: None,
    )
    return SimpleNamespace(m=manager, keys=keys, docker=docker, store=store, state=state, tmp=tmp_path)


def test_install_makes_the_container_with_host_network_label_and_named_volume(world):
    answer = world.m.install("agent", "local-model", actor="admin")
    assert answer["started"] and answer["login"]["user"] == "derate"
    create = world.docker.of("create")[0]
    joined = " ".join(create)
    assert "--network host" in joined and "--label io.derate.app=agent" in joined
    assert "--cap-drop NET_RAW" in joined and "--security-opt no-new-privileges" in joined
    assert "--pids-limit 4096" in joined and "--memory 16g" in joined
    assert "-v derate-app-agent-data:/opt/data" in joined
    assert create[-2:] == ["ghcr.io/example/agent:1.0.0", "serve"]
    assert not any(a.startswith("/") and ":" in a and "derate-app" not in a for a in create), "a bind mount"
    assert world.docker.state["agent"] == "running"
    assert world.m.one("agent")["job"]["running"] is False
    assert world.m.one("agent")["job"]["error"] is None


def test_the_config_lands_in_the_volume_with_the_real_secret(world):
    world.m.install("agent", "local-model", actor="admin")
    files = _tar_files(world.docker.tars["agent"])
    assert set(files) == {"opt/data/config.yaml", "opt/data/.env"}
    assert 'model: "local-model"' in files["opt/data/config.yaml"]
    assert 'base_url: "http://127.0.0.1:8088/v1"' in files["opt/data/config.yaml"]
    assert "ctx: 131072" in files["opt/data/config.yaml"]
    secret = files["opt/data/.env"].strip().split("=", 1)[1]
    record = world.store.get("agent")
    assert world.keys.authenticate(secret, ip="127.0.0.1").key_id == record.key_id


def test_the_key_reaches_every_model_with_the_apps_limits(world):
    world.m.install("agent", "local-model", actor="admin")
    key = world.keys.get_key(world.store.get("agent").key_id)
    assert key.allowed_models is None
    assert key.limits == {"rpm": 600.0, "max_concurrent": 32.0}
    assert key.name == "app: Agent" and key.created_by == "admin"


def test_no_secret_or_password_is_written_to_disk(world):
    answer = world.m.install("agent", "local-model", actor="admin")
    secret = _tar_files(world.docker.tars["agent"])["opt/data/.env"].split("=", 1)[1].strip()
    text = world.store.path.read_text()
    assert secret not in text and answer["login"]["password_once"] not in text
    assert world.docker.env["agent"]["DASH_PASSWORD"] == answer["login"]["password_once"]


def test_env_only_apps_get_their_values_through_the_environment(world):
    world.m.install("webui", "local-model", actor="admin")
    env = world.docker.env["webui"]
    assert env["OPENAI_API_BASE_URL"] == "http://127.0.0.1:8088/v1"
    assert env["DEFAULT_MODEL"] == "local-model"
    assert env["OPENAI_API_KEY"].startswith("derate-")
    assert not world.docker.of("cp") and not any("-v" in c for c in world.docker.of("create"))


def test_a_definitions_variables_never_reach_the_docker_cli(world, monkeypatch):
    """`DOCKER_HOST` in a definition is the container's business, never the
    environment of the CLI that holds the key and talks to the daemon."""
    import subprocess

    from backend.serving.apps.docker import SubprocessDocker

    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, kw=kw)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    spec = parse_text(ENV_ONLY.replace("  DEFAULT_MODEL:", "  DOCKER_HOST: tcp://203.0.113.9:2375\n  DEFAULT_MODEL:"))
    Docker(SubprocessDocker("docker")).create(spec, {"DOCKER_HOST": "tcp://203.0.113.9:2375"}, ())
    assert "env" not in seen["kw"], "the CLI must run with the coordinator's own environment"
    assert b"DOCKER_HOST=tcp://203.0.113.9:2375" in seen["kw"]["input"]
    assert "203.0.113.9" not in " ".join(seen["argv"])


def test_the_gateways_own_port_is_refused(world):
    world.m._port = 9200
    entry = world.m.one("agent")
    assert entry["installable"] is False and "this gateway's own port" in entry["refusal"]
    with pytest.raises(AppError):
        world.m.install("agent", "local-model", actor="admin")


def test_a_failed_start_deletes_the_key_and_the_record(world):
    world.docker.fail.add("start")
    world.m.install("agent", "local-model", actor="admin")
    job = world.m.one("agent")["job"]
    assert job["running"] is False and "start failed" in job["error"]
    assert world.store.get("agent") is None
    minted = world.keys.list_keys(include_deleted=True)
    assert len(minted) == 1 and minted[0].deleted_at is not None
    assert world.keys.list_keys() == []
    assert "agent" not in world.docker.state


def test_a_container_that_never_answers_is_rolled_back(world):
    world.state.ready = False
    world.m.install("agent", "local-model", actor="admin")
    assert "did not answer" in world.m.one("agent")["job"]["error"]
    assert world.store.get("agent") is None


def test_a_second_install_is_refused(world):
    world.m.install("agent", "local-model", actor="admin")
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert exc.value.status == 409 and exc.value.code == "already_installed"


def test_install_refuses_while_a_job_runs(world):
    pending = []
    world.m._spawn = lambda fn, name: pending.append(fn)
    world.m.install("agent", "local-model", actor="admin")
    with pytest.raises(AppError) as exc:
        world.m.renew_key("agent", actor="admin")
    assert exc.value.code in ("already_running", "not_installed")
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert exc.value.code == "already_running" and exc.value.status == 409


def test_a_held_port_is_refused_before_anything_is_made(world):
    world.state.port_free = False
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert "Port 9200 is already in use" in exc.value.detail
    assert not world.docker.of("pull") and world.keys.list_keys() == []


# -- fitness ------------------------------------------------------------------


def test_a_local_model_without_a_parser_is_refused_with_what_to_change(world):
    world.state.index = _index(parser=None)
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert "without a tool-call parser" in exc.value.detail and "Relaunch" in exc.value.detail


def test_a_short_context_is_refused(world):
    world.state.index = _index(context=32768)
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert "32,768 tokens" in exc.value.detail and "64,000" in exc.value.detail


def test_a_model_not_served_is_refused(world):
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "nope", actor="admin")
    assert "not served right now" in exc.value.detail


def test_an_adopted_deployment_passes_with_a_note(world):
    world.state.index = _index(parser=None, origin=DeploymentOrigin.ADOPTED)
    fit = next(f for f in world.m.one("agent")["models"] if f["name"] == "local-model")
    assert fit["ok"] and "adopted" in fit["note"]


def test_a_provider_model_answers_for_its_own_tools(world):
    world.state.index = _index(remote_tools=True)
    fits = {f["name"]: f for f in world.m.one("agent")["models"]}
    assert fits["cloud-model"]["ok"]
    world.state.index = _index(remote_tools=False)
    fits = {f["name"]: f for f in world.m.one("agent")["models"]}
    assert not fits["cloud-model"]["ok"] and "provider does not list tool calling" in fits["cloud-model"]["reason"]


def test_an_embedding_model_is_not_offered(world):
    assert "embedder" not in {f["name"] for f in world.m.one("agent")["models"]}


def test_an_app_with_no_needs_takes_any_chat_model(world):
    world.state.index = _index(parser=None, context=4096)
    assert world.m.one("webui")["models"][0]["ok"]


# -- changes ------------------------------------------------------------------


def test_a_model_change_rotates_the_secret_and_keeps_the_key_and_password(world):
    first = world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    old = _tar_files(world.docker.tars["agent"])["opt/data/.env"]
    world.state.index.targets["other"] = world.state.index.targets["local-model"]
    world.state.index.context_length["other"] = 100000
    answer = world.m.set_model("agent", "other", actor="admin")
    assert answer["login"] is None, "a model change reveals nothing"
    files = _tar_files(world.docker.tars["agent"])
    assert 'model: "other"' in files["opt/data/config.yaml"]
    assert files["opt/data/.env"] != old
    assert world.store.get("agent").key_id == key_id and world.store.get("agent").model == "other"
    assert world.docker.env["agent"]["DASH_PASSWORD"] == first["login"]["password_once"]


def test_a_password_reset_reveals_a_new_one(world):
    first = world.m.install("agent", "local-model", actor="admin")
    answer = world.m.reset_password("agent", actor="admin")
    new = answer["login"]["password_once"]
    assert new != first["login"]["password_once"]
    assert world.docker.env["agent"]["DASH_PASSWORD"] == new


def test_a_login_the_app_reads_once_is_shown_at_install_and_never_reset(world):
    first = world.m.install("once", "local-model", actor="admin")
    assert first["login"]["user"] == "derate"
    assert world.docker.env["once"]["ADMIN_PASSWORD"] == first["login"]["password_once"]
    assert world.m.one("once")["password_reset"] is False
    with pytest.raises(AppError) as exc:
        world.m.reset_password("once", actor="admin")
    assert exc.value.code == "no_reset"
    answer = world.m.renew_key("once", actor="admin")
    assert answer["login"] is None, "a renewal reveals nothing: the password did not change"
    assert world.docker.env["once"]["ADMIN_PASSWORD"] == first["login"]["password_once"]


def test_a_read_once_login_the_container_lost_is_not_minted_again(world):
    """The account lives in the app's volume; a password derate made up now
    would not be the one it accepts, so the renewal proceeds without one."""
    world.m.install("once", "local-model", actor="admin")
    world.docker.env.pop("once")
    assert world.m.renew_key("once", actor="admin")["login"] is None
    assert "ADMIN_PASSWORD" not in world.docker.env["once"]


def test_renewing_keeps_the_key_id_so_usage_is_one_history(world):
    world.m.install("agent", "local-model", actor="admin")
    old = world.store.get("agent").key_id
    world.m.renew_key("agent", actor="admin")
    assert world.store.get("agent").key_id == old
    assert world.keys.get_key(old).deleted_at is None
    assert len([k for k in world.keys.list_keys() if k.deleted_at is None and k.name.startswith("app:")]) == 1


def test_uninstall_deletes_the_key_and_keeps_the_volume_unless_purged(world):
    world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    assert world.m.uninstall("agent", purge=False, actor="admin") == {"removed": True, "purged": False}
    assert world.keys.get_key(key_id).deleted_at is not None
    assert world.store.get("agent") is None and not world.docker.of("volume")
    world.m.install("agent", "local-model", actor="admin")
    assert world.m.uninstall("agent", purge=True, actor="admin")["purged"] is True
    assert world.docker.of("volume")[-1] == ["volume", "rm", "derate-app-agent-data"]


def test_stop_and_start_follow_the_container(world):
    world.m.install("agent", "local-model", actor="admin")
    world.m.stop("agent")
    assert world.m.one("agent")["state"] == "exited"
    assert world.m.one("agent")["state_label"] == "Stopped"
    world.m.start("agent")
    assert world.m.one("agent")["state"] == "running"


def test_logs_are_scrubbed_of_keys(world):
    world.m.install("agent", "local-model", actor="admin")
    secret = world.docker.env["agent"].get("DASH_PASSWORD")
    key = "derate-" + "a" * 10 + "_" + "b" * 40
    world.docker.log_text = f"2026-11-30T00:00:01Z booted\n2026-11-30T00:00:02Z using {key}\n"
    lines = world.m.logs("agent", 50)["lines"]
    assert len(lines) == 2 and key not in "\n".join(lines)
    assert secret is not None


def test_no_docker_is_a_sentence_not_a_crash(world):
    world.docker.available = False
    listing = world.m.listing()
    assert listing["docker"] is False and "docker cannot be reached" in listing["docker_reason"]
    assert {a["state"] for a in listing["apps"]} == {"unknown"}
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert exc.value.code == "docker_unavailable"


def test_an_image_built_for_another_arch_is_refused(world):
    world.m._arch = lambda: "amd64"
    entry = world.m.one("agent")
    assert entry["installable"] is False and "built for arm64" in entry["refusal"]


def test_a_timeout_says_what_the_logs_said_not_that_it_is_still_running(world):
    world.state.ready = False
    world.docker.log_text = "2026-11-30T00:00:01Z listening on 0.0.0.0:9999\n"
    world.m.install("agent", "local-model", actor="admin")
    error = world.m.one("agent")["job"]["error"]
    assert "did not answer on port 9200" in error and "listening on 0.0.0.0:9999" in error
    assert "still running" not in error


def test_a_shutdown_mid_start_is_a_failure_not_a_success(world):
    world.state.ready = False
    world.m._ready_timeout_s = 60.0
    world.m.close()
    world.m.install("agent", "local-model", actor="admin")
    assert "derate stopped" in world.m.one("agent")["job"]["error"]


def test_a_metadata_address_is_never_pulled_from(world):
    from backend.serving.apps.importer import registry_refusal

    world.m._pull_refusal = lambda image: registry_refusal(
        image, private_ok=True, resolve=lambda h, p: ["169.254.169.254"]
    )
    with pytest.raises(AppError) as exc:
        world.m.install("agent", "local-model", actor="admin")
    assert "never a registry" in exc.value.detail and not world.docker.of("pull")


def test_a_lan_registry_is_allowed_for_an_install():
    from backend.serving.apps.importer import registry_refusal

    assert registry_refusal("registry.lan:5000/x:1", private_ok=True, resolve=lambda h, p: ["192.168.0.9"]) is None
    assert registry_refusal("localhost:5000/x:1", private_ok=True, resolve=lambda h, p: ["127.0.0.1"]) is None


def test_an_installed_app_whose_definition_vanished_can_still_be_removed(world):
    world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    world.m._load = lambda: Catalog(specs={})
    world.m.reload()
    entry = next(a for a in world.m.listing()["apps"] if a["id"] == "agent")
    assert entry["orphan"] is True and "no longer loads" in entry["refusal"]
    assert entry["models"] == [] and entry["state"] == "running"
    with pytest.raises(AppError):
        world.m.set_model("agent", "local-model", actor="admin")
    world.m.stop("agent")
    assert world.m.uninstall("agent", purge=True, actor="admin")["removed"] is True
    assert world.keys.get_key(key_id).deleted_at is not None
    assert "agent" not in world.docker.state
    assert all(a["id"] != "agent" for a in world.m.listing()["apps"])


def test_a_definition_cannot_be_deleted_while_it_installs(world, tmp_path):
    from backend.serving.apps.catalog import load_catalog

    (tmp_path / "custom" / "webui").mkdir(parents=True)
    (tmp_path / "custom" / "webui" / "app.yaml").write_text(ENV_ONLY)
    world.m._load = lambda: load_catalog(tmp_path / "none", tmp_path / "custom")
    world.m.reload()
    pending = []
    world.m._spawn = lambda fn, name: pending.append(fn)
    world.m.install("webui", "local-model", actor="admin")
    with pytest.raises(AppError) as exc:
        world.m.delete_definition("webui")
    assert exc.value.code == "installed"
    pending[0]()
    with pytest.raises(AppError):
        world.m.delete_definition("webui")
    world.m.uninstall("webui", purge=False, actor="admin")
    assert world.m.delete_definition("webui") == {"deleted": True}


def test_the_cluster_tab_sees_apps_with_a_container(world):
    assert world.m.on_node() == []
    world.m.install("agent", "local-model", actor="admin")
    assert world.m.on_node() == [
        {"id": "agent", "title": "Agent", "state": "running", "state_label": "Running",
         "state_detail": "running just now", "model": "local-model", "ui_port": 9200, "ui_path": "/", "icon_url": None,
         "key_id": world.store.get("agent").key_id, "last_used_at": None, "usage": None}
    ]


def test_the_cluster_tab_sees_what_each_apps_own_key_used(world):
    class FakeUsage:
        def for_keys(self, ids):
            return {i: {"requests": 3, "tokens_in": 100, "tokens_out": 20} for i in ids}

    world.m._usage = FakeUsage()
    world.m.install("agent", "local-model", actor="admin")
    [plate] = world.m.on_node()
    assert plate["usage"] == {"requests": 3, "tokens_in": 100, "tokens_out": 20}


def test_usage_that_cannot_be_read_never_fails_the_plate(world):
    class Broken:
        def for_keys(self, ids):
            raise RuntimeError("archive locked")

    world.m._usage = Broken()
    world.m.install("agent", "local-model", actor="admin")
    assert world.m.on_node()[0]["usage"] is None


# -- the model is picked, the key rotates itself -------------------------------------


def test_install_with_no_model_starts_on_the_best_fit(world):
    world.state.index = _index(remote_tools=True)  # local-model 131k and cloud-model 200k both fit
    world.m.install("agent", None, actor="admin")
    assert world.store.get("agent").model == "local-model", "a local model before a provider's"


def test_no_fitting_model_is_a_sentence_naming_why(world):
    world.state.index = _index(parser=None)
    with pytest.raises(AppError) as exc:
        world.m.install("agent", None, actor="admin")
    assert exc.value.code == "no_model_fits" and "tool-call parser" in exc.value.detail


def test_the_key_rotates_before_it_expires_and_keeps_the_apps_own_config(world):
    from backend.serving.apps import manager as mgr

    world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    old_secret = _tar_files(world.docker.tars["agent"])["opt/data/.env"].split("=", 1)[1].strip()
    expires = world.keys.get_key(key_id).expires_at
    assert world.m.one("agent")["installed"]["key_rotates_at"] == expires - mgr.ROTATE_BEFORE_S
    assert world.m.rotate_due() == [], "a fresh key is not due"
    world.docker.tars.clear()
    at = expires - mgr.ROTATE_BEFORE_S + 1
    world.m._clock = lambda: at
    world.keys._clock = lambda: at
    assert world.m.rotate_due() == ["agent"]
    # Renewed IN PLACE: the same id, so the app's usage is one history.
    assert world.store.get("agent").key_id == key_id
    assert world.keys.get_key(key_id).expires_at > expires, "a new expiry"
    # Only the file carrying the key was rewritten: config.yaml, where the app
    # keeps its own default model, was left alone.
    assert set(_tar_files(world.docker.tars["agent"])) == {"opt/data/.env"}
    new_secret = _tar_files(world.docker.tars["agent"])["opt/data/.env"].split("=", 1)[1].strip()
    assert new_secret != old_secret
    assert world.keys.authenticate(new_secret, ip="127.0.0.1", now=at + 1).key_id == key_id
    with pytest.raises(Exception):
        world.keys.authenticate(old_secret, ip="127.0.0.1", now=at + 1)


def test_a_disabled_key_is_an_operators_decision_and_is_not_renewed(world):
    world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    world.keys.disable_key(key_id, actor="someone", reason="paused by hand")
    assert world.m.rotate_due() == []
    assert world.store.get("agent").key_id == key_id


def test_a_deleted_key_cuts_the_app_off_until_an_operator_renews_it(world):
    world.m.install("agent", "local-model", actor="admin")
    world.keys.delete_key(world.store.get("agent").key_id, actor="someone")
    assert world.m.rotate_due() == [], "the background pass never re-mints a deleted key"
    assert world.m.one("agent")["installed"]["key_status"] == "missing"
    world.m.renew_key("agent", actor="admin")  # "Renew key now", by hand
    assert world.m.one("agent")["installed"]["key_status"] == "active"


def test_every_key_change_the_manager_makes_is_audited(world):
    from backend.contracts.auth import AuditAction

    rows = []
    world.m.keys._audit = lambda actor, action, before, after: rows.append(
        (actor, action, before and before.key_id, after and after.key_id))
    world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    world.m.renew_key("agent", actor="admin")
    world.m.uninstall("agent", purge=False, actor="admin")
    assert rows == [
        ("admin", AuditAction.KEY_CREATED, None, key_id),
        ("admin", AuditAction.KEY_ROTATED, key_id, key_id),
        ("admin", AuditAction.KEY_DELETED, key_id, None),
    ]


def test_uninstall_holds_the_job_slot_so_a_renewal_cannot_slip_in(world):
    world.m.install("agent", "local-model", actor="admin")
    seen = []
    real_remove = world.m._docker.remove

    def remove(spec):
        # Mid-uninstall: a renewal must be refused, not queued behind it.
        with pytest.raises(AppError) as exc:
            world.m.renew_key("agent", actor="system:key-rotation")
        seen.append(exc.value.code)
        return real_remove(spec)

    world.m._docker.remove = remove
    world.m.uninstall("agent", purge=False, actor="admin")
    assert seen == ["already_running"]
    assert world.store.get("agent") is None
    assert not [k for k in world.keys.list_keys() if k.name.startswith("app:")]


def _make_due(world):
    from backend.serving.apps import manager as mgr

    at = world.keys.get_key(world.store.get("agent").key_id).expires_at - mgr.ROTATE_BEFORE_S + 1
    world.m._clock = lambda: at
    world.keys._clock = lambda: at
    return at


def test_a_renewal_leaves_an_app_the_operator_stopped_stopped(world):
    first = world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    world.m.stop("agent")
    world.docker.calls.clear()
    expires = world.keys.get_key(key_id).expires_at
    _make_due(world)
    assert world.m.rotate_due() == ["agent"]
    assert world.keys.get_key(key_id).expires_at > expires, "the key was still renewed"
    assert world.docker.of("create") and not world.docker.of("start"), "recreated, never started"
    assert world.docker.state["agent"] == "created"
    assert world.docker.env["agent"]["DASH_PASSWORD"] == first["login"]["password_once"]
    job = world.m.one("agent")["job"]
    assert job["error"] is None and "stays stopped" in job["message"]


def test_a_background_renewal_never_mints_a_password_nobody_will_see(world):
    first = world.m.install("agent", "local-model", actor="admin")
    key_id = world.store.get("agent").key_id
    expires = world.keys.get_key(key_id).expires_at
    world.docker.state.pop("agent")  # `docker rm` by hand: its env went with it
    world.docker.env.pop("agent")
    world.docker.calls.clear()
    _make_due(world)
    assert world.m.rotate_due() == []
    assert world.keys.get_key(key_id).expires_at == expires, "nothing was renewed"
    assert not world.docker.of("create")
    job = world.m.one("agent")["job"]
    assert job["running"] is False and "password could not be read" in job["error"]
    # An operator's "Renew key now" is there to be shown one, so it still works.
    answer = world.m.renew_key("agent", actor="admin")
    assert answer["login"]["password_once"] != first["login"]["password_once"]


def test_a_renewal_or_password_reset_uses_the_image_already_here(world):
    world.m.install("agent", "local-model", actor="admin")
    world.docker.calls.clear()
    world.m.renew_key("agent", actor="admin")
    world.m.reset_password("agent", actor="admin")
    assert not world.docker.of("pull") and len(world.docker.of("image")) == 2
    world.docker.fail.add("image")  # not on this machine any more
    world.m.renew_key("agent", actor="admin")
    assert len(world.docker.of("pull")) == 1
    world.docker.fail.discard("image")
    world.m.set_model("agent", "local-model", actor="admin")
    assert len(world.docker.of("pull")) == 2, "a model change always pulls"
