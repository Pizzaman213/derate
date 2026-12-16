"""Reconstructing a launch from what is already running.

deploy/adopt.py's parser, deploy/manager.py::adopt(), and
deploy/autoadopt.py's scan over scripted node agents -- none of which needs a
real docker socket. Live end-to-end coverage (node agent -> workload table ->
command -> identity probe -> adopt) needs a real GPU node and is exercised by
``python3 -m tests.Drate_infrince --live``, not here.
"""

from __future__ import annotations

import asyncio

from backend.contracts import DeploymentOrigin, DeploymentState as S
from backend.models.deploy import events as ev
from backend.models.deploy.adopt import (
    parse_serve_command,
    workload_id_from_container,
)
from backend.models.deploy.autoadopt import ContainerAutoAdopter
from backend.models.deploy.manager import DeploymentManager
from backend.core.procmatch import matches_deployment
from tests import fixtures as fx  # noqa: E402
from tests.unit.fakes import FakeAgentClient, FakeRegistry

VLLM_COMMAND = (
    "/usr/bin/python3 /usr/local/bin/vllm serve Qwen/Qwen2.5-0.5B-Instruct "
    "--served-model-name Qwen2.5-0.5B-Instruct --host 0.0.0.0 --port 8101 "
    "--tensor-parallel-size 1 --pipeline-parallel-size 1 --max-model-len 32768 "
    "--max-num-seqs 1 --gpu-memory-utilization 0.05 --trust-remote-code "
    "--kv-cache-memory-bytes 455081984"
)

TTS_COMMAND = (
    "python3 -m control_plane.runtimes.tts --model derate/audio8-tts-preview-0.6b "
    "--served-model-name Audio8-TTS-Preview-0.6b --host 0.0.0.0 --port 8090 "
    "--tensor-parallel-size 1 --pipeline-parallel-size 1 --max-model-len 4096 "
    "--max-num-seqs 4 --gpu-memory-utilization 0.10 --trust-remote-code"
)

SGLANG_COMMAND = (
    "python3 -m sglang.launch_server --model-path Qwen/Qwen3-8B "
    "--served-model-name Qwen3-8B --host 0.0.0.0 --port 8200 --tp-size 2 --pp-size 1 "
    "--context-length 40960 --max-running-requests 8 --mem-fraction-static 0.30 "
    "--trust-remote-code --enable-ep-moe"
)

LLAMACPP_COMMAND = (
    "llama-server -m /cache/huggingface/hub/models--Qwen--Qwen2.5-0.5B-Instruct-GGUF/"
    "snapshots/abc123/qwen2.5-0.5b-instruct-q4_k_m.gguf --alias qwen-gguf "
    "--host 0.0.0.0 --port 8300 --ctx-size 8192 --parallel 2 --n-gpu-layers 0 "
    "--jinja --no-webui"
)

WID = "dw-0123456789ab"


# ==========================================================================
# parse_serve_command: mirrors each engine's command renderer.
# ==========================================================================


def test_a_vllm_serve_command_parses_every_flag_routing_needs():
    spec = parse_serve_command(VLLM_COMMAND)
    assert spec is not None
    assert spec.runtime == "vllm"
    assert spec.model_id == "Qwen/Qwen2.5-0.5B-Instruct"
    assert spec.served_name == "Qwen2.5-0.5B-Instruct"
    assert spec.port == 8101
    assert spec.tensor_parallel == 1
    assert spec.pipeline_parallel == 1
    assert spec.context_length == 32768
    assert spec.max_concurrent_seqs == 1
    assert spec.gpu_memory_utilization == 0.05
    assert spec.expert_parallel is False


def test_a_tts_serve_command_parses_as_its_own_runtime():
    spec = parse_serve_command(TTS_COMMAND)
    assert spec is not None
    assert spec.runtime == "tts"
    assert spec.model_id == "derate/audio8-tts-preview-0.6b"
    assert spec.served_name == "Audio8-TTS-Preview-0.6b"
    assert spec.port == 8090


def test_a_tts_server_run_from_a_checkout_is_adopted_too():
    """The image ships `control_plane.runtimes.tts`; the source tree has it at
    `backend.models.runtimes.tts`. A developer's container running the latter
    is the same server and must not be left as an unmanaged process."""
    spec = parse_serve_command(
        TTS_COMMAND.replace("control_plane.runtimes.tts", "backend.models.runtimes.tts")
    )
    assert spec is not None
    assert spec.runtime == "tts"


def test_the_rendered_tts_command_names_the_module_the_image_ships():
    """docker/tts.Dockerfile copies the runtime to the path the binary runs.
    If they drift, every tts launch clears every gate and dies at load."""
    from pathlib import Path

    from backend.models.Drate_infrince.engines import spec_for

    dockerfile = (Path(__file__).resolve().parents[2] / "docker" / "tts.Dockerfile").read_text()
    assert "/opt/derate/control_plane/runtimes/" in dockerfile
    assert spec_for("tts").binary == ("python3", "-m", "control_plane.runtimes.tts")


def test_an_sglang_serve_command_reads_its_own_flag_names():
    spec = parse_serve_command(SGLANG_COMMAND)
    assert spec is not None
    assert spec.runtime == "sglang"
    assert spec.model_id == "Qwen/Qwen3-8B"
    assert spec.served_name == "Qwen3-8B"
    assert spec.port == 8200
    assert spec.tensor_parallel == 2
    assert spec.context_length == 40960
    assert spec.max_concurrent_seqs == 8
    assert spec.expert_parallel is True


def test_a_llamacpp_command_with_the_container_path_form_parses():
    """`-m <path>` is what derate's own renderer writes; `--ctx-size` is the
    shared pool and comes back divided by `--parallel`."""
    spec = parse_serve_command(LLAMACPP_COMMAND)
    assert spec is not None
    assert spec.runtime == "llamacpp"
    assert spec.model_id.endswith("/qwen2.5-0.5b-instruct-q4_k_m.gguf")
    assert spec.served_name == "qwen-gguf"
    assert spec.port == 8300
    assert spec.context_length == 4096
    assert spec.max_concurrent_seqs == 2


def test_a_file_in_the_hub_cache_is_named_as_the_resolver_reads_it():
    """What derate renders is the container's own path, which resolves nowhere
    else, so every llama.cpp and ds4 container was left unadopted."""
    path = "/cache/huggingface/hub/models--antirez--deepseek-v4-gguf/snapshots/" + "a" * 40 + "/q2/x-IQ2.gguf"
    tail = "--host 0.0.0.0 --port 8101"
    for command in (f"ds4-server --model {path} --served-model-name m --ctx 8192 --batched-session 1 {tail}",
                    f"llama-server -m {path} --alias m --ctx-size 8192 --parallel 1 {tail}"):
        assert parse_serve_command(command).model_id == "antirez/deepseek-v4-gguf/q2/x-IQ2.gguf"


def test_a_non_head_rank_parses_to_the_same_shape_as_its_head():
    """The multi-node block is read past by name: every rank of a plan is
    the same deployment, and adopting from rank 1's command line must not
    differ from rank 0's."""
    head = parse_serve_command(VLLM_COMMAND)
    rank1 = parse_serve_command(
        VLLM_COMMAND + " --nnodes 2 --node-rank 1 --master-addr 192.168.0.71 "
        "--master-port 25000 --headless --data-parallel-size 1 --data-parallel-rank 0 "
        "--data-parallel-address 192.168.0.71 --data-parallel-rpc-port 13345"
    )
    assert rank1 == head
    sglang_rank1 = parse_serve_command(
        SGLANG_COMMAND + " --nnodes 2 --node-rank 1 --dist-init-addr 192.168.0.71:25000"
    )
    assert sglang_rank1 == parse_serve_command(SGLANG_COMMAND)


def test_a_renamed_engine_core_argv_is_not_a_serve_command():
    # The exact failure mode this parser exists to refuse rather than guess
    # through: vLLM's forked engine process renames its own argv, and the
    # cmdline read off it carries none of the launch's flags.
    assert parse_serve_command("VLLM::EngineCore") is None


def test_an_unrelated_process_is_not_a_serve_command():
    assert parse_serve_command("nginx: master process /usr/sbin/nginx") is None


def test_a_serve_command_missing_a_routing_flag_refuses_rather_than_guesses():
    # No --served-model-name: routing has nothing to key a served name on.
    broken = VLLM_COMMAND.replace(
        "--served-model-name Qwen2.5-0.5B-Instruct ", ""
    )
    assert parse_serve_command(broken) is None


def test_empty_or_none_command_is_not_a_serve_command():
    assert parse_serve_command("") is None
    assert parse_serve_command(None) is None


# ==========================================================================
# workload_id_from_container: the launcher's label, read back by the agent.
# ==========================================================================


def test_the_workload_label_is_the_identity():
    assert workload_id_from_container({"workload_id": WID, "rank": 0}) == WID


def test_a_malformed_or_missing_label_is_not_an_identity():
    assert workload_id_from_container({"workload_id": "sparkrun_648b629fb11e"}) is None
    assert workload_id_from_container({"workload_id": "dw-xyz"}) is None
    assert workload_id_from_container({"workload_id": ""}) is None
    assert workload_id_from_container({"workload_id": None}) is None
    assert workload_id_from_container({"container": "ollama-test"}) is None
    assert workload_id_from_container(None) is None
    assert workload_id_from_container({}) is None


def test_the_label_matches_a_deployment_before_the_command_line_does():
    """A renamed EngineCore carries no flags; the container it sits in still
    carries the label, and the label alone attributes it."""
    assert matches_deployment("VLLM::EngineCore", WID, 8101, container_workload_id=WID)
    assert not matches_deployment("VLLM::EngineCore", WID, 8101, container_workload_id="dw-ffffffffffff")
    assert not matches_deployment("VLLM::EngineCore", WID, 8101)
    # The fallback still works for a process whose label the agent could not read.
    assert matches_deployment(VLLM_COMMAND, WID, 8101)
    assert matches_deployment("vllm serve --port 8101 " + WID, WID, None)


# ==========================================================================
# DeploymentManager.adopt(): rehydration by construction, not by transition.
# ==========================================================================


def _manager(tmp_path) -> DeploymentManager:
    return DeploymentManager(state_dir=tmp_path, autostart=False)


def _adopt_kwargs(**over):
    kwargs = dict(
        shape=fx.LLAMA_3_3_70B,
        plan=fx.single_node_plan("spark-01"),
        fit=fx.fits(),
        runtime="vllm",
        served_name="Llama-3.3-70B",
        backend_url="http://192.168.0.71:8101/v1",
        context_length=32768,
        max_concurrent_seqs=1,
        workload_id=WID,
        node_address="192.168.0.71",
        port=8101,
    )
    kwargs.update(over)
    return kwargs


def test_adopt_records_a_ready_deployment_marked_as_adopted(tmp_path):
    manager = _manager(tmp_path)
    deployment = manager.adopt(**_adopt_kwargs())
    assert deployment is not None
    assert deployment.state is S.READY
    assert deployment.origin is DeploymentOrigin.ADOPTED
    assert deployment.backend_url == "http://192.168.0.71:8101/v1"
    assert manager.get(deployment.deployment_id) is deployment
    assert manager.handles()[deployment.deployment_id]["workload_id"] == WID


def test_adopt_persists_and_reconcile_rehydrates_it_after_a_restart(tmp_path):
    first = _manager(tmp_path)
    deployment = first.adopt(**_adopt_kwargs())

    second = _manager(tmp_path)
    rehydrated = second.get(deployment.deployment_id)
    assert rehydrated is None  # reconcile() has not run yet
    second.reconcile()
    rehydrated = second.get(deployment.deployment_id)
    assert rehydrated is not None
    assert rehydrated.origin is DeploymentOrigin.ADOPTED


def test_adopting_the_same_workload_id_twice_is_a_no_op(tmp_path):
    manager = _manager(tmp_path)
    first = manager.adopt(**_adopt_kwargs())
    second = manager.adopt(**_adopt_kwargs())
    assert first is not None
    assert second is None
    assert len(manager.list()) == 1


def test_adopt_emits_its_own_event_not_reconciled(tmp_path):
    manager = _manager(tmp_path)
    manager.adopt(**_adopt_kwargs())
    events = [e["type"] for e in manager.bus.recent()]
    assert ev.ADOPTED in events
    assert ev.RECONCILED not in events


# ==========================================================================
# ContainerAutoAdopter: candidates come from the agents' workload tables.
#
# The label is the identity, so "already ours" is a set lookup on
# handles() -- a port two nodes both allocated (ordinary: each starts
# counting from the same base) can no longer alias one node's orphan to
# the other node's record, which is the regression the old port-based dedup
# caused live on spark-26af/spark-4d38.
# ==========================================================================


def _row(workload_id, *, rank=0, state="running", ephemeral=False):
    return {
        "workload_id": workload_id,
        "rank": rank,
        "container": f"derate-{workload_id}-r{rank}",
        "state": state,
        "exit_code": None,
        "started_at": 1.0,
        "ephemeral": ephemeral,
    }


class _Resolver:
    def resolve(self, model_id):
        return fx.LLAMA_3_3_70B


class _Fit:
    def check(self, req, profiles, *, allocatable=None):
        return fx.fits()


def _adopter(manager, agent, *, probe, monkeypatch):
    import backend.models.deploy.autoadopt as mod

    monkeypatch.setattr(mod, "probe", probe)
    return ContainerAutoAdopter(
        registry=agent.registry, resolver=_Resolver(), fit=_Fit(),
        deployments=manager, agent=agent,
    )


def _scan(adopter):
    return asyncio.run(adopter.scan_once())


def test_a_running_head_rank_nobody_records_is_adopted_from_its_command(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01, fx.SPARK_02))
    agent.script["GET spark-01 /agent/workloads"] = (
        200, {"workloads": [_row(WID)], "available": True, "reason": None},
    )
    agent.script[f"GET spark-01 /agent/workloads/{WID}/command"] = (
        200, {"argv": VLLM_COMMAND.split()},
    )
    probed = []

    def probe(url, *, timeout, expect_model):
        probed.append((url, expect_model))
        return True, None

    adopter = _adopter(manager, agent, probe=probe, monkeypatch=monkeypatch)
    adopted = _scan(adopter)
    assert len(adopted) == 1
    assert probed == [("http://%s:8101/v1" % fx.SPARK_01.address, "Qwen/Qwen2.5-0.5B-Instruct")]
    record = manager.get(adopted[0])
    assert record.origin is DeploymentOrigin.ADOPTED
    assert record.plan.node_ids == ["spark-01"]
    assert manager.handles()[adopted[0]]["workload_id"] == WID
    # Both nodes were asked, in one round.
    assert sorted(c[1] for c in agent.of("GET", r"^/agent/workloads$")) == ["spark-01", "spark-02"]


def test_a_workload_a_record_already_holds_is_not_a_candidate(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    manager.adopt(**_adopt_kwargs(plan=fx.single_node_plan("spark-02"), node_address=fx.SPARK_02.address))
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01, fx.SPARK_02))
    # Same workload id on the node the record names -- and, to prove the dedup
    # is by label and not by port, another workload on the OTHER node whose
    # command uses the same port number.
    other = "dw-ffffffffffff"
    agent.script["GET spark-02 /agent/workloads"] = (
        200, {"workloads": [_row(WID)], "available": True, "reason": None},
    )
    agent.script["GET spark-01 /agent/workloads"] = (
        200, {"workloads": [_row(other)], "available": True, "reason": None},
    )
    agent.script[f"GET spark-01 /agent/workloads/{other}/command"] = (
        200, {"argv": VLLM_COMMAND.split()},
    )
    adopter = _adopter(manager, agent, probe=lambda url, **kw: (True, None), monkeypatch=monkeypatch)
    adopted = _scan(adopter)
    assert len(adopted) == 1
    assert manager.handles()[adopted[0]]["workload_id"] == other
    assert not agent.of("GET", f"/agent/workloads/{WID}/command")


def test_ephemeral_exited_and_non_head_rows_are_never_candidates(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = (
        200,
        {
            "workloads": [
                _row("dw-aaaaaaaaaaaa", ephemeral=True),
                _row("dw-bbbbbbbbbbbb", state="exited"),
                _row("dw-cccccccccccc", rank=1),
                {"workload_id": "sparkrun_648b629fb11e", "rank": 0, "state": "running"},
            ],
            "available": True,
            "reason": None,
        },
    )
    adopter = _adopter(manager, agent, probe=lambda url, **kw: (True, None), monkeypatch=monkeypatch)
    assert _scan(adopter) == []
    assert not agent.of("GET", "/command")
    assert manager.list() == []


def test_a_backend_that_does_not_answer_as_itself_is_left_alone(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = (
        200, {"workloads": [_row(WID)], "available": True, "reason": None},
    )
    agent.script[f"GET spark-01 /agent/workloads/{WID}/command"] = (
        200, {"argv": VLLM_COMMAND.split()},
    )
    adopter = _adopter(
        manager, agent, probe=lambda url, **kw: (False, "serves 'other-model'"),
        monkeypatch=monkeypatch,
    )
    assert _scan(adopter) == []
    assert manager.list() == []


def test_a_node_that_cannot_be_asked_does_not_stop_the_round(tmp_path, monkeypatch):
    from backend.models.Drate_infrince.agentclient import AgentError

    manager = _manager(tmp_path)
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01, fx.SPARK_02))
    agent.script["GET spark-01 /agent/workloads"] = AgentError("spark-01", "unreachable")
    agent.script["GET spark-02 /agent/workloads"] = (
        200, {"workloads": [_row(WID)], "available": True, "reason": None},
    )
    agent.script[f"GET spark-02 /agent/workloads/{WID}/command"] = (
        200, {"argv": VLLM_COMMAND.split()},
    )
    adopter = _adopter(manager, agent, probe=lambda url, **kw: (True, None), monkeypatch=monkeypatch)
    adopted = _scan(adopter)
    assert len(adopted) == 1
    assert manager.get(adopted[0]).plan.node_ids == ["spark-02"]


def test_a_disabled_adopter_or_a_stub_port_scans_nothing():
    class NoAdopt:
        pass

    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    assert _scan(ContainerAutoAdopter(
        registry=agent.registry, resolver=None, fit=None, deployments=NoAdopt(), agent=agent
    )) == []
    assert _scan(ContainerAutoAdopter(
        registry=None, resolver=None, fit=None, deployments=None, enabled=False
    )) == []
    assert agent.calls == []


def test_a_qwen4_container_is_left_alone_rather_than_adopted_unservable(tmp_path, monkeypatch, caplog):
    """Admission serves a Qwen4 deployment only when its image, FP8 KV and
    options are the proved recipe, and none of that can be read from outside
    a running container. Adopting one made a READY record whose every request
    answered 503 physical_cache_unverified, so the adopter declines, says
    why, and prices nothing."""
    from tests.unit.test_qwen4_cache import qualified_deployment
    qwen4 = qualified_deployment().shape
    asked = []

    class Resolver:
        def resolve(self, model_id):
            return qwen4

    class Fit:
        def check(self, req, profiles, *, allocatable=None):
            asked.append(req.kv_dtype)
            return fx.fits()

    import backend.models.deploy.autoadopt as mod
    monkeypatch.setattr(mod, "probe", lambda url, *, timeout, expect_model: (True, None))
    manager = _manager(tmp_path)
    agent = FakeAgentClient(FakeRegistry(fx.SPARK_01))
    agent.script["GET spark-01 /agent/workloads"] = (
        200, {"workloads": [_row(WID)], "available": True, "reason": None},
    )
    agent.script[f"GET spark-01 /agent/workloads/{WID}/command"] = (200, {"argv": VLLM_COMMAND.split()})
    with caplog.at_level("INFO", logger=mod.log.name):
        _scan(ContainerAutoAdopter(registry=agent.registry, resolver=Resolver(), fit=Fit(),
                                   deployments=manager, agent=agent))
    assert manager.list() == []
    assert asked == []
    assert "Qwen4" in caplog.text and "not adopted" in caplog.text
