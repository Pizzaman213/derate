"""Standalone software fixtures only; no Docker/policy/isolation probes."""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from backend.serving.apps.errors import AppError
from backend.serving.apps import standalone_login as wrapper
from backend.serving.apps.gate_config import HTTP_WARNING

pytestmark = pytest.mark.raw_http


def configuration(tmp_path, **overrides):
    values = dict(ENABLED="true", APP_ID="fixture", TITLE="Fixture software", HOST="localhost",
                  PORT="18871", UPSTREAM="http://127.0.0.1:18872", USERNAME="derate",
                  PASSWORD="fixture-only-password", STATE_DIR=str(tmp_path / "private"))
    values.update(overrides)
    path = tmp_path / "software.env"
    path.write_text("\n".join(f'{wrapper.PREFIX}{key}="{value}"' for key, value in values.items()))
    return path


@pytest.mark.parametrize("flag", [None, "false"])
def test_disabled_never_constructs_service(tmp_path, monkeypatch, flag, capsys):
    path = tmp_path / "disabled.env"
    path.write_text("UNRELATED=literal\n" + (f"DERATE_LOGIN_ENABLED={flag}\n" if flag else ""))
    monkeypatch.setattr(wrapper, "StandaloneLogin", lambda *_: pytest.fail("disabled listener construction"))
    assert wrapper.main(["--env-file", str(path)]) == 0
    assert "no listener" in capsys.readouterr().out


def test_invalid_port_diagnostic_names_setting_without_echoing_value(tmp_path, capsys):
    secret_marker = "private-value-not-a-port"
    path = configuration(tmp_path, PORT=secret_marker)
    assert wrapper.main(["--env-file", str(path)]) == 1
    diagnostic = capsys.readouterr().err
    assert "DERATE_LOGIN_PORT" in diagnostic
    assert secret_marker not in diagnostic


def test_missing_env_file_diagnostic_does_not_disclose_path(tmp_path, capsys):
    path = tmp_path / "private-location.env"
    assert wrapper.main(["--env-file", str(path)]) == 1
    diagnostic = capsys.readouterr().err
    assert "--env-file" in diagnostic
    assert str(path) not in diagnostic


@pytest.mark.parametrize("field,value", [
    ("ENABLED", "1"), ("APP_ID", "../app"), ("HOST", "127.0.0.1"),
    ("HOST", "0x7f000001"), ("HOST", "http://localhost"), ("PORT", "0"),
    ("PORT", "018871"), ("PORT", "65536"), ("PORT", ""), ("TITLE", "x" * 201),
    ("STATE_DIR", "relative"), ("UPSTREAM", "http://localhost:18872"),
    ("UPSTREAM", "https://127.0.0.1:18872"), ("UPSTREAM", "http://10.0.0.1:18872"),
    ("UPSTREAM", "http://127.0.0.1:18871"), ("UPSTREAM", "http://127.0.0.1:18872/path"),
    ("UPSTREAM", "http://127.0.0.1:65536"), ("UPSTREAM", "http://user@127.0.0.1:18872"),
])
def test_enabled_configuration_fails_closed(tmp_path, field, value):
    with pytest.raises((ValueError, AppError)):
        wrapper.StandaloneConfig.from_file(configuration(tmp_path, **{field: value}))


@pytest.mark.parametrize("name", wrapper.FIELDS[1:])
def test_every_enabled_field_is_required(tmp_path, name):
    with pytest.raises(ValueError, match=f"{wrapper.PREFIX}{name} is required"):
        wrapper.StandaloneConfig.from_file(configuration(tmp_path, **{name: ""}))


@pytest.mark.parametrize("field,value", [("USERNAME", "has/slash"), ("PASSWORD", "short")])
def test_bad_credentials_never_start_runtime(tmp_path, field, value):
    config = wrapper.StandaloneConfig.from_file(configuration(tmp_path, **{field: value}))
    service = wrapper.StandaloneLogin(config)
    try:
        with pytest.raises(ValueError):
            service.start()
        assert not service.runtime.started
    finally:
        service.close()

@pytest.mark.parametrize("text", ["export KEY=value", "BAD KEY=value", "KEY=x\nKEY=y", "KEY='unterminated",
                                  wrapper.PREFIX + "PASSWROD=secret", "KEY=unquoted words", "KEY=x\x00"])
def test_strict_literal_parser(tmp_path, text):
    path = tmp_path / "invalid.env"
    path.write_text(text)
    with pytest.raises(ValueError):
        wrapper.read_env_file(path)


def test_env_file_is_bounded_literal_and_never_process_environment(tmp_path):
    path = configuration(tmp_path)
    with path.open("a") as stream:
        stream.write('\nDOCKER_HOST="$(never-execute)"\nOTHER=\'${LITERAL} # text\'\n')
    original = dict(os.environ)
    config = wrapper.StandaloneConfig.from_file(path)
    assert config.spec.title == "Fixture software"
    assert "fixture-only-password" not in repr(config)
    assert wrapper.read_env_file(path)["OTHER"] == "${LITERAL} # text"
    assert dict(os.environ) == original
    path.write_bytes(b"#" * (wrapper.ENV_LIMIT + 1))
    with pytest.raises(ValueError, match="64 KiB"):
        wrapper.read_env_file(path)


def test_refuses_public_state_permissions_before_listener(tmp_path):
    config = wrapper.StandaloneConfig.from_file(configuration(tmp_path))
    config.state_dir.mkdir(mode=0o755)
    service = wrapper.StandaloneLogin(config)
    try:
        with pytest.raises(ValueError, match="0700"):
            service.start()
        assert not service.runtime.started
    finally:
        service.close()


def unused_lan_port():
    for port in range(18500, 19000):
        with socket.socket() as sock:
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                continue
            return port
    pytest.fail("No isolated 18xxx fixture port available")


def test_real_cli_login_proxy_logout_restart_and_sigterm(tmp_path):
    seen = []

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"private software fixture")

        def do_POST(self):
            if self.headers.get("Transfer-Encoding") == "chunked":
                chunks = []
                while size := int(self.rfile.readline().strip(), 16):
                    chunks.append(self.rfile.read(size))
                    self.rfile.read(2)
                self.rfile.readline()
                payload = b"".join(chunks)
            else:
                payload = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    thread.start()
    port = unused_lan_port()
    path = configuration(tmp_path, PORT=str(port), UPSTREAM=f"http://127.0.0.1:{upstream.server_port}")
    command = [sys.executable, "-m", "backend.serving.apps.standalone_login", "--env-file", str(path)]
    root = Path(__file__).resolve().parents[2]
    processes = []

    def launch():
        process = subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        processes.append(process)
        for _ in range(200):
            if process.poll() is not None:
                out, err = process.communicate()
                pytest.fail(f"Wrapper exited before ready: {out} {err}")
            try:
                if client.get("/_derate/state").status_code == 200:
                    return process
            except httpx.TransportError:
                pass
            time.sleep(0.05)
        pytest.fail("Wrapper listener never became ready")

    with httpx.Client(base_url=f"http://localhost:{port}", trust_env=False, follow_redirects=False) as client:
        try:
            process = launch()
            assert client.get("/private").status_code == 401
            assert client.get("/_derate/login").status_code == 200
            state = client.get("/_derate/state").json()
            assert state["warning"] == HTTP_WARNING
            origin = str(client.base_url).rstrip("/")
            refused = client.post("/_derate/login", headers={"origin": origin},
                                  json=dict(username="derate", password="wrong-password", csrf=state["csrf"]))
            assert refused.status_code == 401 and not seen
            state = client.get("/_derate/state").json()
            login = client.post("/_derate/login", headers={"origin": origin},
                                json=dict(username="derate", password="fixture-only-password", csrf=state["csrf"]))
            assert login.status_code == 200
            token = client.cookies.get("derate_app_fixture_session")
            assert client.get("/private", headers={"authorization": "Bearer browser-secret"}).text == "private software fixture"
            assert all("derate_app_" not in headers.get("Cookie", "") and "Authorization" not in headers for headers in seen)
            assert client.post("/upload", content=b"private upload").status_code == 403
            assert client.post("/upload", content=b"private upload", headers={"origin": origin}).content == b"private upload"
            state = client.get("/_derate/state").json()
            assert client.post("/_derate/logout", headers={"origin": origin}, json={"csrf": state["csrf"]}).status_code == 200
            assert client.get("/private", headers={"cookie": f"derate_app_fixture_session={token}"}).status_code == 401
            state = client.get("/_derate/state").json()
            assert client.post("/_derate/login", headers={"origin": origin}, json=dict(username="derate", password="fixture-only-password", csrf=state["csrf"])).status_code == 200
            token = client.cookies.get("derate_app_fixture_session")
            process.send_signal(signal.SIGTERM)
            out, err = process.communicate(timeout=40)
            assert process.returncode == 0 and HTTP_WARNING in err
            assert "fixture-only-password" not in out + err
            launch()
            assert client.get("/private", headers={"cookie": f"derate_app_fixture_session={token}"}).status_code == 401
            assert (tmp_path / "private").stat().st_mode & 0o777 == 0o700
            assert (tmp_path / "private" / "app-auth.sqlite").stat().st_mode & 0o777 == 0o600
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                    process.communicate(timeout=40)
            upstream.shutdown()
            upstream.server_close()
            thread.join(timeout=5)
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", port)) != 0
