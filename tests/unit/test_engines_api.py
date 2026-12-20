"""`/api/engines*` over HTTP: the listing, the pin, the rollback, the verify.

The gateway is the real one (`create_app`, signed in by conftest); the node
agents are `tests/unit/fakes.py::FakeAgentClient`, scripted the way
`test_engine_pins.py` scripts them; the pin store is a file under tmp_path.
``spawn=False`` runs each pin job to completion inside the request, so a 202
here carries the finished job -- the thread is `PinJob.start`'s and is not
what these routes are about.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend.models.Drate_infrince import catalog, pinjob
from backend.models.Drate_infrince.engines import ENGINES
from backend.models.Drate_infrince.pins import EnginePinStore
from backend.models.resolver import support
from backend.serving.gateway.app import create_app
from backend.serving.gateway.deps import GatewayDeps
from tests import fixtures as fx
from tests.unit.fakes import FakeAgentClient, FakeRegistry
from tests.unit.test_engine_pins import VLLM_AUDIO, _flag_probe_line, _image_probe_line, _probe


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ("DERATE_VLLM_IMAGE", "DERATE_SGLANG_IMAGE", "DERATE_TTS_IMAGE", "DERATE_LLAMACPP_IMAGE",
                "DERATE_DS4_IMAGE"):
        monkeypatch.delenv(var, raising=False)
    support.clear_probes()
    yield
    support.clear_probes()


class _World:
    def __init__(self, tmp_path, *profiles):
        self.registry = FakeRegistry(*(profiles or (fx.SPARK_01, fx.SPARK_02, fx.WS_3090)))
        self.agent = FakeAgentClient(self.registry)
        self.pins = EnginePinStore(tmp_path / "engines.json")
        self.jobs = pinjob.PinJobs(registry=self.registry, client=self.agent, pins=self.pins,
                                   local_node_id="spark-01", spawn=False, sleep=lambda s: None)
        self.app = create_app(GatewayDeps(registry=self.registry, engines=self.jobs))
        self.client = TestClient(self.app)

    def good_verify(self, node_id: str = "spark-01", version: str = "0.28.1") -> None:
        self.agent.script[f"POST {node_id} /agent/images/probe"] = [
            _probe(_image_probe_line(version)), _probe(_flag_probe_line()),
        ]


@pytest.fixture
def world(tmp_path):
    return _World(tmp_path)


def test_the_listing_has_the_contracts_shape(world):
    body = world.client.get("/api/engines").json()
    assert [e["name"] for e in body["engines"]] == ["vllm", "sglang", "tts", "llamacpp", "ds4"]
    vllm = body["engines"][0]
    assert set(vllm) == {"name", "pinned", "previous", "rows", "job", "problems", "deployments"}
    assert vllm["pinned"] is None and vllm["previous"] is None and vllm["job"] is None
    assert [r["id"] for r in vllm["rows"]] == ["vllm-gguf-gb10", "vllm-gguf-sm86", "vllm-audio-latest",
                                                  "upstream-nightly-f8d35134", "upstream-latest", "upstream-v0.34.0"]
    row = vllm["rows"][0]
    assert row["image"] == ENGINES["vllm"].default_image and row["note"]
    assert row["platform"] == {"os": "linux", "arch": "arm64", "accel": "cuda", "cc_min": 12.1, "cc_max": 12.1}
    # The fake agent says every ref is present on every node, once per node.
    assert row["present_on"] == ["spark-01", "spark-02", "ws-3090"]
    every_image = sorted({r.image for eng in ("vllm", "sglang", "tts", "llamacpp", "ds4") for r in catalog.load(eng)[0]})
    asked = world.agent.of("GET", "/agent/images$")
    assert [c[1] for c in asked] == ["spark-01", "spark-02", "ws-3090"]  # one GET per node, every image at once
    assert all(c[3]["refs"] == ",".join(every_image) for c in asked)
    assert body["nodes"] == [
        {"node_id": "spark-01", "platform": "linux/arm64/cuda/12.1", "refusal": None},
        {"node_id": "spark-02", "platform": "linux/arm64/cuda/12.1", "refusal": None},
        {"node_id": "ws-3090", "platform": "linux/amd64/cuda/8.6", "refusal": None},
    ]
    # sglang and tts have no image for the 3090: said per engine, naming it.
    sglang = body["engines"][1]
    assert sglang["problems"] == ["ws-3090 (linux/amd64/cuda/8.6): no release row covers it and nothing is pinned for it"]
    assert vllm["problems"] == []
    # The stub manager's live deployments, with no handle to say a version.
    assert vllm["deployments"] and all(d["engine_version"] is None for d in vllm["deployments"])
    assert body["engines"][1]["deployments"] == []


def test_presence_is_one_fan_out_per_minute_not_per_poll(world):
    world.client.get("/api/engines")
    world.client.get("/api/engines")
    world.client.get("/api/engines")
    assert len(world.agent.of("GET", "/agent/images$")) == 3  # three nodes, asked once


def test_the_listing_answers_with_no_registry_to_ask(tmp_path):
    class Dead:
        def healthy_nodes(self):
            raise RuntimeError("registry is down")

        def list_nodes(self):
            return []

        def get_node(self, node_id):
            return None

    pins = EnginePinStore(tmp_path / "engines.json")
    jobs = pinjob.PinJobs(registry=Dead(), client=FakeAgentClient(FakeRegistry()), pins=pins, spawn=False)
    app = create_app(GatewayDeps(engines=jobs))
    body = TestClient(app).get("/api/engines").json()
    assert body["nodes"] == []
    assert body["engines"][0]["rows"][0]["present_on"] == []
    assert body["engines"][0]["pinned"] is None


def test_an_operator_file_that_does_not_parse_is_a_problem_line_not_a_500(world, tmp_path, monkeypatch):
    monkeypatch.setenv("DERATE_DATA_DIR", str(tmp_path / "data"))
    bad = tmp_path / "data" / "engines" / "vllm" / "releases.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("{nope")
    res = world.client.get("/api/engines")
    assert res.status_code == 200
    vllm = res.json()["engines"][0]
    assert len(vllm["problems"]) == 1 and "not JSON" in vllm["problems"][0]
    assert [r["id"] for r in vllm["rows"]] == ["vllm-gguf-gb10", "vllm-gguf-sm86", "vllm-audio-latest",
                                                  "upstream-nightly-f8d35134", "upstream-latest", "upstream-v0.34.0"]


def test_pin_refuses_an_unknown_engine_or_row_and_a_missing_id(world):
    assert world.client.post("/api/engines/nope/pin", json={"id": "x"}).json()["error"]["code"] == "engine_not_found"
    res = world.client.post("/api/engines/vllm/pin", json={"id": "nope"})
    assert res.status_code == 404 and res.json()["error"]["code"] == "release_not_found"
    assert "vllm-audio-latest" in res.json()["error"]["message"]
    assert world.client.post("/api/engines/vllm/pin", json={}).status_code == 400
    assert world.client.get("/api/engines/nope/job").status_code == 404
    assert world.client.get("/api/engines/vllm/job").json() == {"job": None}
    assert not world.pins.path.exists()


def test_a_pin_is_written_only_after_the_image_verified(world):
    world.good_verify()
    res = world.client.post("/api/engines/vllm/pin", json={"id": "vllm-audio-latest"})
    assert res.status_code == 202, res.text
    job = res.json()["job"]
    assert job["state"] == "done" and job["row_id"] == "vllm-audio-latest" and job["error"] is None
    assert job["per_node"]["ws-3090"]["state"] == "skipped"
    assert set(job) == {"state", "step", "row_id", "per_node", "error", "started_at", "finished_at"}
    on_disk = json.loads(world.pins.path.read_text())
    assert on_disk["engines"]["vllm"]["current"]["engine_version"] == "0.28.1"
    listing = world.client.get("/api/engines").json()["engines"][0]
    assert listing["pinned"]["id"] == "vllm-audio-latest" and listing["previous"] is None
    assert listing["pinned"]["platforms"] == ["linux/arm64/cuda/12.1"]
    assert listing["job"]["state"] == "done"
    assert world.client.get("/api/engines/vllm/job").json()["job"]["state"] == "done"


def test_a_failing_verify_leaves_the_file_unchanged_and_the_job_says_why(world):
    world.agent.script["POST spark-01 /agent/images/probe"] = [
        _probe(_image_probe_line("0.6.0")), _probe(_flag_probe_line(drop=("--kv-cache-memory-bytes",))),
    ]
    res = world.client.post("/api/engines/vllm/pin", json={"id": "vllm-audio-latest"})
    assert res.status_code == 202
    assert res.json()["job"]["state"] == "failed" and "--kv-cache-memory-bytes" in res.json()["job"]["error"]
    assert not world.pins.path.exists()
    assert world.client.get("/api/engines").json()["engines"][0]["pinned"] is None


def test_a_second_pin_while_one_runs_is_409(world):
    stuck = pinjob.PinJob("vllm", catalog.row("vllm", "upstream-latest"), registry=world.registry,
                          client=world.agent, pins=world.pins)
    world.jobs._jobs["vllm"] = stuck  # a job that has not finished holds the slot
    res = world.client.post("/api/engines/vllm/pin", json={"id": "vllm-audio-latest"})
    assert res.status_code == 409 and res.json()["error"]["code"] == "pin_in_progress"
    assert world.client.post("/api/engines/vllm/rollback").status_code == 409


def test_rollback_needs_a_previous_pin_and_then_swaps_them(world):
    res = world.client.post("/api/engines/vllm/rollback")
    assert res.status_code == 409 and res.json()["error"]["code"] == "nothing_to_roll_back"
    world.good_verify("spark-01", "0.28.1")
    world.good_verify("ws-3090", "0.34.0")
    assert world.client.post("/api/engines/vllm/pin", json={"id": "vllm-audio-latest"}).json()["job"]["state"] == "done"
    assert world.client.post("/api/engines/vllm/pin", json={"id": "upstream-latest"}).json()["job"]["state"] == "done"
    before = world.client.get("/api/engines").json()["engines"][0]
    assert (before["pinned"]["id"], before["previous"]["id"]) == ("upstream-latest", "vllm-audio-latest")
    world.good_verify("spark-01", "0.28.1")
    res = world.client.post("/api/engines/vllm/rollback")
    assert res.status_code == 202 and res.json()["job"]["state"] == "done"
    after = world.client.get("/api/engines").json()["engines"][0]
    assert (after["pinned"]["id"], after["previous"]["id"]) == ("vllm-audio-latest", "upstream-latest")
    assert after["pinned"]["engine_version"] == "0.28.1"


def test_verify_is_the_pre_pin_check_and_answers_either_way(world):
    world.good_verify()
    res = world.client.post("/api/engines/vllm/verify", json={"image": VLLM_AUDIO})
    assert res.status_code == 200, res.text
    verified = res.json()["verified"]
    assert verified["engine_version"] == "0.28.1" and verified["flags_checked"] >= 25
    assert verified["architectures"] == 2 and verified["image_id"] == "sha256:img"
    world.agent.script["POST spark-01 /agent/images/probe"] = [
        _probe(_image_probe_line("0.6.0")), _probe(_flag_probe_line(drop=("--kv-cache-memory-bytes",))),
    ]
    res = world.client.post("/api/engines/vllm/verify", json={"image": "vllm/vllm-openai:v0.6.0"})
    assert res.status_code == 200 and "--kv-cache-memory-bytes" in res.json()["refusal"]
    assert not world.pins.path.exists()  # verify never writes
    assert world.client.post("/api/engines/vllm/verify", json={"image": "not a ref!"}).status_code == 400
    assert world.client.post("/api/engines/vllm/verify", json={"image": VLLM_AUDIO, "node": 3}).status_code == 400
    # `node` picks whose agent runs it.
    world.good_verify("spark-02")
    res = world.client.post("/api/engines/vllm/verify", json={"image": VLLM_AUDIO, "node": "spark-02"})
    assert res.status_code == 200 and "verified" in res.json()
    assert world.agent.of("POST", "/agent/images/probe")[-1][1] == "spark-02"


def test_deployment_rows_carry_engine_version(world):
    rows = world.client.get("/api/deployments").json()
    assert rows and all("engine_version" in r for r in rows)
    one = world.client.get(f"/api/deployments/{rows[0]['deployment_id']}").json()
    assert "engine_version" in one
