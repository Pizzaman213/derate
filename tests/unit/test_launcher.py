"""The coordinator's launcher, against scripted node agents.

``tests/unit/fakes.py::FakeAgentClient`` answers the agent verbs the launcher
calls (images, pull jobs, weights jobs, free ports, workloads, logs) from a
dict of canned responses per node and records every call. Nothing here opens
a socket; the renderer is the real ``command.render``, so the body that
reaches a node is the body a node would get.
"""

from __future__ import annotations

import dataclasses
import re
import threading
import time

import httpx
import pytest

from backend.models.Drate_infrince import command as cmd
from backend.models.Drate_infrince.agentclient import AgentClient, AgentError, NodeRef, fan_out
from backend.models.Drate_infrince.cluster import placement_refusal
from backend.models.Drate_infrince.launcher import (
    BASE_PORT,
    LaunchError,
    Launcher,
    default_served_name,
    is_oom,
)
from backend.models.Drate_infrince.agentclient import OLD_BUILD
from backend.models.Drate_infrince.prepare import container_path, weights_request
from tests import fixtures as fx
from tests.unit.fakes import GGUF_HOST_PATH, FakeAgentClient, FakeRegistry

IMAGE = "ghcr.io/pizzaman213/derate/vllm-gguf:latest"  # the GB10 catalog row a Spark gets
GGUF = "Qwen/Qwen2.5-0.5B-Instruct-GGUF/qwen2.5-0.5b-instruct-q4_k_m.gguf"
NOT_FOUND = {"detail": "Not Found"}  # FastAPI's own 404: a build without the verb


class _Clock:
    """A clock that only moves when the launcher sleeps, so polls cost nothing."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _launcher(*profiles, **kw):
    registry = FakeRegistry(*profiles)
    agent = FakeAgentClient(registry)
    clock = _Clock()
    kw.setdefault("clock", clock)
    kw.setdefault("sleep", clock.sleep)
    return Launcher(registry, agent=agent, **kw), agent


def _launch(launcher, plan, **kw):
    kw.setdefault("served_name", "llama")
    kw.setdefault("runtime_api_key", "derate-key-1")
    return launcher.launch(plan, fx.LLAMA_3_3_70B, "vllm", 4096, 4, **kw)


def _tp(plan, tp, pp=1):
    return dataclasses.replace(plan, tensor_parallel=tp, pipeline_parallel=pp)


# --------------------------------------------------------------------------
# A single-node launch
# --------------------------------------------------------------------------


def test_single_node_launch_posts_one_workload_carrying_the_nodes_port():
    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["GET spark-01 /agent/ports/free"] = (200, {"port": 8105})
    lines, readings = [], []

    result = _launch(
        launcher, fx.single_node_plan(), port=8100, deployment_id="dep-1",
        on_output=lines.append, on_progress=readings.append,
    )

    posts = agent.of("POST", r"^/agent/workloads$")
    assert len(posts) == 1 and posts[0][1] == "spark-01"
    start = cmd.WorkloadStart.from_dict(posts[0][3])
    assert start.workload_id == result.workload_id
    assert re.fullmatch(r"dw-[0-9a-f]{12}", result.workload_id)
    assert start.deployment_id == "dep-1" and start.rank == 0 and start.engine == "vllm"
    assert start.image == IMAGE and start.port == 8105
    assert ("--port", "8105") == tuple(start.argv[start.argv.index("--port"):][:2])
    # The caller asked for 8100; the node that binds it answered 8105 and wins.
    assert agent.of("GET", r"/agent/ports/free")[0][3] == {"start": 8100}
    assert result.port == 8105
    assert result.backend_url == "http://192.168.11.13:8105/v1"
    assert result.head_host == "192.168.11.13" and result.hosts == ["192.168.11.13"]
    assert result.ranks == [{
        "node_id": "spark-01", "host": "192.168.11.13", "rank": 0,
        "container": f"derate-{result.workload_id}-r0", "gpu_ids": None,
    }]
    assert result.image_id == "sha256:img" and result.engine_version == "unpinned"
    assert result.rendezvous is None
    assert result.argv == list(start.argv)
    # A single node asks for no rendezvous ports and no GGUF path.
    assert len(agent.of("GET", r"/agent/ports/free")) == 1
    assert not agent.of("GET", r"/agent/weights/path")
    # The key travels in the env, never in argv, and the node's answer is the
    # whole launch log the record sees.
    assert "derate-key-1" not in " ".join(start.argv)
    assert ("VLLM_API_KEY", "derate-key-1") in start.env
    assert any("weights are local" in line for line in lines)
    assert readings and all(r.source == "launcher" for r in readings)
    # `preparing` is said before the first agent call, so a cached image still
    # shows the step; the phases arrive forwards.
    assert [r.phase for r in readings][0] == "preparing"
    assert {r.phase for r in readings} == {"preparing", "downloading", "loading"}


def test_the_weights_job_names_the_repository_and_the_revision():
    launcher, agent = _launcher(fx.SPARK_01)
    _launch(launcher, fx.single_node_plan(), revision="a" * 40)
    (post,) = agent.of("POST", r"^/agent/weights$")
    assert post[3]["repo"] == fx.LLAMA_3_3_70B.model_id
    assert post[3]["revision"] == "a" * 40


def test_a_missing_image_is_pulled_and_its_progress_reported():
    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["GET spark-01 /agent/images"] = [
        (200, {IMAGE: {"present": False, "image_id": None, "digest": None}}),
        (200, {IMAGE: {"present": True, "image_id": "sha256:pulled", "digest": None}}),
    ]
    agent.script["GET spark-01 /agent/images/pull/pj-1"] = [
        (200, {"state": "running", "layers_total": 4, "layers_done": 1, "error": None}),
        (200, {"state": "running", "layers_total": 4, "layers_done": 3, "error": None}),
        (200, {"state": "done", "layers_total": 4, "layers_done": 4, "error": None}),
    ]
    readings = []
    result = _launch(launcher, fx.single_node_plan(), on_progress=readings.append)
    assert agent.of("POST", r"/agent/images/pull")[0][3] == {"image": IMAGE}
    pulls = [r for r in readings if r.phase == "preparing"]
    assert pulls[0].status.startswith(f"checking {IMAGE} and ")
    assert [r.status for r in pulls][1:3] == [
        f"spark-01: pulling {IMAGE} 1/4 layers", f"spark-01: pulling {IMAGE} 3/4 layers",
    ]
    assert pulls[1].fraction == 0.25
    assert result.image_id == "sha256:pulled"


def test_a_pull_error_names_the_engine_the_arch_and_the_image():
    launcher, agent = _launcher(dataclasses.replace(fx.SPARK_01, arch="arm64"))
    agent.script["GET spark-01 /agent/images"] = (
        200, {IMAGE: {"present": False, "image_id": None, "digest": None}},
    )
    agent.script["GET spark-01 /agent/images/pull/pj-1"] = (
        200, {"state": "error", "layers_total": 0, "layers_done": 0, "error": "manifest unknown"},
    )
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan())
    text = str(said.value)
    assert text.startswith("spark-01: ")
    for word in ("vllm", IMAGE, "arm64", "manifest unknown", "DERATE_VLLM_IMAGE"):
        assert word in text, (word, text)
    assert not agent.of("POST", r"^/agent/workloads$")


def test_a_node_without_the_verbs_is_told_to_update():
    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["GET spark-01 /agent/images"] = (404, NOT_FOUND)
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan())
    assert str(said.value) == f"spark-01: {OLD_BUILD}"


def test_a_failed_download_is_a_launch_error_before_any_container():
    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["GET spark-01 /agent/weights/dl-1"] = [
        (200, {"status": "running", "completed": 5 * 2**30, "total": 10 * 2**30,
               "rate_bps": 100 * 2**20, "eta_s": 51.2, "error": None, "repo_id": "r"}),
        (200, {"status": "error", "completed": 5, "total": 10, "rate_bps": None,
               "eta_s": None, "error": "401 gated", "repo_id": "r"}),
    ]
    readings = []
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan(), on_progress=readings.append)
    assert "401 gated" in str(said.value) and str(said.value).startswith("spark-01:")
    downloading = [r for r in readings if r.phase == "downloading"]
    assert downloading[0].status == (
        "spark-01: downloading r — 5.0 GiB / 10.0 GiB (50%) at 0.1 GiB/s"
    )
    assert downloading[0].fraction == 0.5 and downloading[0].eta_s == 51.2
    assert not agent.of("POST", r"^/agent/workloads$")


def test_a_launch_that_outlives_its_deadline_is_refused_without_a_container():
    launcher, agent = _launcher(fx.SPARK_01, launch_timeout_s=10.0)
    agent.script["GET spark-01 /agent/weights/dl-1"] = (
        200, {"status": "running", "completed": 1, "total": 10, "rate_bps": None,
              "eta_s": None, "error": None, "repo_id": "r"},
    )
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan())
    assert "downloading weights" in str(said.value)
    assert not agent.of("POST", r"^/agent/workloads$")


def test_the_grammar_refuses_before_a_single_byte_is_pulled():
    launcher, agent = _launcher(fx.SPARK_01)
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan(), extra_args=("--trust-remote-code",))
    assert "extra_args" in str(said.value)
    assert not agent.calls


def test_an_architecture_without_an_image_is_refused_before_the_agents_are_asked():
    amd = dataclasses.replace(fx.SPARK_01, arch="amd64")
    launcher, agent = _launcher(amd)
    with pytest.raises(LaunchError) as said:
        launcher.launch(fx.single_node_plan(), fx.AUDIO8_TTS_0_6B, "tts", 2048, 1)
    assert "amd64" in str(said.value) and not agent.calls


def test_a_refused_head_rank_is_the_agents_own_words():
    launcher, agent = _launcher(fx.SPARK_01)
    agent.script["POST spark-01 /agent/workloads"] = (
        409, {"code": "docker_failed", "message": "CUDA error: out of memory"},
    )
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan())
    assert said.value.raw == "CUDA error: out of memory"
    assert said.value.oom is True
    assert str(said.value) == "spark-01: refused rank 0: CUDA error: out of memory"
    # Nothing started, so nothing is torn down.
    assert not agent.of("DELETE", r"/agent/workloads/")


# --------------------------------------------------------------------------
# Two nodes
# --------------------------------------------------------------------------


def test_two_nodes_get_a_rendezvous_from_the_head_and_one_rank_each():
    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    agent.script["GET spark-01 /agent/ports/free"] = [
        (200, {"port": 8100}), (200, {"port": 25001}), (200, {"port": 13345}),
    ]
    result = _launch(launcher, _tp(fx.pp2_plan(), tp=2))
    assert [c[3]["start"] for c in agent.of("GET", r"/agent/ports/free")] == [8100, 25000, 13345]
    assert all(c[1] == "spark-01" for c in agent.of("GET", r"/agent/ports/free"))
    assert result.rendezvous == cmd.Rendezvous("192.168.11.13", 25001, "192.168.11.13", 13345)
    posts = agent.of("POST", r"^/agent/workloads$")
    assert [(c[1], c[3]["rank"]) for c in posts] == [("spark-01", 0), ("spark-02", 1)]
    head, worker = (cmd.WorkloadStart.from_dict(c[3]) for c in posts)
    assert head.port == 8100 and worker.port is None
    assert "--headless" in worker.argv and "--headless" not in head.argv
    assert ("--master-port", "25001") == tuple(worker.argv[worker.argv.index("--master-port"):][:2])
    assert result.hosts == ["192.168.11.13", "192.168.11.14"]
    assert [r["rank"] for r in result.ranks] == [0, 1]
    # Every node pulled and downloaded for itself.
    assert {c[1] for c in agent.of("POST", r"^/agent/weights$")} == {"spark-01", "spark-02"}


def test_a_rank_one_refusal_tears_rank_zero_down():
    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    agent.script["POST spark-02 /agent/workloads"] = (
        409, {"code": "docker_failed", "message": "no NVIDIA runtime"},
    )
    with pytest.raises(LaunchError) as said:
        _launch(launcher, _tp(fx.pp2_plan(), tp=2))
    assert str(said.value) == "spark-02: refused rank 1: no NVIDIA runtime"
    deletes = agent.of("DELETE", r"/agent/workloads/dw-")
    assert [c[1] for c in deletes] == ["spark-01"]
    assert deletes[0][3] == {"grace": 0}


def test_an_unreachable_rank_node_tears_the_rest_down():
    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    agent.script["POST spark-02 /agent/workloads"] = AgentError("spark-02", "unreachable (ConnectError: refused)")
    with pytest.raises(LaunchError) as said:
        _launch(launcher, _tp(fx.pp2_plan(), tp=2))
    assert str(said.value) == "spark-02: unreachable (ConnectError: refused)"
    assert [c[1] for c in agent.of("DELETE", r"/agent/workloads/dw-")] == ["spark-01"]


def test_ranks_that_do_not_divide_across_the_nodes_are_refused_before_anything_starts():
    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    with pytest.raises(LaunchError) as said:
        _launch(launcher, _tp(fx.pp2_plan(), tp=3))
    assert str(said.value) == placement_refusal(_tp(fx.pp2_plan(), tp=3))
    assert "3 ranks do not divide across 2 nodes" in str(said.value)
    assert not agent.calls


def test_data_parallel_on_one_node_is_refused_before_anything_starts():
    """No engine command renders a DP degree on one host, so the replicas the
    gate priced would never start."""
    launcher, agent = _launcher(fx.SPARK_01)
    plan = dataclasses.replace(fx.single_node_plan(), data_parallel=2)
    with pytest.raises(LaunchError, match="2 data-parallel replicas on one node"):
        _launch(launcher, plan)
    assert not agent.calls


def test_tensor_parallel_inside_one_node_is_one_container():
    """A node with several cards runs one container with TP across them --
    the same shape sparkrun launched, and what an H100 box is."""
    launcher, agent = _launcher(fx.SPARK_01)
    plan = dataclasses.replace(_tp(fx.single_node_plan(), tp=2), gpu_ids=(0, 1))
    result = _launch(launcher, plan)
    assert len(result.starts) == 1
    start = result.starts[0]
    assert ("--tensor-parallel-size", "2") == tuple(
        start.argv[start.argv.index("--tensor-parallel-size"):][:2]
    )
    assert start.gpu_ids == (0, 1) and "--nnodes" not in start.argv


# --------------------------------------------------------------------------
# GGUF
# --------------------------------------------------------------------------


def test_a_hub_gguf_downloads_one_file_and_renders_its_container_path():
    launcher, agent = _launcher(fx.SPARK_01)
    shape = dataclasses.replace(fx.LLAMA_3_3_70B, model_id=GGUF)
    result = launcher.launch(fx.single_node_plan(), shape, "llamacpp", 2048, 2, served_name="q")
    (path_call,) = agent.of("GET", r"/agent/weights/path")
    assert path_call[3] == {
        "repo": "Qwen/Qwen2.5-0.5B-Instruct-GGUF", "revision": None,
        "file": "qwen2.5-0.5b-instruct-q4_k_m.gguf",
    }
    argv = result.starts[0].argv
    assert argv[argv.index("-m") + 1] == container_path(GGUF_HOST_PATH)
    assert argv[argv.index("-m") + 1].startswith("/cache/huggingface/hub/models--Qwen--")
    assert result.starts[0].needs_gpu is False


def test_nodes_holding_different_snapshots_are_refused():
    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    agent.script["GET spark-02 /agent/weights/path"] = (
        200, {"path": GGUF_HOST_PATH.replace("abc123", "def456")},
    )
    shape = dataclasses.replace(fx.LLAMA_3_3_70B, model_id=GGUF)
    with pytest.raises(LaunchError) as said:
        launcher.launch(_tp(fx.pp2_plan(), tp=2), shape, "llamacpp", 2048, 2, served_name="q")
    assert "different snapshots" in str(said.value)
    assert not agent.of("POST", r"^/agent/workloads$")


def test_weights_request_and_container_path():
    assert weights_request("Qwen/Qwen3-4B", "a" * 40) == ("Qwen/Qwen3-4B", "a" * 40, None)
    assert weights_request(GGUF, None) == (
        "Qwen/Qwen2.5-0.5B-Instruct-GGUF", None, ["qwen2.5-0.5b-instruct-q4_k_m.gguf", "*.json"],
    )
    assert container_path("/var/lib/x/weights/file.gguf") is None


def test_a_gguf_on_vllm_downloads_its_base_models_tokenizer_and_serves_the_path():
    """vLLM takes a GGUF's config and tokenizer from the repository it was
    quantized from (`--tokenizer`) and the container runs offline, so those
    files come down beside the GGUF -- never that repository's weights."""
    from backend.models.Drate_infrince.engines.vllm.gguf import TOKENIZER_PATTERNS

    launcher, agent = _launcher(fx.SPARK_01)
    shape = dataclasses.replace(fx.LLAMA_3_3_70B, model_id=GGUF, dtype="q4_k_m", base_model="Qwen/Qwen2.5-0.5B-Instruct")
    result = launcher.launch(fx.single_node_plan(), shape, "vllm", 2048, 2, served_name="q")
    posts = {c[3]["repo"]: c[3]["patterns"] for c in agent.of("POST", r"^/agent/weights$")}
    assert posts == {
        "Qwen/Qwen2.5-0.5B-Instruct-GGUF": ["qwen2.5-0.5b-instruct-q4_k_m.gguf", "*.json"],
        "Qwen/Qwen2.5-0.5B-Instruct": list(TOKENIZER_PATTERNS),
    }
    argv = result.starts[0].argv
    assert argv[argv.index("serve") + 1] == container_path(GGUF_HOST_PATH)
    assert argv[argv.index("--tokenizer") + 1] == "Qwen/Qwen2.5-0.5B-Instruct"


def test_a_gguf_on_vllm_downloads_the_projector_beside_it():
    """vllm-gguf-plugin refuses a Qwen3.5/3.8 GGUF with no `*mmproj*.gguf`
    beside it, and the container cannot fetch one: it comes down with the GGUF,
    into the same snapshot directory, which is where the plugin looks."""
    launcher, agent = _launcher(fx.SPARK_01)
    shape = dataclasses.replace(
        fx.LLAMA_3_3_70B, model_id=GGUF, dtype="q4_k_m",
        base_model="Qwen/Qwen2.5-0.5B-Instruct", gguf_projector="mmproj-BF16.gguf",
    )
    launcher.launch(fx.single_node_plan(), shape, "vllm", 2048, 2, served_name="q")
    posts = {c[3]["repo"]: c[3]["patterns"] for c in agent.of("POST", r"^/agent/weights$")}
    assert posts["Qwen/Qwen2.5-0.5B-Instruct-GGUF"] == [
        "qwen2.5-0.5b-instruct-q4_k_m.gguf", "*.json", "mmproj-BF16.gguf",
    ]


@pytest.mark.parametrize("named", ["00001", "00002"])
def test_a_split_gguf_downloads_every_part_and_serves_the_first(named):
    """llama.cpp loads a split model from its FIRST file and refuses any other
    ("model must be loaded with the first split"), and finds the rest beside it
    -- so every part is downloaded, and the first is listed first, which is the
    file `gguf_container_path` asks the node for and `-m` names."""
    model = f"unsloth/Qwen4-35B-A3B-GGUF/UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-{named}-of-00002.gguf"
    assert weights_request(model, None) == ("unsloth/Qwen4-35B-A3B-GGUF", None, [
        "UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-00001-of-00002.gguf",
        "UD-IQ1_S/Qwen4-35B-A3B-UD-IQ1_S-00002-of-00002.gguf",
        "*.json",
    ])


# --------------------------------------------------------------------------
# Preview
# --------------------------------------------------------------------------


def test_preview_renders_without_asking_a_node():
    launcher, agent = _launcher(fx.SPARK_01)
    starts = launcher.preview(fx.single_node_plan(), fx.LLAMA_3_3_70B, "vllm", 4096, 4)
    assert len(starts) == 1 and not agent.calls
    start = starts[0]
    assert start.port == BASE_PORT and ("--port", str(BASE_PORT)) == tuple(
        start.argv[start.argv.index("--port"):][:2]
    )
    assert start.workload_id == "dw-000000000000"
    assert start.argv[start.argv.index("--served-model-name") + 1] == default_served_name(
        fx.LLAMA_3_3_70B
    )


def test_a_two_node_preview_renders_a_placeholder_rendezvous_without_asking_a_node():
    """`/api/plan` previews a TP=2 plan across two Sparks before any port is
    allocated, so the preview stands in a rendezvous on the first-candidate
    ports; the launch replaces them with the head node's answers."""
    from backend.models.Drate_infrince.launcher import MASTER_PORT_START

    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    starts = launcher.preview(_tp(fx.pp2_plan(), 2), fx.LLAMA_3_3_70B, "vllm", 4096, 4)
    assert len(starts) == 2 and not agent.calls
    worker = starts[1].argv
    assert "--headless" in worker and "--headless" not in starts[0].argv
    assert worker[worker.index("--master-port") + 1] == str(MASTER_PORT_START)
    assert worker[worker.index("--master-addr") + 1] == fx.SPARK_01.address
    assert worker[worker.index("--node-rank") + 1] == "1"


def test_preview_refuses_with_the_grammars_sentence():
    launcher, _ = _launcher(fx.SPARK_01)
    with pytest.raises(ValueError) as said:
        launcher.preview(
            fx.single_node_plan(), fx.LLAMA_3_3_70B, "vllm", 4096, 4,
            extra_args=("--x",), custom_command=("--y",),
        )
    assert "mutually exclusive" in str(said.value)


def test_preview_works_with_no_registry_at_all():
    launcher = Launcher(None, agent=FakeAgentClient(FakeRegistry()))
    starts = launcher.preview(fx.single_node_plan("192.168.11.13"), fx.LLAMA_3_3_70B, "vllm", 4096, 4)
    assert starts[0].image == IMAGE


# --------------------------------------------------------------------------
# Liveness, logs, stop
# --------------------------------------------------------------------------


def _launched(*profiles):
    launcher, agent = _launcher(*profiles)
    plan = fx.single_node_plan() if len(profiles) == 1 else _tp(fx.pp2_plan(), tp=2)
    result = _launch(launcher, plan)
    agent.calls.clear()
    return launcher, agent, result.workload_id


def test_is_running_is_none_when_a_node_cannot_be_asked():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    agent.script[f"GET spark-02 /agent/workloads/{wid}"] = AgentError("spark-02", "unreachable (ReadTimeout)")
    assert launcher.is_running(wid) is None


def test_is_running_is_false_when_the_head_rank_has_exited():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    agent.script[f"GET spark-01 /agent/workloads/{wid}"] = (
        200, {"ranks": [{"rank": 0, "state": "exited", "exit_code": 137}]},
    )
    assert launcher.is_running(wid) is False


def test_is_running_is_true_while_every_rank_runs_and_when_only_a_worker_died():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    assert launcher.is_running(wid) is True
    agent.script[f"GET spark-02 /agent/workloads/{wid}"] = (
        200, {"ranks": [{"rank": 1, "state": "exited", "exit_code": 1}]},
    )
    assert launcher.is_running(wid) is True


def test_is_running_tells_a_removed_workload_from_an_old_build():
    launcher, agent, wid = _launched(fx.SPARK_01)
    agent.script[f"GET spark-01 /agent/workloads/{wid}"] = (404, {"code": "unknown_workload"})
    assert launcher.is_running(wid) is False
    agent.script[f"GET spark-01 /agent/workloads/{wid}"] = (404, NOT_FOUND)
    assert launcher.is_running(wid) is None


def test_is_running_is_none_while_the_nodes_docker_is_unavailable():
    """503 `docker_unavailable`: the agent could not read its table, so it
    has not looked. Nothing looked, nothing is known -- not False."""
    launcher, agent, wid = _launched(fx.SPARK_01)
    agent.script[f"GET spark-01 /agent/workloads/{wid}"] = (
        503, {"code": "docker_unavailable", "message": "Cannot connect to the Docker daemon"},
    )
    assert launcher.is_running(wid) is None
    agent.script[f"GET spark-01 /agent/workloads/{wid}"] = (500, "Internal Server Error")
    assert launcher.is_running(wid) is None


def test_a_pinned_launch_refuses_a_node_whose_copy_of_the_tag_is_another_build(tmp_path):
    """A pin verified a BUILD; the tag is just its name. A node whose copy
    has a different image id (the tag re-pointed upstream, a local rebuild)
    is an image nobody proved, and is refused rather than launched. Absent,
    it is pulled and then held to the same check."""
    from backend.models.Drate_infrince.pins import EnginePinStore, Pin
    from backend.models.Drate_infrince.platform import derive

    store = EnginePinStore(tmp_path / "engines.json")
    store.set_current("vllm", Pin(
        id="vllm-gguf-gb10", image=IMAGE, digest=None, engine_version="0.28.1",
        platforms=(derive(fx.SPARK_01).key,), verified_at="2026-12-04T00:00:00+00:00",
        image_id="sha256:verified",
    ))
    launcher, agent = _launcher(fx.SPARK_01, pins=store)
    assert launcher.preview(fx.single_node_plan(), fx.LLAMA_3_3_70B, "vllm", 4096, 4)[0].image == IMAGE

    agent.script["GET spark-01 /agent/images"] = (
        200, {IMAGE: {"present": True, "image_id": "sha256:other000000", "digest": None}},
    )
    with pytest.raises(LaunchError) as said:
        _launch(launcher, fx.single_node_plan())
    assert str(said.value) == (
        f"spark-01: {IMAGE} on this node is not the pinned build (have other000000, "
        "pinned verified); re-pin or pull it"
    )
    assert agent.of("POST", "/agent/workloads") == [] and agent.of("POST", "/agent/images/pull") == []

    # Absent: pulled, then the pulled copy is held to the pin too.
    agent.script["GET spark-01 /agent/images"] = [
        (200, {IMAGE: {"present": False, "image_id": None, "digest": None}}),
        (200, {IMAGE: {"present": True, "image_id": "sha256:other000000", "digest": None}}),
    ]
    with pytest.raises(LaunchError, match="is not the pinned build"):
        _launch(launcher, fx.single_node_plan())
    assert len(agent.of("POST", "/agent/images/pull")) == 1

    # The verified build launches, and the handle says which version it was.
    agent.script["GET spark-01 /agent/images"] = (
        200, {IMAGE: {"present": True, "image_id": "sha256:verified", "digest": None}},
    )
    result = _launch(launcher, fx.single_node_plan())
    assert result.image_id == "sha256:verified" and result.engine_version == "0.28.1"
    # An operator's explicit image is not the pin and is not held to it.
    agent.script["GET spark-01 /agent/images"] = (
        200, {"x/y:1": {"present": True, "image_id": "sha256:whatever", "digest": None}},
    )
    assert _launch(launcher, fx.single_node_plan(), image="x/y:1").image == "x/y:1"


def test_after_a_restart_the_nodes_are_found_again_from_the_records_hosts():
    launcher, agent = _launcher(fx.SPARK_01, fx.SPARK_02)
    wid = "dw-0123456789ab"
    assert launcher.is_running(wid) is None  # nothing known, nobody asked
    assert not agent.calls
    assert launcher.is_running(wid, hosts=["192.168.11.13", "192.168.11.14"]) is True
    assert [c[1] for c in agent.of("GET", r"/agent/workloads/dw-")] == ["spark-01", "spark-02"]
    assert launcher.is_running("dw-ffffffffffff", hosts=["10.0.0.9"]) is None


def test_logs_read_the_head_rank_and_fail_to_an_empty_string():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    assert launcher.logs(wid, tail=50) == "log of rank 0 on spark-01\n"
    assert agent.calls[-1][3] == {"rank": 0, "tail": 50}
    assert launcher.log_snapshot(wid) == "log of rank 0 on spark-01\n"
    agent.script[f"GET spark-01 /agent/workloads/{wid}/logs"] = AgentError("spark-01", "unreachable")
    assert launcher.logs(wid) == ""
    assert launcher.logs("dw-ffffffffffff") == ""


def test_post_mortem_reads_every_rank_names_how_it_ended_and_removes_it():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    agent.script[f"GET spark-01 /agent/workloads/{wid}"] = (
        200, {"ranks": [{"rank": 0, "state": "exited", "exit_code": 137}]},
    )
    assert launcher.post_mortem(wid) == {
        0: "rank 0 exited with code 137\nlog of rank 0 on spark-01\n",
        1: "log of rank 1 on spark-02\n",
    }
    # Read, then disposed of: the container was kept only for these lines.
    deletes = [c for c in agent.calls if c[0] == "DELETE" and c[2] == f"/agent/workloads/{wid}"]
    assert sorted(c[1] for c in deletes) == ["spark-01", "spark-02"]


def test_stream_logs_follows_the_head():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    seen = []
    stream = launcher.stream_logs(wid, tail=20, on_line=seen.append)
    assert stream is agent.streams[-1] and stream.ref.node_id == "spark-01"
    assert stream.path == f"/agent/workloads/{wid}/logs"
    assert stream.params == {"rank": 0, "tail": 20, "follow": 1}
    assert launcher.stream_logs("dw-ffffffffffff", on_line=seen.append) is None


def test_stop_asks_every_node_and_names_the_one_that_raises():
    launcher, agent, wid = _launched(fx.SPARK_01, fx.SPARK_02)
    agent.script[f"DELETE spark-02 /agent/workloads/{wid}"] = AgentError(
        "spark-02", "unreachable (ConnectTimeout: timed out)"
    )
    ok, output = launcher.stop(wid)
    assert ok is False
    assert output.splitlines() == [
        "spark-01: stopped r0 (exit 0)",
        "spark-02: unreachable (ConnectTimeout: timed out)",
    ]
    assert [c[3] for c in agent.of("DELETE", r"/agent/workloads/dw-")] == [{"grace": 10}] * 2


def test_stop_is_ok_when_every_node_answers_even_with_nothing_left():
    launcher, agent, wid = _launched(fx.SPARK_01)
    agent.script[f"DELETE spark-01 /agent/workloads/{wid}"] = (200, {"ranks": []})
    assert launcher.stop(wid, grace_s=3) == (True, "spark-01: nothing to stop")
    assert agent.calls[-1][3] == {"grace": 3}
    assert launcher.stop("dw-ffffffffffff") == (False, "no node is known for workload dw-ffffffffffff")


# --------------------------------------------------------------------------
# fan_out and the moved helpers
# --------------------------------------------------------------------------


def test_fan_out_reports_a_late_item_without_waiting_for_it():
    release = threading.Event()
    refs = [NodeRef("fast", "h1", "http://h1", "t"), NodeRef("slow", "h2", "http://h2", "t")]

    def ask(ref):
        if ref.node_id == "slow":
            release.wait(5.0)
        return ref.node_id

    t0 = time.monotonic()
    try:
        results = fan_out(refs, ask, deadline=time.monotonic() + 0.3)
    finally:
        release.set()
    assert time.monotonic() - t0 < 2.0
    assert results[0] == "fast"
    assert isinstance(results[1], AgentError)
    assert str(results[1]) == "slow: did not answer before the deadline"


def test_fan_out_keeps_order_and_returns_exceptions_as_rows():
    def ask(n):
        if n == 2:
            raise AgentError("n2", "boom")
        return n * 10

    out = fan_out([1, 2, 3], ask, deadline=time.monotonic() + 5)
    assert out[0] == 10 and out[2] == 30
    assert isinstance(out[1], AgentError) and out[1].node_id == "n2"
    assert fan_out([], ask, deadline=time.monotonic() + 1) == []


def test_oom_and_served_name_moved_verbatim():
    assert is_oom("torch.OutOfMemoryError: CUDA out of memory")
    assert is_oom("Free memory on device cuda:0 is less than desired GPU memory utilization")
    assert not is_oom("EngineCore failed to start.")
    assert default_served_name(fx.GPT_OSS_120B) == "gpt-oss-120b"
    assert default_served_name(dataclasses.replace(fx.GPT_OSS_120B, model_id="a/b:Q4")) == "b"


# --------------------------------------------------------------------------
# The real AgentClient, over httpx's in-process transport
# --------------------------------------------------------------------------


class _AgentRegistry(FakeRegistry):
    """The three registry calls the real client makes."""

    def __init__(self, *profiles, tokens=None):
        super().__init__(*profiles)
        self.tokens = tokens if tokens is not None else {p.node_id: "tok-" + p.node_id for p in profiles}

    def agent_urls(self, include_local=False):
        assert include_local is True
        return {n: f"http://{s.profile.address}:18081/" for n, s in self._nodes.items()}

    def agent_token(self, node_id):
        return self.tokens.get(node_id)


def _client(handler, registry):
    return AgentClient(registry, timeout_s=2.0, http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_the_real_client_addresses_nodes_from_the_registry():
    registry = _AgentRegistry(fx.SPARK_01, fx.SPARK_02, tokens={"spark-01": "t1"})
    client = _client(lambda req: httpx.Response(200), registry)
    (ref,) = client.refs(["spark-01"])
    assert ref == NodeRef("spark-01", "192.168.11.13", "http://192.168.11.13:18081", "t1")
    with pytest.raises(AgentError) as said:
        client.refs(["spark-02"])
    assert str(said.value) == "spark-02: has no agent token in the registry"
    with pytest.raises(AgentError):
        client.refs(["nobody"])
    assert client.refs_for_hosts(["192.168.11.13"]) == [ref]
    assert client.refs_for_hosts(["192.168.11.14"]) is None  # no token: not addressable
    assert client.refs_for_hosts(["10.9.9.9"]) is None


def test_the_real_client_sends_the_token_and_decodes_json_or_text():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/agent/ports/free":
            return httpx.Response(200, json={"port": int(request.url.params["start"])})
        if request.url.path.endswith("/logs"):
            return httpx.Response(200, text="a line\n")
        if request.method == "POST":
            return httpx.Response(202, json={"job_id": "pj-1", "echo": request.content.decode()})
        raise httpx.ConnectError("refused")

    client = _client(handler, _AgentRegistry(fx.SPARK_01))
    (ref,) = client.refs(["spark-01"])
    assert client.get(ref, "/agent/ports/free", params={"start": 8100}) == (200, {"port": 8100})
    assert seen[-1].headers["X-Derate-Token"] == "tok-spark-01"
    assert seen[-1].url == "http://192.168.11.13:18081/agent/ports/free?start=8100"
    assert client.get(ref, "/agent/workloads/dw-0/logs") == (200, "a line\n")
    status, body = client.post(ref, "/agent/images/pull", {"image": "x:1"})
    assert (status, body["echo"]) == (202, '{"image":"x:1"}')
    with pytest.raises(AgentError) as said:
        client.delete(ref, "/agent/workloads/dw-0")
    assert str(said.value).startswith("spark-01: unreachable (ConnectError")


def test_the_real_client_streams_lines_until_the_server_ends_the_follow():
    def handler(request):
        assert request.url.params["follow"] == "1"
        return httpx.Response(200, content=iter([b"one\n", b"\n", b"two\n", b"three"]))

    client = _client(handler, _AgentRegistry(fx.SPARK_01))
    (ref,) = client.refs(["spark-01"])
    seen = []
    stream = client.stream(ref, "/agent/workloads/dw-0/logs", {"rank": 0, "tail": 5, "follow": 1}, seen.append)
    deadline = time.monotonic() + 5
    while stream.alive and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not stream.alive
    assert seen == ["one", "two", "three"]
    stream.close()  # safe after the thread has ended
    stream.close()


def test_a_quiet_stream_is_reopened_without_replaying_the_tail():
    requests = []

    def handler(request):
        requests.append(dict(request.url.params))
        if len(requests) == 1:
            raise httpx.ReadTimeout("quiet", request=request)
        return httpx.Response(200, content=iter([b"after\n"]))

    client = _client(handler, _AgentRegistry(fx.SPARK_01))
    (ref,) = client.refs(["spark-01"])
    seen = []
    stream = client.stream(ref, "/agent/workloads/dw-0/logs", {"rank": 0, "tail": 60, "follow": 1}, seen.append)
    deadline = time.monotonic() + 5
    while stream.alive and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == ["after"]
    assert [r["tail"] for r in requests] == ["60", "0"]


def test_the_real_client_close_ends_a_stream_that_is_still_open():
    gate = threading.Event()

    def body():
        yield b"first\n"
        gate.wait(5.0)
        yield b"late\n"

    client = _client(lambda req: httpx.Response(200, content=body()), _AgentRegistry(fx.SPARK_01))
    (ref,) = client.refs(["spark-01"])
    seen = []
    stream = client.stream(ref, "/agent/workloads/dw-0/logs", {"rank": 0, "tail": 0, "follow": 1}, seen.append)
    deadline = time.monotonic() + 5
    while not seen and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == ["first"] and stream.alive
    # The in-process transport cannot be interrupted, so the body is released
    # a moment after close() starts joining; a real socket's read timeout does
    # the same job (STREAM_READ_TIMEOUT_S).
    threading.Timer(0.1, gate.set).start()
    t0 = time.monotonic()
    stream.close()
    assert time.monotonic() - t0 < 3.0
    deadline = time.monotonic() + 5
    while stream.alive and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not stream.alive
    assert seen == ["first"]  # a line after close is not delivered
