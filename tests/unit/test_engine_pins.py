"""Engine release pinning: the catalog, the platform, the pin store, the
verify, the job.

Hermetic. Every agent is `tests/unit/fakes.py::FakeAgentClient` with the two
probes scripted; the flag catalogue is the one `tests/fixtures/engine_flags/
vllm.json` holds, read off the pinned image, with a flag removed where a
refusal is wanted.
"""

from __future__ import annotations

import dataclasses
import json
import threading
from pathlib import Path

import pytest

from backend.contracts import DeviceClass
from backend.models.Drate_infrince import catalog, images, pinjob
from backend.models.Drate_infrince.command import engine_module
from backend.models.Drate_infrince.engines import ENGINES, SUPPORTED
from backend.models.Drate_infrince.launcher import Launcher
from backend.models.Drate_infrince.pins import EnginePinStore, Pin
from backend.models.Drate_infrince.platform import APPLE_ISSUE, Platform, derive, platform_refusal
from backend.models.resolver import support
from tests import fixtures as fx
from tests.Drate_infrince_data.cases import platform_profile
from tests.unit.fakes import FakeAgentClient, FakeRegistry

FLAGS_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "engine_flags" / "vllm.json"
VLLM_AUDIO = "ghcr.io/pizzaman213/derate/vllm-audio:latest"
VLLM_GGUF_SM86 = "ghcr.io/pizzaman213/derate/vllm-gguf:latest"
NO_ENV: dict[str, str] = {}


@pytest.fixture(autouse=True)
def _no_probe_leaks(monkeypatch):
    for spec in ENGINES.values():
        monkeypatch.delenv(spec.default_image_env, raising=False)
    support.clear_probes()
    yield
    support.clear_probes()


# -- catalog ---------------------------------------------------------------------


def test_every_shipped_catalog_parses_and_names_todays_default_first():
    for engine, spec in ENGINES.items():
        rows, problems = catalog.load(engine)
        assert problems == [], (engine, problems)
        assert rows and rows[0].image == spec.default_image, engine
        assert all(r.shipped for r in rows)
    assert [r.id for r in catalog.load("vllm")[0]] == ["vllm-gguf-gb10", "vllm-gguf-sm86", "vllm-audio-latest", "upstream-nightly-f8d35134",
                                                  "upstream-latest", "upstream-v0.34.0"]
    assert [r.id for r in catalog.load("llamacpp")[0]] == ["ggml-server", "ggml-server-cuda"]


@pytest.mark.parametrize(
    "key,expected",
    [
        ("gb10", {"vllm": "vllm-gguf-gb10", "sglang": "scitrera-0.5.9-t5", "tts": "derate-tts-latest", "llamacpp": "ggml-server", "ds4": "derate-gb10"}),
        ("h100", {"vllm": "upstream-nightly-f8d35134", "sglang": None, "tts": None, "llamacpp": "ggml-server", "ds4": None}),
        ("rtx4090", {"vllm": "upstream-nightly-f8d35134", "sglang": None, "tts": None, "llamacpp": "ggml-server", "ds4": None}),
        ("orin", {"vllm": None, "sglang": None, "tts": None, "llamacpp": "ggml-server", "ds4": None}),
        ("pi", {"vllm": None, "sglang": None, "tts": None, "llamacpp": "ggml-server", "ds4": None}),
        ("x86cpu", {"vllm": None, "sglang": None, "tts": None, "llamacpp": "ggml-server", "ds4": None}),
    ],
)
def test_select_over_the_platform_fixtures(key, expected):
    profile, _ = platform_profile(key)
    platform = derive(profile)
    assert isinstance(platform, Platform), platform
    got = {e: (r.id if (r := catalog.select(e, platform)) else None) for e in SUPPORTED}
    assert got == expected


def test_a_platform_no_row_covers_is_refused_naming_it():
    orin, _ = platform_profile("orin")
    reason = platform_refusal("vllm", orin, env=NO_ENV)
    assert reason is not None
    assert "orin-01 (linux/arm64/cuda/8.7)" in reason and "engines/vllm/releases.json" in reason
    # The sentence is pinned by the harness, so it must not carry this
    # machine's data directory.
    assert "/home/" not in reason and "/data" not in reason
    gb10, _ = platform_profile("gb10")
    assert platform_refusal("vllm", gb10, env=NO_ENV) is None


def test_derive_names_each_way_a_node_cannot_be_placed_on():
    apple, _ = platform_profile("apple")
    assert APPLE_ISSUE in derive(apple)
    assert derive(apple) == platform_refusal("llamacpp", apple, env=NO_ENV)
    unknown, _ = platform_profile("unknown")
    assert derive(unknown) == "mystery-01 runs an agent that does not report its architecture; update it"
    looked = dataclasses.replace(unknown, arch="arm64")
    assert looked.device_class is DeviceClass.UNKNOWN
    assert derive(looked) == "mystery-01 could not be identified (no nvidia-smi); see registry/probe.py"
    no_cc = dataclasses.replace(fx.SPARK_01, compute_capability="")
    assert "compute_capability" in derive(no_cc)
    pi, _ = platform_profile("pi")
    assert derive(pi).key == "linux/arm64/cpu/-"
    assert derive(fx.SPARK_01).key == "linux/arm64/cuda/12.1"
    assert derive(fx.WS_3090).key == "linux/amd64/cuda/8.6"


def test_operator_rows_merge_after_the_shipped_ones_and_a_bad_file_is_one_problem(tmp_path):
    folder = tmp_path / "engines" / "vllm"
    folder.mkdir(parents=True)
    path = folder / "releases.json"
    path.write_text("{not json")
    rows, problems = catalog.load("vllm", root=tmp_path)
    assert [r.id for r in rows] == ["vllm-gguf-gb10", "vllm-gguf-sm86", "vllm-audio-latest", "upstream-nightly-f8d35134",
                                                  "upstream-latest", "upstream-v0.34.0"]
    assert len(problems) == 1 and str(path) in problems[0] and "not JSON" in problems[0]

    path.write_text(json.dumps({"engine": "vllm", "rows": [
        {"id": "orin-build", "image": "example/vllm-orin:1",
         "platform": {"os": "linux", "arch": "arm64", "accel": "cuda", "cc_min": 8.7, "cc_max": 8.7}, "note": "mine"},
    ]}))
    rows, problems = catalog.load("vllm", root=tmp_path)
    assert problems == [] and [r.id for r in rows][-1] == "orin-build" and rows[-1].shipped is False
    orin, _ = platform_profile("orin")
    assert catalog.select("vllm", derive(orin), rows=rows).id == "orin-build"

    # One bad row sinks the file, never half of it; the reason names the row.
    path.write_text(json.dumps({"engine": "vllm", "rows": [
        {"id": "ok", "image": "example/a:1", "platform": {"arch": None, "accel": "cpu", "cc_min": None, "cc_max": None}},
        {"id": "bad", "image": "example/b:1", "platform": {"arch": "mips", "accel": "cuda", "cc_min": 1, "cc_max": 2}},
    ]}))
    rows, problems = catalog.load("vllm", root=tmp_path)
    assert len(rows) == 6 and len(problems) == 1 and "rows[1]" in problems[0] and "platform.arch" in problems[0]

    path.write_text(json.dumps({"engine": "vllm", "rows": [
        {"id": "upstream-latest", "image": "example/dup:1", "platform": {"arch": None, "accel": "cpu", "cc_min": None, "cc_max": None}},
    ]}))
    _, problems = catalog.load("vllm", root=tmp_path)
    assert problems == ["vllm: release row id 'upstream-latest' appears more than once"]


def test_the_row_grammar_refuses_what_a_launch_could_not_run():
    base = {"id": "x", "image": "example/x:1", "platform": {"arch": None, "accel": "cpu", "cc_min": None, "cc_max": None}}
    for bad, why in (
        ({**base, "image": "not an image ref!"}, "image"),
        ({**base, "platform": {**base["platform"], "accel": "metal"}}, "accel"),
        ({**base, "platform": {**base["platform"], "cc_min": 2.0}}, "cpu"),
        ({**base, "platform": {"arch": "arm64", "accel": "cuda", "cc_min": 9.0, "cc_max": 8.0}}, "above"),
        ({**base, "extra": 1}, "unknown key"),
        ({**base, "id": "a/b"}, '"id"'),
    ):
        with pytest.raises(ValueError, match=why):
            catalog.parse({"engine": "vllm", "rows": [bad]}, "vllm")
    with pytest.raises(ValueError, match="engine"):
        catalog.parse({"engine": "sglang", "rows": []}, "vllm")


# -- images ------------------------------------------------------------------------


def _store(tmp_path: Path) -> EnginePinStore:
    return EnginePinStore(tmp_path / "engines.json")


def _pin(row_id: str = "vllm-audio-latest", image: str = VLLM_AUDIO, *, platforms=("linux/arm64/cuda/12.1",),
         version: str = "0.28.1") -> Pin:
    return Pin(id=row_id, image=image, digest="sha256:abc", engine_version=version,
               platforms=tuple(platforms), verified_at="2026-12-04T00:00:00+00:00")


def test_image_source_ranks_env_over_pin_over_catalog_over_default(tmp_path):
    spec = ENGINES["vllm"]
    pins = _store(tmp_path)
    gb10 = derive(fx.SPARK_01)
    assert images.image_source(spec, gb10, pins=pins, env=NO_ENV).source == "catalog"
    pins.set_current("vllm", _pin(image="example/pinned:1"))
    pinned = images.image_source(spec, gb10, pins=pins, env=NO_ENV)
    assert (pinned.image, pinned.source, pinned.row_id) == ("example/pinned:1", "pin", "vllm-audio-latest")
    env = images.image_source(spec, gb10, pins=pins, env={"DERATE_VLLM_IMAGE": "example/env:1"})
    assert (env.image, env.source) == ("example/env:1", "env")
    # The pin was verified on the Spark's platform, not the 3090's: the 3090
    # keeps its catalog row.
    rtx = images.image_source(spec, derive(fx.WS_3090), pins=pins, env=NO_ENV)
    assert (rtx.source, rtx.image) == ("catalog", VLLM_GGUF_SM86)
    # No profile at all: the engine's default, never a pin or a row.
    assert images.image_source(spec, None, pins=pins, env=NO_ENV).source == "default"
    orin, _ = platform_profile("orin")
    assert images.image_source(spec, derive(orin), pins=pins, env=NO_ENV) is None
    # The arch-only rule the callers without a profile use agrees.
    assert images.image_for(spec, "arm64", NO_ENV, pins=pins) == "example/pinned:1"
    # An x86 machine with no compute capability on record matches the first
    # x86 row, derate's sm86 build: its base is upstream vLLM unchanged, so
    # only a GGUF depends on the card being the one the plugin was built for.
    assert images.image_for(spec, "amd64", NO_ENV, pins=pins) == VLLM_GGUF_SM86
    assert images.image_for(spec, "", NO_ENV) == spec.default_image


# -- the pin store -------------------------------------------------------------------


def test_pin_store_round_trips_and_moves_current_to_previous(tmp_path):
    pins = _store(tmp_path)
    assert pins.load() == {} and pins.problems == [] and pins.engine_version_for("vllm") == "unpinned"
    first = _pin(version="0.28.1")
    pins.set_current("vllm", first)
    assert pins.get("vllm") == (first, None)
    assert pins.engine_version_for("vllm") == "0.28.1"
    second = _pin("upstream-latest", "vllm/vllm-openai:latest", platforms=("linux/amd64/cuda/8.6",), version="0.34.0")
    pins.set_current("vllm", second)
    assert pins.get("vllm") == (second, first)
    assert EnginePinStore(pins.path).get("vllm") == (second, first)  # a fresh reader sees the file
    assert oct(pins.path.stat().st_mode & 0o777) == "0o600"
    on_disk = json.loads(pins.path.read_text())
    assert on_disk["version"] == 1 and on_disk["engines"]["vllm"]["current"]["id"] == "upstream-latest"
    assert on_disk["engines"]["vllm"]["previous"]["platforms"] == ["linux/arm64/cuda/12.1"]
    # A file from before `image_id` was recorded reads back as unknown, which
    # the launcher treats as "nothing to hold the node to" rather than a refusal.
    del on_disk["engines"]["vllm"]["current"]["image_id"]
    pins.path.write_text(json.dumps(on_disk))
    assert EnginePinStore(pins.path).get("vllm")[0].image_id is None


def test_a_corrupt_pin_file_is_no_pins_and_one_problem(tmp_path):
    pins = _store(tmp_path)
    pins.path.write_text("{\"version\": 1, \"engines\": {\"vllm\": {\"current\": {\"id\": 3}}}}")
    assert pins.load() == {}
    assert len(pins.problems) == 1 and "pin." in pins.problems[0] and "unpinned" in pins.problems[0]
    assert pins.engine_version_for("vllm") == "unpinned"
    pins.set_current("sglang", _pin("scitrera-0.5.9-t5", "scitrera/x:1"))
    assert pins.problems == [] and pins.get("sglang")[0].id == "scitrera-0.5.9-t5"


def test_two_threads_pinning_two_engines_keep_both(tmp_path):
    pins = _store(tmp_path)
    go = threading.Event()

    def write(engine: str, n: int) -> None:
        go.wait()
        for i in range(n):
            pins.set_current(engine, _pin(f"{engine}-{i}", f"example/{engine}:{i}", version=str(i)))

    threads = [threading.Thread(target=write, args=(e, 25)) for e in ("vllm", "sglang", "tts", "llamacpp")]
    for t in threads:
        t.start()
    go.set()
    for t in threads:
        t.join()
    on_disk = EnginePinStore(pins.path).load()
    assert set(on_disk) == {"vllm", "sglang", "tts", "llamacpp"}
    for engine, (current, previous) in on_disk.items():
        assert current.id == f"{engine}-24" and previous.id == f"{engine}-23"


# -- verify_image --------------------------------------------------------------------


def _image_probe_line(version: str = "0.28.1", architectures=("LlamaForCausalLM", "Qwen2ForCausalLM")) -> str:
    return "derate-imageprobe:" + json.dumps({
        "version": version, "architectures": list(architectures), "speculators": ["EagleLlamaForCausalLM"],
        "removed": {}, "out_of_tree": {},
    })


def _flag_probe_line(*, drop: tuple[str, ...] = ()) -> str:
    payload = json.loads(FLAGS_FIXTURE.read_text())
    payload["flags"] = [f for f in payload["flags"] if not set(f["names"]) & set(drop)]
    return "derate-flagprobe:" + json.dumps(payload)


def _probe(stdout: str, stderr: str = "", code: int = 0):
    return 200, {"returncode": code, "stdout": stdout, "stderr": stderr}


def _agent(*profiles) -> tuple[FakeRegistry, FakeAgentClient]:
    registry = FakeRegistry(*(profiles or (fx.SPARK_01,)))
    return registry, FakeAgentClient(registry)


def test_verify_image_passes_a_vllm_image_whose_parser_has_every_rendered_flag():
    registry, agent = _agent()
    agent.script["POST spark-01 /agent/images/probe"] = [_probe(_image_probe_line()), _probe(_flag_probe_line())]
    node = agent.refs(["spark-01"])[0]
    got = pinjob.verify_image("vllm", VLLM_AUDIO, node=node, client=agent)
    assert isinstance(got, pinjob.Verified), got
    assert got.engine_version == "0.28.1" and got.architectures == 2
    assert got.flags_checked == len(set(engine_module("vllm").RENDERED_FLAGS)) >= 25
    assert got.image_id == "sha256:img"
    # The resolver's view of what vllm loads follows the probe.
    assert "Qwen2ForCausalLM" in support.architectures_for("vllm")
    probes = agent.of("POST", "/agent/images/probe")
    assert probes[0][3]["gpus"] is False and probes[1][3]["gpus"] is True  # the flag probe needs a device


def test_verify_image_refuses_an_image_missing_a_flag_this_build_renders():
    _, agent = _agent()
    agent.script["POST spark-01 /agent/images/probe"] = [
        _probe(_image_probe_line("0.6.0")), _probe(_flag_probe_line(drop=("--kv-cache-memory-bytes",))),
    ]
    node = agent.refs(["spark-01"])[0]
    got = pinjob.verify_image("vllm", "vllm/vllm-openai:v0.6.0", node=node, client=agent)
    assert isinstance(got, str) and "has no flag --kv-cache-memory-bytes" in got
    # The sentence cites the parser it read, which is the image's own.
    assert got.startswith("vllm 0.28.1rc1")


def test_verify_image_reads_llama_servers_version_through_the_entrypoint_probe():
    _, agent = _agent()
    agent.script["POST spark-01 /agent/images/probe"] = _probe("", "version: 7392 (abc1234)\nbuilt with gcc\n")
    node = agent.refs(["spark-01"])[0]
    got = pinjob.verify_image("llamacpp", "ghcr.io/ggml-org/llama.cpp:server", node=node, client=agent)
    assert isinstance(got, pinjob.Verified) and got.engine_version == "7392"
    assert got.architectures == 0 and got.flags_checked == 0
    body = agent.of("POST", "/agent/images/probe")[0][3]
    assert body["entrypoint"] == "llama-server" and body["args"] == ["--version"] and "script" not in body


def test_verify_image_names_the_ways_an_image_cannot_be_proved():
    _, agent = _agent()
    node = agent.refs(["spark-01"])[0]
    agent.script["GET spark-01 /agent/images"] = (200, {"x/y:1": {"present": False, "image_id": None, "digest": None}})
    assert "not on spark-01" in pinjob.verify_image("vllm", "x/y:1", node=node, client=agent)
    agent.script["GET spark-01 /agent/images"] = (404, "no such route")
    assert "update it first" in pinjob.verify_image("vllm", "x/y:1", node=node, client=agent)
    del agent.script["GET spark-01 /agent/images"]
    agent.script["POST spark-01 /agent/images/probe"] = _probe("", "ImportError: no vllm", code=1)
    said = pinjob.verify_image("vllm", VLLM_AUDIO, node=node, client=agent)
    assert "exited 1" in said and "ImportError" in said
    agent.script["POST spark-01 /agent/images/probe"] = _probe("hello\n")
    assert "derate-imageprobe:" in pinjob.verify_image("vllm", VLLM_AUDIO, node=node, client=agent)
    assert "unknown runtime" in pinjob.verify_image("nope", VLLM_AUDIO, node=node, client=agent)


# -- the job ---------------------------------------------------------------------------


def _jobs(tmp_path: Path, *profiles, registry=None, agent=None) -> tuple[pinjob.PinJobs, FakeAgentClient]:
    if registry is None:
        registry, agent = _agent(*profiles)
    jobs = pinjob.PinJobs(registry=registry, client=agent, pins=_store(tmp_path), spawn=False, sleep=lambda s: None)
    return jobs, agent


def _script_good_verify(agent: FakeAgentClient, node_id: str = "spark-01", version: str = "0.28.1") -> None:
    agent.script[f"POST {node_id} /agent/images/probe"] = [_probe(_image_probe_line(version)), _probe(_flag_probe_line())]


def test_a_pin_job_pulls_everywhere_verifies_once_per_platform_and_writes_the_pin(tmp_path):
    jobs, agent = _jobs(tmp_path, fx.SPARK_01, fx.SPARK_02, fx.WS_3090)
    _script_good_verify(agent)
    job = jobs.start("vllm", "vllm-audio-latest")
    assert job.as_dict()["state"] == "done", job.as_dict()
    per_node = job.as_dict()["per_node"]
    assert per_node["spark-01"]["state"] == "done" and per_node["spark-02"]["state"] == "done"
    assert per_node["ws-3090"] == {"state": "skipped", "layers_done": None, "layers_total": None,
                                   "error": "vllm-audio-latest is not built for linux/amd64/cuda/8.6"}
    assert sorted(c[1] for c in agent.of("POST", "/agent/images/pull$")) == ["spark-01", "spark-02"]
    assert [c[1] for c in agent.of("POST", "/agent/images/probe")] == ["spark-01", "spark-01"]
    assert sorted(c[1] for c in agent.of("POST", "/agent/images/prune-cache")) == ["spark-01", "spark-02"]
    assert agent.of("POST", "/agent/images/prune-cache")[0][3] == {"engine": "vllm", "keep_versions": ["0.28.1"]}
    current, previous = jobs.pins.get("vllm")
    assert previous is None and current.id == "vllm-audio-latest" and current.engine_version == "0.28.1"
    assert current.platforms == ("linux/arm64/cuda/12.1",)
    assert current.digest is None and current.image == VLLM_AUDIO
    assert current.image_id == "sha256:img"  # what prepare_node holds every node's copy to
    assert jobs.pins.engine_version_for("vllm") == "0.28.1"
    assert per_node["spark-01"]["prune"] == {"removed": [], "failed": {}}
    assert jobs.current("vllm") is job


def test_a_failing_verify_leaves_the_pin_file_unwritten(tmp_path):
    jobs, agent = _jobs(tmp_path)
    agent.script["POST spark-01 /agent/images/probe"] = [
        _probe(_image_probe_line("0.6.0")), _probe(_flag_probe_line(drop=("--kv-cache-memory-bytes",))),
    ]
    job = jobs.start("vllm", "vllm-audio-latest")
    said = job.as_dict()
    assert said["state"] == "failed" and "--kv-cache-memory-bytes" in said["error"]
    assert said["per_node"]["spark-01"]["state"] == "error"
    assert not jobs.pins.path.exists()
    assert agent.of("POST", "/agent/images/prune-cache") == []


def test_a_pull_the_registry_refuses_falls_back_to_the_copy_the_node_holds(tmp_path):
    jobs, agent = _jobs(tmp_path)
    agent.script["GET spark-01 /agent/images/pull/pj-1"] = (200, {"state": "error", "layers_total": None,
                                                                   "layers_done": None, "error": "denied"})
    _script_good_verify(agent)
    job = jobs.start("vllm", "vllm-audio-latest")
    assert job.as_dict()["state"] == "done"
    assert jobs.pins.get("vllm")[0].id == "vllm-audio-latest"
    # ...but not when the node does not have it either.
    jobs2, agent2 = _jobs(tmp_path / "two")
    agent2.script["GET spark-01 /agent/images/pull/pj-1"] = (200, {"state": "error", "error": "manifest unknown"})
    agent2.script["GET spark-01 /agent/images"] = (200, {VLLM_AUDIO: {"present": False, "image_id": None, "digest": None}})
    job2 = jobs2.start("vllm", "vllm-audio-latest")
    assert job2.as_dict()["state"] == "failed" and "manifest unknown" in job2.as_dict()["error"]


def test_a_row_no_healthy_node_is_built_for_fails_before_any_pull(tmp_path):
    jobs, agent = _jobs(tmp_path)
    job = jobs.start("vllm", "upstream-latest")
    assert job.as_dict()["state"] == "failed" and "matches none of the healthy nodes" in job.as_dict()["error"]
    assert agent.of("POST", "/agent/images/pull$") == []
    with pytest.raises(LookupError, match="no release row"):
        jobs.start("vllm", "nope")
    with pytest.raises(ValueError, match="unknown runtime"):
        jobs.start("nope", "x")


def test_one_job_per_engine_at_a_time_and_rollback_is_the_previous_row_verified_again(tmp_path):
    jobs, agent = _jobs(tmp_path, fx.SPARK_01, fx.WS_3090)
    with pytest.raises(LookupError, match="no previous pin"):
        jobs.rollback("vllm")
    _script_good_verify(agent, "spark-01", "0.28.1")
    _script_good_verify(agent, "ws-3090", "0.34.0")
    assert jobs.start("vllm", "vllm-audio-latest").as_dict()["state"] == "done"
    assert jobs.start("vllm", "upstream-latest").as_dict()["state"] == "done"
    current, previous = jobs.pins.get("vllm")
    assert (current.id, previous.id) == ("upstream-latest", "vllm-audio-latest")
    assert (current.engine_version, previous.engine_version) == ("0.34.0", "0.28.1")
    assert agent.of("POST", "/agent/images/prune-cache")[-1][3]["keep_versions"] == ["0.34.0", "0.28.1"]
    _script_good_verify(agent, "spark-01", "0.28.1")  # the fake's scripted answers were consumed
    rolled = jobs.rollback("vllm")
    assert rolled.as_dict()["state"] == "done" and rolled.as_dict()["row_id"] == "vllm-audio-latest"
    current, previous = jobs.pins.get("vllm")
    assert (current.id, previous.id) == ("vllm-audio-latest", "upstream-latest")
    # A job still running holds the engine's slot.
    stuck = pinjob.PinJob("vllm", catalog.row("vllm", "upstream-latest"), registry=jobs.registry,
                          client=agent, pins=jobs.pins)
    jobs._jobs["vllm"] = stuck
    with pytest.raises(pinjob.PinBusy):
        jobs.start("vllm", "vllm-audio-latest")
    assert jobs.start("sglang", "scitrera-0.5.9-t5").as_dict()["state"] in ("done", "failed")  # another engine is free


# -- the launcher reads the store ---------------------------------------------------


def test_the_launcher_records_the_pinned_version_and_image(tmp_path):
    registry, agent = _agent(fx.SPARK_01)
    pins = _store(tmp_path)
    launcher = Launcher(registry, agent=agent, pins=pins)
    assert launcher.version() is None and launcher.engine_version("vllm") == "unpinned"
    assert launcher.image_for("vllm", ["spark-01"]) == ENGINES["vllm"].default_image
    pins.set_current("vllm", _pin(image="example/pinned:1", version="0.29.0"))
    assert launcher.version() == "0.29.0" and launcher.engine_version("vllm") == "0.29.0"
    assert launcher.image_for("vllm", ["spark-01"]) == "example/pinned:1"
    assert launcher.image_for("sglang", ["spark-01"]) == ENGINES["sglang"].default_image
    start = launcher.preview(fx.single_node_plan("spark-01"), fx.LLAMA_3_3_70B, "vllm", 4096, 1)[0]
    assert start.image == "example/pinned:1" and start.engine_version == "0.29.0"
    assert any(v.endswith("/vllm/0.29.0/" + v.rsplit("/", 1)[1]) for k, v in start.env if k == "VLLM_CACHE_ROOT")
