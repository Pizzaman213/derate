"""`/api/apps*` over HTTP, custom definitions, and the guarded URL import."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.serving.apps as apps_pkg
from backend.access.keys import KeyService
from backend.serving.apps import AppManager
from backend.serving.apps.docker import Docker
from backend.serving.apps.importer import ImportRefused, fetch, normalise
from backend.serving.apps.catalog import load_catalog
from backend.serving.apps.store import AppStore
from backend.serving.gateway.app import create_app
from backend.serving.gateway.deps import GatewayDeps
from backend.serving.gateway.settings import GatewaySettings

from tests.unit.test_apps_manager import ENV_ONLY, FakeDocker, _index

CUSTOM = """\
schema: 1
id: notes
title: Notes
image: ghcr.io/example/notes:3.1.0
ui: {port: 3300}
env:
  API: "{{base_url}}"
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    builtin = tmp_path / "builtin"
    (builtin / "webui").mkdir(parents=True)
    (builtin / "webui" / "app.yaml").write_text(ENV_ONLY)
    docker = FakeDocker()
    store = AppStore(tmp_path / "apps.json", tmp_path / "custom")
    keys = KeyService.open(tmp_path / "keys.db")
    index = _index()
    fetched: dict[str, str] = {}

    def build(**kw):
        return AppManager(
            keys=lambda: keys,
            index=lambda: index,
            port=8088,
            docker=Docker(docker),
            store=store,
            catalog=lambda: load_catalog(builtin, store.custom_root),
            port_free=lambda p: True,
            ready=lambda url, st: True,
            spawn=lambda fn, name: fn(),
            arch=lambda: "arm64",
            sleep=lambda s: None,
            fetch_url=lambda url: (url, fetched["text"]),
            registry_check=lambda image: None,
            pull_check=lambda image: None,
        )

    monkeypatch.setattr(apps_pkg, "AppManager", lambda **kw: build(**kw))
    return type("Env", (), {"docker": docker, "store": store, "keys": keys, "fetched": fetched})


def _client():
    return TestClient(create_app())


def test_the_listing_answers_with_every_app(env):
    with _client() as c:
        body = c.get("/api/apps").json()
    assert body["docker"] is True and body["host_arch"] == "arm64"
    (entry,) = body["apps"]
    assert entry["id"] == "webui" and entry["state"] == "absent" and entry["installed"] is None
    assert [m["name"] for m in entry["models"]] == ["local-model"]


def test_install_answers_202_and_the_entry_reads_installed(env):
    with _client() as c:
        r = c.post("/api/apps/webui/install", json={"model": "local-model"})
        assert r.status_code == 202 and r.json() == {"started": True, "login": None}
        entry = c.get("/api/apps/webui").json()
        assert entry["state"] == "running"
        assert entry["installed"]["model"] == "local-model"
        assert entry["installed"]["key_status"] == "active"
        assert entry["installed"]["key_name"] == "app: Web UI"
        again = c.post("/api/apps/webui/install", json={"model": "local-model"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_installed"


def test_a_refusal_is_a_sentence(env):
    with _client() as c:
        r = c.post("/api/apps/webui/install", json={"model": "missing"})
    assert r.status_code == 400
    error = r.json()["error"]
    assert error["code"] == "model_refused" and "not served" in error["message"]


def test_an_unknown_app_is_404(env):
    with _client() as c:
        assert c.get("/api/apps/nope").status_code == 404


def test_logs_and_uninstall(env):
    env.docker.log_text = "2026-11-30T00:00:01Z hello\n"
    with _client() as c:
        c.post("/api/apps/webui/install", json={"model": "local-model"})
        assert c.get("/api/apps/webui/logs?tail=5").json()["lines"] == ["2026-11-30T00:00:01Z hello"]
        assert c.post("/api/apps/webui/stop").json() == {"ok": True}
        r = c.delete("/api/apps/webui?purge=true")
    assert r.json() == {"removed": True, "purged": False}
    assert env.store.get("webui") is None


# -- definitions --------------------------------------------------------------


def test_an_invalid_save_lists_every_problem(env):
    with _client() as c:
        r = c.put("/api/apps/notes/definition", json={"yaml": CUSTOM + "privileged: true\nvolumes: [/:/host]\n"})
    error = r.json()["error"]
    assert r.status_code == 400 and error["code"] == "invalid_definition"
    assert len(error["problems"]) == 2


def test_the_listing_carries_the_forms_defaults(env):
    with _client() as c:
        defaults = c.get("/api/apps").json()["defaults"]
    assert defaults["key"] == {"rpm": 600, "max_concurrent": 32, "expiry_days": 365}


def test_validate_reports_problems_and_returns_a_draft(env):
    with _client() as c:
        bad = c.post("/api/apps/validate", json={"yaml": CUSTOM + "privileged: true\n"}).json()
        good = c.post("/api/apps/validate", json={"yaml": CUSTOM}).json()
    assert bad["ok"] is False and any("privileged" in p for p in bad["problems"])
    assert good["ok"] is True
    assert good["draft"]["env"] == [{"name": "API", "kind": "base_url", "value": ""}]


def test_a_draft_round_trips_through_yaml(env):
    with _client() as c:
        draft = c.post("/api/apps/validate", json={"yaml": CUSTOM}).json()["draft"]
        again = c.post("/api/apps/validate", json={"draft": draft}).json()
    assert again["ok"] and again["draft"] == draft


def test_save_lists_it_as_custom_and_delete_removes_it(env, tmp_path):
    with _client() as c:
        r = c.put("/api/apps/notes/definition", json={"yaml": CUSTOM})
        assert r.status_code == 200 and r.json()["app"]["source"] == "custom"
        assert (tmp_path / "custom" / "notes" / "app.yaml").read_text() == CUSTOM
        assert {a["id"] for a in c.get("/api/apps").json()["apps"]} == {"webui", "notes"}
        got = c.get("/api/apps/notes/definition").json()
        assert got["editable"] and got["yaml"] == CUSTOM
        assert c.delete("/api/apps/notes/definition").json() == {"deleted": True}
        assert {a["id"] for a in c.get("/api/apps").json()["apps"]} == {"webui"}


def test_a_custom_definition_can_replace_a_builtin(env):
    text = ENV_ONLY.replace("title: Web UI", "title: My Web UI")
    with _client() as c:
        notes = c.post("/api/apps/validate", json={"yaml": text}).json()["notes"]
        assert any("replaces the built-in Web UI" in n for n in notes)
        c.put("/api/apps/webui/definition", json={"yaml": text})
        entry = c.get("/api/apps/webui").json()
    assert entry["title"] == "My Web UI" and entry["overrides"] is True


def test_builtins_and_installed_apps_cannot_be_deleted(env):
    with _client() as c:
        assert c.delete("/api/apps/webui/definition").status_code == 409
        c.put("/api/apps/notes/definition", json={"yaml": CUSTOM})
        c.post("/api/apps/notes/install", json={"model": "local-model"})
        r = c.delete("/api/apps/notes/definition")
    assert r.status_code == 409 and r.json()["error"]["code"] == "installed"


def test_save_refuses_an_id_that_is_not_the_path(env):
    with _client() as c:
        r = c.put("/api/apps/other/definition", json={"yaml": CUSTOM})
    assert r.status_code == 400 and r.json()["error"]["code"] == "id_mismatch"


def test_import_validates_what_it_fetched(env):
    env.fetched["text"] = CUSTOM
    with _client() as c:
        body = c.post("/api/apps/import", json={"url": "https://example.com/app.yaml"}).json()
    assert body["ok"] is True and body["draft"]["id"] == "notes"
    assert body["notes"] == ["ghcr.io/example/notes:3.1.0 exists and is built for amd64, arm64."]


def test_validate_refuses_an_image_not_built_for_this_machine(env):
    env.docker.arches = ["amd64"]
    with _client() as c:
        body = c.post("/api/apps/validate", json={"yaml": CUSTOM, "check_image": True}).json()
    assert body["ok"] is False and "not for this machine (arm64)" in body["problems"][0]


# -- the topology seam --------------------------------------------------------


def test_topology_carries_apps_on_the_coordinator_only(env):
    from backend.serving.gateway.stubs import StubRegistry

    registry = StubRegistry()
    nodes = registry.list_nodes()
    coordinator = nodes[0].profile.node_id
    app = create_app(
        GatewayDeps(registry=registry),
        settings=GatewaySettings(cluster_id="c-test", coordinator_node_id=coordinator),
    )
    with TestClient(app) as c:
        c.post("/api/apps/webui/install", json={"model": "local-model"})
        topo = c.get("/api/topology").json()
    by_id = {n["node_id"]: n for n in topo["nodes"]}
    (app_row,) = by_id[coordinator]["apps"]
    assert {k: app_row[k] for k in ("id", "state", "state_label", "model", "ui_port")} == {
        "id": "webui", "state": "running", "state_label": "Running", "model": "local-model", "ui_port": 3100,
    }
    assert all("apps" not in n for nid, n in by_id.items() if nid != coordinator)


# -- the import guard ---------------------------------------------------------


def _public(host, port):
    return ["93.184.216.34"]


def _ok_open(host, address, path):
    return 200, {}, b"schema: 1\n"


def test_a_github_blob_link_is_rewritten_to_raw():
    assert normalise("https://github.com/o/r/blob/main/apps/x/app.yaml") == (
        "https://raw.githubusercontent.com/o/r/main/apps/x/app.yaml"
    )


def test_a_public_https_file_is_fetched_from_the_checked_address():
    seen = {}

    def opener(host, address, path):
        seen.update(host=host, address=address, path=path)
        return 200, {}, b"hello"

    assert fetch("https://example.com/a.yaml?x=1", resolve=_public, open_=opener) == (
        "https://example.com/a.yaml?x=1",
        "hello",
    )
    assert seen == {"host": "example.com", "address": "93.184.216.34", "path": "/a.yaml?x=1"}


@pytest.mark.parametrize(
    "url, why",
    [
        ("http://example.com/a.yaml", "Only https"),
        ("https://user:pw@example.com/a.yaml", "username or password"),
        ("https://example.com:8443/a.yaml", "standard https port"),
        ("https://127.0.0.1/a.yaml", "host name, not an address"),
        ("ftp://example.com/a", "Only https"),
    ],
)
def test_the_url_itself_is_refused(url, why):
    with pytest.raises(ImportRefused, match=why):
        fetch(url, resolve=_public, open_=_ok_open)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.2", "169.254.169.254", "::1", "::ffff:10.0.0.1", "fd00::1"])
def test_a_host_resolving_inside_is_refused(address):
    with pytest.raises(ImportRefused, match="not a public address"):
        fetch("https://evil.example/a.yaml", resolve=lambda h, p: ["93.184.216.34", address], open_=_ok_open)


@pytest.mark.parametrize(
    "image, refused",
    [
        ("nousresearch/hermes-agent:v1", False),
        ("ghcr.io/x/y:1", False),
        ("10.0.0.5:5000/x:1", True),
        ("127.0.0.1:18081/x:1", True),
        ("localhost:5000/x:1", True),
        ("[::1]:5000/x:1", True),
    ],
)
def test_an_image_on_a_private_registry_is_never_asked_about(image, refused):
    from backend.serving.apps.importer import registry_refusal

    why = registry_refusal(image, resolve=lambda h, p: ["127.0.0.1"] if h == "localhost" else ["140.82.112.3"])
    assert bool(why) is refused, why


def test_an_imported_private_registry_is_noted_not_contacted(env, tmp_path):
    from backend.serving.apps.definitions import Definitions
    from backend.serving.apps.importer import registry_refusal

    env.fetched["text"] = CUSTOM.replace("ghcr.io/example/notes:3.1.0", "10.0.0.5:5000/notes:3.1.0")
    d = Definitions(
        catalog=lambda: load_catalog(tmp_path / "x", tmp_path / "y"), reload=lambda: None, store=env.store,
        docker=Docker(env.docker), arch=lambda: "arm64", port_refusal=lambda s: None,
        fetch=lambda url: (url, env.fetched["text"]), registry_check=registry_refusal,
    )
    body = d.import_url("https://example.com/app.yaml")
    assert any("was not checked" in n for n in body["notes"])
    assert not env.docker.of("manifest")


def test_site_local_ipv6_is_refused():
    with pytest.raises(ImportRefused, match="not a public address"):
        fetch("https://evil.example/a.yaml", resolve=lambda h, p: ["fec0::1"], open_=_ok_open)


def test_a_redirect_is_not_followed():
    with pytest.raises(ImportRefused, match="redirect"):
        fetch(
            "https://example.com/a.yaml",
            resolve=_public,
            open_=lambda h, a, p: (302, {"location": "http://10.0.0.1/"}, b""),
        )


def test_a_large_body_is_refused():
    with pytest.raises(ImportRefused, match="64 KiB"):
        fetch("https://example.com/a.yaml", resolve=_public, open_=lambda h, a, p: (200, {}, b"x" * 70000))
