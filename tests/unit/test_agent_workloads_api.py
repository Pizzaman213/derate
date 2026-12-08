"""The launcher's verbs on the node agent, through the app with a scripted docker.

Token first on every route, then the status codes and body shapes the
coordinator's launcher (Step 3) is written against.
"""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from backend.cluster.registry import workloads_api
from backend.cluster.registry.agent import NodeAgent, create_agent_app
from backend.models.Drate_infrince.host import HostError, HostWorkloads
from backend.models.Drate_infrince.imagejobs import ImageJobs
from backend.models.Drate_infrince.weightjobs import WeightJobs
from tests.unit.test_agent_tokens import profile
from tests.unit.test_Drate_infrince_host import WID, FakeDocker, FakePopen, vllm_start

TOKEN = "agent-token"
HEADERS = {"X-Derate-Token": TOKEN}


class World:
    def __init__(self, tmp_path):
        self.docker = FakeDocker()
        self.popen = FakePopen()
        self.events: list = []
        self.agent = NodeAgent(profile(), token=TOKEN)
        cache = tmp_path / "hf"
        (cache / "hub").mkdir(parents=True)
        self.host = HostWorkloads(
            self.docker, log_dir=tmp_path / "logs", hf_cache_root=cache,
            journal=lambda k, d: self.events.append((k, d)), node_address="10.0.0.12",
            popen=self.popen, infiniband_device=tmp_path / "none",
        )
        self.images = ImageJobs(self.docker, popen=self.popen)
        self.weights = WeightJobs(cache / "hub", worker_module="nonexistent_worker", poll_s=0.05)
        app = create_agent_app(self.agent)
        app.include_router(workloads_api.router(self.agent, self.host, self.images, self.weights))
        self.client = TestClient(app)

    def close(self):
        self.host.stop_events()
        self.weights.shutdown()


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.close()


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_every_route_is_token_gated(world):
    c = world.client
    body = vllm_start().to_dict()
    for method, path, kw in (
        ("post", "/agent/workloads", {"json": body}),
        ("get", "/agent/workloads", {}),
        ("get", f"/agent/workloads/{WID}", {}),
        ("get", f"/agent/workloads/{WID}/logs", {}),
        ("get", f"/agent/workloads/{WID}/command", {}),
        ("delete", f"/agent/workloads/{WID}", {}),
        ("post", "/agent/images/pull", {"json": {"image": "alpine:3"}}),
        ("get", "/agent/images/pull/pj-x", {}),
        ("get", "/agent/images", {"params": {"refs": "alpine:3"}}),
        ("post", "/agent/images/probe", {"json": {"image": "a:1", "script": "print(1)"}}),
        ("post", "/agent/images/prune-cache", {"json": {"engine": "vllm", "keep_versions": []}}),
        ("post", "/agent/weights", {"json": {"repo": "acme/tiny"}}),
        ("get", "/agent/weights", {}),
        ("get", "/agent/weights/dl-x", {}),
        ("get", "/agent/weights/path", {"params": {"repo": "acme/tiny"}}),
        ("post", "/agent/weights/dl-x/pause", {}),
        ("post", "/agent/weights/dl-x/resume", {}),
        ("delete", "/agent/weights/dl-x", {}),
        ("get", "/agent/ports/free", {}),
    ):
        assert getattr(c, method)(path, **kw).status_code == 403, (method, path)
        assert getattr(c, method)(path, headers={"X-Derate-Token": "wrong"}, **kw).status_code == 403
    assert world.docker.calls == [] and world.popen.procs == []


def test_start_answers_202_with_the_rank_and_refuses_bad_bodies(world):
    c = world.client
    bad = c.post("/agent/workloads", json={**vllm_start().to_dict(), "shm_size": "32gb"}, headers=HEADERS)
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_workload" and "shm_size" in bad.json()["message"]
    assert c.post("/agent/workloads", json=[1], headers=HEADERS).status_code == 422  # FastAPI, as on /agent/reach
    assert c.post("/agent/workloads", json={"argv": "x"}, headers=HEADERS).status_code == 400

    world.docker.host_devices.add("/dev/infiniband")  # one create: no learn-once remake
    ok = c.post("/agent/workloads", json=vllm_start().to_dict(), headers=HEADERS)
    assert ok.status_code == 202, ok.text
    assert ok.json() == {
        "workload_id": WID, "rank": 0, "container": "derate-dw-0123456789ab-r0", "state": "running",
        "exit_code": None, "started_at": ok.json()["started_at"], "finished_at": None,
        "image_id": "sha256:imageid", "ephemeral": False, "container_id": ok.json()["container_id"],
    }
    again = c.post("/agent/workloads", json=vllm_start().to_dict(), headers=HEADERS)
    assert again.status_code == 202 and len(world.docker.of("create")) == 1


def test_docker_refusals_are_409_with_dockers_reason(world):
    world.docker.fail["create"] = "docker: Error response from daemon: Unable to find image 'x:1' locally"
    r = world.client.post("/agent/workloads", json=vllm_start().to_dict(), headers=HEADERS)
    assert r.status_code == 409
    assert r.json() == {"code": "docker_failed",
                        "message": "docker: Error response from daemon: Unable to find image 'x:1' locally"}


def test_an_unknown_workload_is_503_while_docker_is_down_and_404_once_it_answers(world):
    """`Launcher.is_running` reads a 404 as the rank being gone. Before the
    table has been read -- or while docker is unreachable -- nothing has
    looked, and a 404 there turned a node with a stalled daemon into a
    deployment the coordinator declared dead."""
    c = world.client
    assert world.host.available() == (False, "the workload table has not been read yet")
    r = c.get(f"/agent/workloads/{WID}", headers=HEADERS)
    assert r.status_code == 503
    assert r.json() == {"code": "docker_unavailable", "message": "the workload table has not been read yet"}
    world.host.seed()
    r = c.get(f"/agent/workloads/{WID}", headers=HEADERS)
    assert (r.status_code, r.json()) == (404, {"code": "unknown_workload"})
    world.docker.fail["ps"] = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
    world.host.seed()
    r = c.get(f"/agent/workloads/{WID}", headers=HEADERS)
    assert r.status_code == 503 and "Cannot connect to the Docker daemon" in r.json()["message"]


def test_a_malformed_workload_id_is_400_on_every_workload_route(world):
    c = world.client
    for bad in ("x", "dw-ZZZZZZZZZZZZ", "dw-0123456789abcd", "derate-dw-0123456789ab-r0"):
        for method, path in (
            ("get", f"/agent/workloads/{bad}"),
            ("get", f"/agent/workloads/{bad}/logs"),
            ("get", f"/agent/workloads/{bad}/command"),
            ("delete", f"/agent/workloads/{bad}"),
        ):
            r = getattr(c, method)(path, headers=HEADERS)
            assert r.status_code == 400 and r.json()["code"] == "invalid_workload", (method, path, r.text)
    assert world.docker.calls == [] and not (world.host._log_dir).exists()


def test_list_get_delete_and_command_shapes(world):
    c = world.client
    listing = c.get("/agent/workloads", headers=HEADERS).json()
    assert listing == {"workloads": [], "available": False,
                       "reason": "the workload table has not been read yet"}
    world.host.seed()  # a 404 is an answer only once the table can be believed
    assert c.get(f"/agent/workloads/{WID}", headers=HEADERS).status_code == 404
    assert c.get(f"/agent/workloads/{WID}", headers=HEADERS).json() == {"code": "unknown_workload"}
    assert c.get(f"/agent/workloads/{WID}/command", headers=HEADERS).status_code == 404
    assert c.delete(f"/agent/workloads/{WID}", headers=HEADERS).json() == {"ranks": []}

    c.post("/agent/workloads", json=vllm_start().to_dict(), headers=HEADERS)
    got = c.get(f"/agent/workloads/{WID}", headers=HEADERS).json()
    assert [r["state"] for r in got["ranks"]] == ["running"]
    assert c.get("/agent/workloads", headers=HEADERS).json()["workloads"][0]["workload_id"] == WID
    cmd = c.get(f"/agent/workloads/{WID}/command", params={"rank": 0}, headers=HEADERS).json()
    assert cmd == {"argv": ["vllm", "serve", "Qwen/Qwen3-4B", "--port", "8100"]}

    gone = c.delete(f"/agent/workloads/{WID}", params={"grace": 2}, headers=HEADERS)
    assert gone.status_code == 200
    assert gone.json()["ranks"][0]["state"] == "removed" and gone.json()["ranks"][0]["exit_code"] == 0
    assert world.docker.of("stop") == [["stop", "-t", "2", "derate-dw-0123456789ab-r0"]]
    assert c.get(f"/agent/workloads/{WID}", headers=HEADERS).status_code == 404


def test_logs_tail_is_text_and_follow_ends_when_the_rank_dies(world):
    c = world.client
    assert c.get(f"/agent/workloads/{WID}/logs", headers=HEADERS).status_code == 404
    row = c.post("/agent/workloads", json=vllm_start().to_dict(), headers=HEADERS).json()
    logs = world.popen.last("logs")
    logs.feed("INFO one", "INFO two")
    assert _wait(lambda: world.host.tail(WID, 0, 5) == ["INFO one", "INFO two"])
    plain = c.get(f"/agent/workloads/{WID}/logs", params={"tail": 1}, headers=HEADERS)
    assert plain.status_code == 200 and plain.headers["content-type"].startswith("text/plain")
    assert plain.text == "INFO two\n"

    def die_later():
        time.sleep(0.3)
        logs.feed("INFO three")
        time.sleep(0.2)
        world.host._apply_event({"Type": "container", "Action": "die", "Actor": {"Attributes": {
            "exitCode": "1", "name": row["container"], "io.derate.workload": WID, "io.derate.rank": "0"}}})
        logs.close(0)

    threading.Thread(target=die_later, daemon=True).start()
    started = time.monotonic()
    with c.stream("GET", f"/agent/workloads/{WID}/logs", params={"follow": 1, "tail": 2}, headers=HEADERS) as r:
        assert r.status_code == 200
        body = "".join(r.iter_text())
    assert body == "INFO one\nINFO two\nINFO three\n"
    assert time.monotonic() - started < 5.0
    assert world.host.rank(WID, 0).state == "exited"


def test_image_routes(world):
    c = world.client
    assert c.post("/agent/images/pull", json={"image": "-x"}, headers=HEADERS).status_code == 400
    r = c.post("/agent/images/pull", json={"image": "alpine:3"}, headers=HEADERS)
    assert r.status_code == 202 and r.json()["job_id"].startswith("pj-")
    job_id = r.json()["job_id"]
    assert c.get("/agent/images/pull/pj-nope", headers=HEADERS).status_code == 404
    status = c.get(f"/agent/images/pull/{job_id}", headers=HEADERS).json()
    assert status["state"] == "running" and status["image"] == "alpine:3"
    assert _wait(lambda: world.popen.of("pull"))
    world.popen.last("pull").close(0)
    assert _wait(lambda: c.get(f"/agent/images/pull/{job_id}", headers=HEADERS).json()["state"] == "done")

    world.docker.images["alpine:3"] = ("sha256:aaa", ["alpine@sha256:00bf"])
    present = c.get("/agent/images", params={"refs": "alpine:3,nosuch:1"}, headers=HEADERS).json()
    assert present["alpine:3"]["present"] is True and present["nosuch:1"]["present"] is False

    probe = c.post("/agent/images/probe", json={"image": "img:1", "script": "print(1)", "gpus": True,
                                                "timeout_s": 5}, headers=HEADERS)
    assert probe.json() == {"returncode": 0, "stdout": "probe-out\n", "stderr": ""}
    assert c.post("/agent/images/probe", json={"image": "img:1", "script": ""}, headers=HEADERS).status_code == 400
    for bad_timeout in (-1, 0, True, "5"):
        r = c.post("/agent/images/probe", json={"image": "img:1", "script": "x", "timeout_s": bad_timeout},
                   headers=HEADERS)
        assert r.status_code == 400 and "timeout_s" in r.json()["message"], bad_timeout
    # Python's encoder writes these as bare tokens and its decoder reads them
    # back; `NaN <= 0` is False, so the sign test alone let NaN through.
    for token in ("NaN", "Infinity"):
        r = c.post("/agent/images/probe", content=b'{"image": "img:1", "script": "x", "timeout_s": %s}' % token.encode(),
                   headers={**HEADERS, "content-type": "application/json"})
        assert r.status_code == 400 and "finite" in r.json()["message"], token
    # The entrypoint form: a program name and plain args, no script needed.
    by_program = c.post("/agent/images/probe", json={"image": "img:1", "entrypoint": "llama-server",
                                                     "args": ["--version"]}, headers=HEADERS)
    assert by_program.status_code == 200 and by_program.json()["returncode"] == 0
    assert c.post("/agent/images/probe", json={"image": "img:1", "entrypoint": "sh -c"}, headers=HEADERS).status_code == 400
    assert c.post("/agent/images/probe", json={"image": "img:1", "entrypoint": "ls", "args": ["a\nb"]},
                  headers=HEADERS).status_code == 400

    root = world.host.hf_cache_root / "derate-runtime-cache" / "vllm"
    (root / "0.9.0").mkdir(parents=True)
    (root / "0.11.0").mkdir()
    pruned = c.post("/agent/images/prune-cache", json={"engine": "vllm", "keep_versions": ["0.11.0"]},
                    headers=HEADERS)
    assert pruned.json() == {"removed": ["0.9.0"], "failed": {}}
    assert c.post("/agent/images/prune-cache", json={"engine": "../x", "keep_versions": []},
                  headers=HEADERS).status_code == 400


def test_weight_routes(world):
    c = world.client
    assert c.post("/agent/weights", json={"repo": "not a repo"}, headers=HEADERS).status_code == 400
    assert c.post("/agent/weights", json={"repo": "acme/tiny", "patterns": "x"}, headers=HEADERS).status_code == 400
    for bad_total in ("12", -1, True, 1.5):
        r = c.post("/agent/weights", json={"repo": "acme/tiny", "total_bytes": bad_total}, headers=HEADERS)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_total"), bad_total
    # A revision reaches the worker's argv and a cache path: a sha or a
    # hub-shaped branch/tag name, nothing else.
    for bad_rev in ("", "../main", "main branch", "a" * 129, "x\ny", 7):
        r = c.post("/agent/weights", json={"repo": "acme/tiny", "revision": bad_rev}, headers=HEADERS)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_repo"), bad_rev
    for bad_rev in ("../main", "main branch", "a" * 129):
        r = c.get("/agent/weights/path", params={"repo": "acme/tiny", "revision": bad_rev}, headers=HEADERS)
        assert (r.status_code, r.json()["code"]) == (400, "invalid_repo"), bad_rev
    assert c.get("/agent/weights/path", params={"repo": "acme/tiny", "revision": "v1.0-rc.2"},
                 headers=HEADERS).status_code == 200
    assert c.get("/agent/weights", headers=HEADERS).json() == {"jobs": []}
    r = c.post("/agent/weights", json={"repo": "acme/tiny", "revision": None, "patterns": ["*.gguf"],
                                       "total_bytes": 4096},
               headers=HEADERS)
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    assert job_id.startswith("dl-") and r.json()["repo_id"] == "acme/tiny" and r.json()["total"] == 4096
    listed = c.get("/agent/weights", headers=HEADERS).json()["jobs"]
    assert [j["download_id"] for j in listed] == [job_id] and "job_id" not in listed[0]
    assert c.get("/agent/weights/dl-nope", headers=HEADERS).status_code == 404
    got = c.get(f"/agent/weights/{job_id}", headers=HEADERS).json()
    assert got["download_id"] == job_id and got["patterns"] == ["*.gguf"]
    assert c.post(f"/agent/weights/{job_id}/pause", headers=HEADERS).json()["status"] == "paused"
    assert c.post(f"/agent/weights/{job_id}/resume", headers=HEADERS).json()["status"] == "running"
    assert c.delete(f"/agent/weights/{job_id}", headers=HEADERS).json() == {"cancelled": True}
    assert c.delete(f"/agent/weights/{job_id}", headers=HEADERS).status_code == 404
    assert c.post("/agent/weights/dl-nope/pause", headers=HEADERS).status_code == 404

    path = c.get("/agent/weights/path", params={"repo": "acme/tiny", "file": "q4.gguf"}, headers=HEADERS)
    assert path.json() == {"path": None}
    assert c.get("/agent/weights/path", params={"repo": "acme/tiny", "file": "../x"}, headers=HEADERS).status_code == 400
    snap = world.weights._cache_dir / "models--acme--tiny" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "q4.gguf").write_bytes(b"GGUF")
    path = c.get("/agent/weights/path", params={"repo": "acme/tiny", "revision": "abc", "file": "q4.gguf"},
                 headers=HEADERS)
    assert path.json() == {"path": str(snap / "q4.gguf")}


@pytest.fixture
def weight_spawns(world, monkeypatch):
    spawned = []
    monkeypatch.setattr(world.weights, "_spawn", spawned.append)
    monkeypatch.setattr(world.weights, "_ensure_thread", lambda: None)
    return spawned


@pytest.mark.parametrize("mode", [None, False, True])
def test_weight_start_joins_paused_or_atomically_resumes(world, weight_spawns, mode):
    c = world.client
    body = {"repo": "acme/tiny", "revision": "v1", "patterns": ["*.gguf"]}
    first = c.post("/agent/weights", json=body, headers=HEADERS)
    assert first.status_code == 202
    did = first.json()["job_id"]
    assert c.post(f"/agent/weights/{did}/pause", headers=HEADERS).json()["status"] == "paused"
    options = {} if mode is None else {"resume_paused": mode}
    joined = c.post("/agent/weights", json={**body, **options}, headers=HEADERS)
    assert joined.status_code == 202
    assert joined.json()["job_id"] == did
    assert joined.json()["status"] == ("running" if mode else "paused")
    assert weight_spawns == ([did, did] if mode else [did])
    if mode:
        running = c.post("/agent/weights", json={**body, "resume_paused": True}, headers=HEADERS)
        assert running.json()["job_id"] == did and running.json()["status"] == "running"
        assert weight_spawns == [did, did]
        c.post(f"/agent/weights/{did}/pause", headers=HEADERS)
        assert c.get(f"/agent/weights/{did}", headers=HEADERS).json()["status"] == "paused"
        assert c.post("/agent/weights", json=body, headers=HEADERS).json()["status"] == "paused"
        assert weight_spawns == [did, did]


@pytest.mark.parametrize("option", [None, 0, 1, 1.5, "true", "false", [], {}])
def test_weight_start_requires_strict_boolean_after_token_gate(world, weight_spawns, option):
    c = world.client
    first = c.post("/agent/weights", json={"repo": "acme/tiny"}, headers=HEADERS).json()
    did = first["job_id"]
    world.weights.pause(did)
    before = world.weights.list()
    body = {"repo": "acme/tiny", "resume_paused": option}
    for headers in ({}, {"X-Derate-Token": "wrong"}):
        denied = c.post("/agent/weights", json=body, headers=headers)
        assert denied.status_code == 403
        assert world.weights.list() == before and weight_spawns == [did]
    invalid = c.post("/agent/weights", json=body, headers=HEADERS)
    assert invalid.status_code == 400
    assert invalid.json() == {"code": "invalid_resume_paused", "message": "resume_paused must be a boolean."}
    assert world.weights.list() == before and weight_spawns == [did]
    denied_resume = c.post("/agent/weights", json={"repo": "acme/tiny", "resume_paused": True})
    assert denied_resume.status_code == 403
    assert world.weights.list() == before and weight_spawns == [did]


def test_weight_start_failed_respawn_answers_error_not_running(world, weight_spawns, monkeypatch):
    c = world.client
    did = c.post("/agent/weights", json={"repo": "acme/tiny"}, headers=HEADERS).json()["job_id"]
    world.weights.pause(did)

    def denied(_did):
        raise OSError("cannot respawn worker")

    monkeypatch.setattr(world.weights, "_spawn", denied)
    response = c.post("/agent/weights", json={"repo": "acme/tiny", "resume_paused": True}, headers=HEADERS)
    assert response.status_code == 202
    assert response.json()["job_id"] == did and response.json()["status"] == "error"
    assert response.json()["error"] == "cannot respawn worker"
    assert c.get(f"/agent/weights/{did}", headers=HEADERS).json()["status"] == "error"
    assert weight_spawns == [did]


def test_port_routes(world, monkeypatch):
    c = world.client
    monkeypatch.setattr(workloads_api, "free_port", lambda start, count=1: start + 1)
    assert c.get("/agent/ports/free", params={"start": 18500}, headers=HEADERS).json() == {"port": 18501}

    def none(start, count=1):
        raise HostError("no 1 consecutive free ports in 18500..18699 on this node")

    monkeypatch.setattr(workloads_api, "free_port", none)
    r = c.get("/agent/ports/free", params={"start": 18500}, headers=HEADERS)
    assert r.status_code == 409 and r.json()["code"] == "no_free_port"
    assert c.get("/agent/ports/free", params={"start": 80}, headers=HEADERS).status_code == 422


def test_mutations_are_journalled_with_the_peer(tmp_path):
    seen: list[dict] = []

    class Sink:
        def event(self, source, payload):
            seen.append({"source": source, **payload})

    w = World(tmp_path)
    w.agent = NodeAgent(profile(), token=TOKEN, sink=Sink())
    app = create_agent_app(w.agent)
    app.include_router(workloads_api.router(w.agent, w.host, w.images, w.weights))
    client = TestClient(app, client=("10.0.0.11", 4000))
    try:
        client.post("/agent/workloads", json=vllm_start().to_dict(), headers=HEADERS)
        client.delete(f"/agent/workloads/{WID}", headers=HEADERS)
        kinds = [(e["type"], e["peer"]) for e in seen if e["source"] == "agent"]
        assert ("workload_started", "10.0.0.11") in kinds and ("workload_stopped", "10.0.0.11") in kinds
        assert not any("s3cret" in json.dumps(e) for e in seen)
    finally:
        w.close()
