"""Launch-time checks (control_plane/launch/checks) and their wiring in the manager.

The pure checks are tested on their own; the wiring is tested through a real
``DeploymentManager`` with a fake adapter, because the thing that matters is
what a launch does, not that a function returns the right enum.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from control_plane.contracts import DeploymentState as S
from control_plane.contracts import Modality
from control_plane.deploy import events as ev
from control_plane.launch.checks import canary, ibcheck, watchdog
from control_plane.launch.checks.result import failed, inconclusive, ok
from tests import fixtures as fx
from tests.unit.test_deploy import FakeProbe, drain, make_manager, wait_for

# --------------------------------------------------------------------------
# canary: the decision
# --------------------------------------------------------------------------


def _post(status=200, payload=None, error=None):
    seen = {}

    def post(path, body, timeout):
        seen.update(path=path, body=body, timeout=timeout)
        return status, payload, error

    post.seen = seen
    return post


def test_the_canary_asks_for_exactly_one_token_on_the_chat_route():
    post = _post(200, {"choices": [{"message": {"content": "Hi"}}]})
    assert canary.check(post, model="m").ok
    assert post.seen["path"] == "/v1/chat/completions"
    assert post.seen["body"]["max_tokens"] == 1
    assert post.seen["body"]["model"] == "m"


@pytest.mark.parametrize(
    ("status", "payload", "error", "expected"),
    [
        (200, {"choices": [{}]}, None, "ok"),
        (None, None, "connection refused", "failed"),
        (500, {"error": "CUDA error"}, None, "failed"),
        (503, "overloaded", None, "failed"),
        # An embedding or base model refusing chat is not a broken engine.
        (400, {"error": "no chat template"}, None, "inconclusive"),
        (404, {"error": "not found"}, None, "inconclusive"),
        (200, {"choices": []}, None, "inconclusive"),
        (200, "not json", None, "inconclusive"),
        (302, None, None, "inconclusive"),
    ],
)
def test_only_definite_breakage_is_a_failure(status, payload, error, expected):
    assert canary.check(_post(status, payload, error), model="m", pause_s=0).status == expected


# --------------------------------------------------------------------------
# canary: the real HTTP client against a real server
# --------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    status = 200
    body = b'{"choices":[{"message":{"content":"Hi"}}]}'
    seen_auth: list = []

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).seen_auth.append(self.headers.get("Authorization"))
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *a):  # silence
        pass


@pytest.fixture()
def server():
    handler = type("H", (_Handler,), {"seen_auth": []})
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield handler, "http://127.0.0.1:%d" % httpd.server_address[1]
    httpd.shutdown()


def test_http_post_round_trips_and_sends_the_runtime_key(server):
    handler, origin = server
    result = canary.check(canary.http_post(origin, api_key="sekret"), model="m", timeout=5, pause_s=0)
    assert result.ok
    assert handler.seen_auth == ["Bearer sekret"]


@pytest.mark.parametrize(("status", "expected"), [(500, "failed"), (400, "inconclusive")])
def test_http_post_reads_error_statuses(server, status, expected):
    handler, origin = server
    handler.status = status
    handler.body = b'{"error":"x"}'
    assert canary.check(canary.http_post(origin), model="m", timeout=5, pause_s=0).status == expected


def test_a_port_nobody_is_listening_on_is_a_failure():
    result = canary.check(canary.http_post("http://127.0.0.1:9"), model="m", timeout=2, pause_s=0)
    assert result.failed


# --------------------------------------------------------------------------
# watchdog and ibcheck
# --------------------------------------------------------------------------


def test_the_watchdog_only_fires_after_the_engine_said_it_was_up():
    assert not watchdog.stalled(None, now=10_000.0)
    assert not watchdog.stalled(100.0, now=100.0 + watchdog.BOUND_PORT_GRACE_S - 1)
    assert watchdog.stalled(100.0, now=100.0 + watchdog.BOUND_PORT_GRACE_S)


def test_the_startup_line_is_recognised_inside_uvicorns_prefix():
    assert watchdog.is_startup_complete("INFO:     Application startup complete.")
    assert not watchdog.is_startup_complete("INFO:     Started server process [1]")


def test_ibcheck_says_which_transport_nccl_chose():
    assert ibcheck.assess(["NCCL INFO NET/IB : Using [0]rocep1s0f0:1/RoCE"]).ok
    assert ibcheck.assess(["NCCL INFO NET/IB : No device found."]).failed
    # No device found wins even if a later line reports sockets in use.
    assert ibcheck.assess(["NET/IB : No device found.", "NET/IB : Using x"]).failed
    # NCCL prints neither without NCCL_DEBUG=INFO: that is not a pass.
    assert ibcheck.assess(["Loading weights"]).status == "inconclusive"


# --------------------------------------------------------------------------
# the import rule
# --------------------------------------------------------------------------


def test_the_checks_do_not_import_the_launcher():
    from tests.unit.test_engine_registry import _leaked_after

    leaked = _leaked_after(
        "import control_plane.launch.checks.canary, control_plane.launch.checks.watchdog,"
        " control_plane.launch.checks.ibcheck, control_plane.launch.checks.result,"
        " control_plane.launch.checks.ready"
    )
    assert not leaked, leaked


# --------------------------------------------------------------------------
# wiring: a launch through the real manager
# --------------------------------------------------------------------------


def _launch(tmp_path, *, probe=None, canary_fn=None, plan=None, output=None, modality=None, **kw):
    manager = make_manager(tmp_path, probe=probe or FakeProbe(), canary_fn=canary_fn, **kw)
    if output is not None:
        manager.adapter.launch_output = output
    extra = {"modality": modality} if modality is not None else {}
    dep = manager.launch(
        fx.QWEN3_30B_A3B, plan or fx.single_node_plan(), fx.fits(), "vllm", 8192, 64, **extra
    )
    return manager, dep


def test_a_failed_canary_refuses_ready_and_says_why(tmp_path):
    manager, dep = _launch(tmp_path, canary_fn=lambda post, model: failed("could not decode a token"))
    assert wait_for(lambda: dep.state is S.FAILED)
    assert "could not decode a token" in dep.last_error
    manager.close()


@pytest.mark.parametrize(
    "result",
    [ok("fine"), inconclusive("400 from a base model")],
    ids=["ok", "inconclusive"],
)
def test_a_passing_or_undecided_canary_leaves_the_launch_alone(tmp_path, result):
    manager, dep = _launch(tmp_path, canary_fn=lambda post, model: result)
    assert wait_for(lambda: dep.state is S.READY)
    manager.close()


def test_a_canary_that_raises_is_ignored(tmp_path):
    def boom(post, model):
        raise RuntimeError("bug in the check")

    manager, dep = _launch(tmp_path, canary_fn=boom)
    assert wait_for(lambda: dep.state is S.READY)
    manager.close()


@pytest.mark.parametrize("modality", [Modality.EMBEDDING, Modality.SPEECH, Modality.TRANSCRIPTION])
def test_a_model_that_is_not_text_is_never_asked_to_chat(tmp_path, modality):
    calls = []
    manager, dep = _launch(
        tmp_path, modality=modality,
        canary_fn=lambda post, model: calls.append(model) or failed("must not run"),
    )
    assert wait_for(lambda: dep.state is S.READY)
    assert calls == []
    manager.close()


def test_the_canary_is_off_unless_one_is_given(tmp_path):
    """A fake backend must never be sent a real request."""
    manager = make_manager(tmp_path, probe=FakeProbe())
    assert manager._canary is None
    manager.close()


def test_node_py_turns_the_canary_on_for_a_real_deployment():
    """The canary is opt-in, so the one production construction site has to opt
    in. Read from source: building a whole node needs a registry and a socket."""
    from pathlib import Path

    node = (Path(__file__).resolve().parents[2] / "control_plane" / "node.py").read_text()
    assert "canary_fn=canary_check.check" in node
    assert "from control_plane.launch.checks import canary as canary_check" in node


def test_a_port_that_never_binds_fails_fast_and_stops_the_containers(tmp_path):
    offset = [0.0]
    manager, dep = _launch(
        tmp_path,
        probe=FakeProbe(healthy_by_default=False),
        output=["INFO:     Application startup complete."],
        clock=lambda: time.time() + offset[0],
        ready_timeout_s=1_000_000.0,
    )
    record = manager._records[dep.deployment_id]
    assert wait_for(lambda: record.startup_complete_at is not None)
    offset[0] = watchdog.BOUND_PORT_GRACE_S + 10  # the grace has now passed
    assert wait_for(lambda: dep.state is S.FAILED)
    assert "never bound it" in dep.last_error
    assert record.cluster_id in manager.adapter.stops
    manager.close()


def test_without_the_startup_line_the_watchdog_never_fires(tmp_path):
    offset = [0.0]
    manager, dep = _launch(
        tmp_path,
        probe=FakeProbe(healthy_by_default=False),
        output=["Loading weights"],
        clock=lambda: time.time() + offset[0],
        ready_timeout_s=1_000_000.0,
    )
    time.sleep(0.2)
    offset[0] = 10_000.0
    time.sleep(0.2)
    assert dep.state is S.LAUNCHING
    manager.stop(dep.deployment_id)
    manager.close()


def test_no_infiniband_device_is_reported_but_does_not_refuse_the_launch(tmp_path):
    manager, dep = _launch(
        tmp_path, plan=fx.pp2_plan(), output=["NCCL INFO NET/IB : No device found."]
    )
    assert wait_for(lambda: dep.state is S.READY)
    events = drain(manager.bus, ev.INTERCONNECT_DEGRADED)
    assert len(events) == 1 and "TCP" in events[0]["detail"]
    manager.close()


def test_a_single_node_launch_is_not_asked_about_the_interconnect(tmp_path):
    manager, dep = _launch(tmp_path, output=["NCCL INFO NET/IB : No device found."])
    assert wait_for(lambda: dep.state is S.READY)
    assert drain(manager.bus, ev.INTERCONNECT_DEGRADED) == []
    manager.close()


# --------------------------------------------------------------------------
# the runtime key must not leave the backend it was meant for
# --------------------------------------------------------------------------


def test_a_redirect_is_not_followed_so_the_key_never_reaches_another_host():
    """urllib's default handler re-issues the request to ``Location`` carrying
    every header but Content-*. Reproduced before the fix: the second host
    received ``Bearer derate-SECRET``."""
    seen: list = []

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        do_POST = do_GET

        def log_message(self, *a):
            pass

    other = HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()

    class Redirector(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:%d/x" % other.server_address[1])
            self.end_headers()

        def log_message(self, *a):
            pass

    front = HTTPServer(("127.0.0.1", 0), Redirector)
    threading.Thread(target=front.serve_forever, daemon=True).start()
    try:
        origin = "http://127.0.0.1:%d" % front.server_address[1]
        result = canary.check(canary.http_post(origin, api_key="derate-SECRET"), model="m", timeout=5, pause_s=0)
    finally:
        front.shutdown()
        other.shutdown()
    assert result.status == "inconclusive"
    assert seen == [], "the runtime key was sent to a second host: %r" % seen


def test_a_key_echoed_in_an_error_body_is_removed_before_the_body_is_cut(server):
    """The detail keeps 300 characters of the backend's body. A key that
    straddles character 300 would survive an exact-match scrub as a prefix."""
    handler, origin = server
    key = "derate-abc123_" + "s" * 40
    handler.status = 500
    handler.body = json.dumps({"error": "x" * 280 + key + " rejected"}).encode()
    result = canary.check(canary.http_post(origin, api_key=key), model="m", timeout=5, pause_s=0)
    assert result.failed
    # The cut at 300 characters may trim the closing bracket; the point is that
    # no part of the key survives it.
    assert "derate-" not in result.detail and "[redacted" in result.detail


# --------------------------------------------------------------------------
# found by the break-it review
# --------------------------------------------------------------------------


@pytest.mark.parametrize("result", [ok("fine"), failed("canary says no")], ids=["ok", "failed"])
def test_a_stop_during_the_canary_is_neither_a_crash_nor_overwritten(tmp_path, result):
    """The canary can run for minutes after the port answers. stop() moves a
    LAUNCHING deployment to FAILED meanwhile; the waiter then tried FAILED ->
    READY (IllegalTransition on its thread) or overwrote the operator's reason."""
    entered, release, errors = threading.Event(), threading.Event(), []
    previous = threading.excepthook
    threading.excepthook = errors.append

    def slow(post, model):
        entered.set()
        release.wait(5)
        return result

    manager, dep = _launch(tmp_path, canary_fn=slow)
    try:
        assert entered.wait(5)
        manager.stop(dep.deployment_id)
        reason = dep.last_error
        release.set()
        time.sleep(0.3)
    finally:
        threading.excepthook = previous
    assert errors == [], errors
    assert dep.state is S.FAILED
    assert dep.last_error == reason
    manager.close()


def test_a_slow_dripping_body_is_cut_off_at_the_deadline():
    """urlopen's timeout bounds each socket read, so one byte every 0.3 s never
    trips it. Measured before the fix: 20 s held against timeout=1.0."""

    class Drip(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.3)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        post = canary.http_post("http://127.0.0.1:%d" % httpd.server_address[1])
        started = time.monotonic()
        status, _payload, error = post(canary.CHAT_PATH, {}, 1.5)
        elapsed = time.monotonic() - started
    finally:
        httpd.shutdown()
    assert status is None and error
    assert elapsed < 5, elapsed


def _replies(*items):
    queue, calls = list(items), []

    def post(path, body, timeout):
        calls.append(1)
        return queue.pop(0)

    post.calls = calls
    return post


def test_a_cold_first_failure_is_retried_once():
    post = _replies((500, "cold", None), (200, {"choices": [{}]}, None))
    assert canary.check(post, model="m", pause_s=0).ok and len(post.calls) == 2


def test_a_second_failure_is_final():
    post = _replies((500, "a", None), (None, None, "refused"))
    assert canary.check(post, model="m", pause_s=0).failed and len(post.calls) == 2


@pytest.mark.parametrize("reply", [(400, "no chat", None), (200, {"choices": [{}]}, None)])
def test_an_answer_that_is_not_a_failure_is_not_retried(reply):
    post = _replies(reply)
    canary.check(post, model="m", pause_s=0)
    assert len(post.calls) == 1


def test_a_stranger_on_the_port_is_not_reported_as_a_port_that_never_bound(tmp_path):
    """The watchdog's sentence says nothing is answering. A port that answers
    with another model is a different fault, handled by the identity probe."""

    def stranger(url, timeout=3.0, expect_model=None, api_key=None):
        return False, "%s is serving other, not %s -- something else is already on this port." % (
            url, expect_model)

    offset = [0.0]
    manager, dep = _launch(
        tmp_path, probe=stranger, output=["INFO:     Application startup complete."],
        clock=lambda: time.time() + offset[0], ready_timeout_s=1_000_000.0,
    )
    record = manager._records[dep.deployment_id]
    assert wait_for(lambda: record.startup_complete_at is not None)
    offset[0] = watchdog.BOUND_PORT_GRACE_S + 10
    time.sleep(0.3)
    assert dep.state is S.LAUNCHING
    manager.stop(dep.deployment_id)
    manager.close()


def test_the_startup_marker_matches_the_one_the_progress_table_reads():
    """launch/ cannot import deploy/progress.py, so the literal exists twice.
    This is what stops the copies drifting."""
    from pathlib import Path

    table = (Path(__file__).resolve().parents[2] / "control_plane" / "deploy" / "progress.py").read_text()
    assert '"%s"' % watchdog.STARTUP_COMPLETE_MARK in table
