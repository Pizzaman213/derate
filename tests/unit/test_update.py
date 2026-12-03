"""Settings -> Update: channel from the image name, never from a guess."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.core import update
from backend.serving.gateway.app import create_app


@pytest.mark.parametrize("image,want", [
    ("ghcr.io/pizzaman213/derate/node:latest", "main"),
    ("ghcr.io/pizzaman213/derate/node-dev:latest", "dev"),
    ("ghcr.io/pizzaman213/derate/node-dev@sha256:abc", "dev"),
    ("ghcr.io/pizzaman213/derate/node", "main"),
    ("derate/node:latest", "unknown"),
    ("", "unknown"),
])
def test_channel(image, want):
    assert update.channel(image) == want


def test_tracking_image_follows_latest_of_same_repo():
    assert update.tracking_image("ghcr.io/pizzaman213/derate/node-dev@sha256:abc") \
        == "ghcr.io/pizzaman213/derate/node-dev:latest"


def test_status_never_raises_without_docker(monkeypatch):
    monkeypatch.setenv("DERATE_IMAGE", "ghcr.io/pizzaman213/derate/node:latest")
    monkeypatch.setattr(update, "_docker", lambda *a, **k: None)
    st = update.status()
    assert st.channel == "main" and st.update_available is None and not st.can_apply


def test_recreate_argv_carries_mounts_and_env():
    inspect = {"Name": "/derate", "HostConfig": {
        "NetworkMode": "host", "PidMode": "host", "Binds": ["derate:/data"],
        "RestartPolicy": {"Name": "unless-stopped"}, "DeviceRequests": [{}]},
        "Config": {"Labels": {"io.derate.node": "1"}, "Env": ["DERATE_PORT=8088", "PATH=/x"]}}
    argv = update.recreate_argv(inspect, "img:latest")
    assert argv[-1] == "img:latest" and "derate:/data" in argv
    assert "DERATE_PORT=8088" in argv and "PATH=/x" not in argv
    assert "DERATE_IMAGE=img:latest" in argv


def test_recreate_does_not_pin_the_old_build_or_digest():
    inspect = {"Config": {"Env": ["DERATE_BUILD=old", "DERATE_IMAGE_DIGEST=sha256:old", "DERATE_IMAGE=x@sha256:old", None]}}
    argv = update.recreate_argv(inspect, "img:latest")
    assert not any(a.startswith(("DERATE_BUILD=", "DERATE_IMAGE_DIGEST=", "DERATE_IMAGE=x")) for a in argv)


def test_recreate_does_not_pin_the_old_images_ui_dir():
    """The old image bakes DERATE_UI_DIR into its own env, and inspect reports it
    alongside install.sh's. The new image names its own UI folder."""
    inspect = {"Config": {"Env": ["DERATE_UI_DIR=/opt/derate/ui/dist", "DERATE_PORT=8088"]}}
    argv = update.recreate_argv(inspect, "img:latest")
    assert not any(a.startswith("DERATE_UI_DIR=") for a in argv)
    assert "DERATE_PORT=8088" in argv


def test_the_image_still_answers_the_ui_path_old_updaters_forward():
    """A node already deployed runs ITS OWN update.py, which forwards the old
    DERATE_UI_DIR. That code cannot be patched, so the new image must answer it."""
    from pathlib import Path
    dockerfile = (Path(__file__).resolve().parents[2] / "Dockerfile").read_text()
    assert "ln -s /opt/derate/derate/core/frontend/dist /opt/derate/ui/dist" in dockerfile


def test_socket_source_follows_the_nodes_own_mount():
    rootless = {"HostConfig": {"Binds": ["/run/user/1000/docker.sock:/var/run/docker.sock"]}}
    assert update.docker_socket_source(rootless) == "/run/user/1000/docker.sock"
    assert update.docker_socket_source({}) == "/var/run/docker.sock"


def test_swap_script_rolls_back_and_quotes():
    s = update.swap_script("derate", ["docker", "run", "-e", "A=b c; rm -rf /"])
    assert "docker stop derate" in s and "docker rename derate-old derate" in s
    assert "'A=b c; rm -rf /'" in s and "docker start derate" in s


def test_null_repo_digests_does_not_raise(monkeypatch):
    monkeypatch.setattr(update, "_docker", lambda *a, **k: "null")
    assert update._local_digest("ghcr.io/pizzaman213/derate/node:latest") == ""


def test_tracking_image_is_lowercased():
    assert update.tracking_image("GHCR.io/Pizzaman213/derate/node") == "ghcr.io/pizzaman213/derate/node:latest"


def test_routes_are_gated_and_report_status(monkeypatch):
    monkeypatch.setattr(update, "_docker", lambda *a, **k: None)
    client = TestClient(create_app())
    body = client.get("/api/update").json()
    assert body["channel"] in {"main", "dev", "unknown"} and body["can_apply"] is False
    assert client.post("/api/update").status_code == 409


@pytest.mark.raw_http
def test_update_requires_a_session():
    assert TestClient(create_app()).get("/api/update").status_code == 401


def test_apply_runs_bare_docker_inside_the_helper(monkeypatch):
    """The swap runs in a helper container: the host's docker path is not there."""
    monkeypatch.setenv("DERATE_IMAGE", "ghcr.io/pizzaman213/derate/node-dev:latest")
    inspect = json.dumps([{"Name": "/derate", "HostConfig": {"NetworkMode": "host"}, "Config": {}}])
    calls = []

    def fake(*args, **kw):
        calls.append(args)
        if args[:1] == ("ps",):
            return "abc"
        if args[:1] == ("inspect",):
            return inspect
        return "ok"

    monkeypatch.setattr(update, "_docker", fake)
    monkeypatch.setattr(update.shutil, "which", lambda _: "/opt/host/bin/docker")
    ok, _ = update.apply()
    script = next(a for a in calls if a[:2] == ("run", "-d"))[-1]
    assert ok and "/opt/host/bin/docker" not in script and "docker run -d --name derate" in script


# --- the swap, run for real against a fake docker --------------------------


def _run_swap(tmp_path, *, run_rc, healthy):
    """Execute swap_script under sh with docker, curl and sleep faked on PATH;
    return (exit code, the docker calls in order)."""
    import os
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    (bin_dir / "docker").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        f'if [ "$1" = run ]; then exit {run_rc}; fi\n'
        "exit 0\n"
    )
    (bin_dir / "curl").write_text(f"#!/bin/sh\nexit {0 if healthy else 7}\n")
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
    for tool in ("docker", "curl", "sleep"):
        (bin_dir / tool).chmod(0o755)
    script = update.swap_script(
        "derate", ["docker", "run", "-d", "--name", "derate", "img:new"],
        ["http://127.0.0.1:8081/agent/health"], wait_s=4, poll_s=1,
    )
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    proc = subprocess.run(["sh", "-c", script], env=env, capture_output=True, timeout=30)
    return proc.returncode, log.read_text().splitlines()


def test_a_failed_run_removes_the_new_container_before_renaming_the_old_back(tmp_path):
    """`docker run -d` can fail after creating the container. Left in place it
    holds the name, the rename back fails, and the broken one restarts."""
    rc, calls = _run_swap(tmp_path, run_rc=125, healthy=True)
    assert rc == 1
    assert calls[-3:] == ["rm -f derate", "rename derate-old derate", "start derate"]


def test_a_new_container_that_never_answers_health_is_rolled_back(tmp_path):
    """`run -d` succeeding only means the container was created; an image that
    dies on boot must not replace a working node."""
    rc, calls = _run_swap(tmp_path, run_rc=0, healthy=False)
    assert rc == 1
    assert "rm derate-old" not in calls
    assert calls[-3:] == ["rm -f derate", "rename derate-old derate", "start derate"]


def test_a_healthy_new_container_retires_the_old_one(tmp_path):
    rc, calls = _run_swap(tmp_path, run_rc=0, healthy=True)
    assert rc == 0
    assert calls[-1] == "rm derate-old"
    assert "rename derate-old derate" not in calls


def test_the_health_poll_uses_the_nodes_own_agent_port():
    inspect = {"Config": {"Env": ["DERATE_AGENT_PORT=19081", "DERATE_PORT=19080"]}}
    assert update.health_urls(inspect) == [
        "http://127.0.0.1:19081/agent/health",
        "http://127.0.0.1:19080/agent/health",
    ]


# --- what the update keeps -------------------------------------------------


def test_a_digest_pinned_install_is_reported_and_not_moved_to_latest(monkeypatch):
    """`install.sh --digest` is a decision; following :latest silently undid it."""
    pin = "sha256:" + "a" * 64
    monkeypatch.setenv("DERATE_IMAGE", f"ghcr.io/pizzaman213/derate/node@{pin}")
    monkeypatch.setattr(
        update, "_docker",
        lambda *a, **k: ("sha256:" + "b" * 64) if "imagetools" in a else "27.0",
    )
    st = update.status()
    assert st.pinned == pin and st.installed_digest == pin
    assert st.update_available is True
    assert not st.can_apply and pin in st.reason and "--digest" in st.reason
    ok, msg = update.apply()
    assert not ok and msg == st.reason


def test_a_tag_install_is_not_pinned():
    assert update.pinned_digest("ghcr.io/pizzaman213/derate/node:latest") == ""
    assert update.pinned_digest("ghcr.io/pizzaman213/derate/node@sha256:abc") == "sha256:abc"


def test_recreate_carries_the_hub_token_proxies_and_nvidia_env():
    env = [
        "HF_TOKEN=hf_x", "HTTP_PROXY=http://p:3128", "https_proxy=http://p:3128",
        "NO_PROXY=localhost", "no_proxy=localhost", "HTTPS_PROXY=http://p:3128",
        "http_proxy=http://p:3128", "NVIDIA_VISIBLE_DEVICES=all",
        "NVIDIA_DRIVER_CAPABILITIES=compute,utility", "PATH=/usr/bin", "LANG=C",
    ]
    argv = update.recreate_argv({"Config": {"Env": env}}, "img:latest")
    for kept in env[:9]:
        assert kept in argv
    assert "PATH=/usr/bin" not in argv and "LANG=C" not in argv
