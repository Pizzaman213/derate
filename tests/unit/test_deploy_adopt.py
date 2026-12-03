"""Reconstructing a launch from what is already running.

deploy/adopt.py's parser and deploy/manager.py::adopt(). The background
scan that used to call adopt() on its own (deploy/autoadopt.py) is removed:
a coordinator no longer claims a container it did not launch.
"""

from __future__ import annotations

from backend.models.deploy.adopt import (
    cluster_id_from_container_name,
    parse_serve_command,
)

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


# ==========================================================================
# parse_serve_command: mirrors flags.py's three command templates.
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


def test_a_tts_serve_command_is_not_adopted_now_the_runtime_is_gone():
    """The local `tts` runtime was removed (issue #61). A container still
    running it is a command this build does not recognise, which is a
    refusal to adopt -- and reap.py leaves an unrecognised command alone."""
    assert parse_serve_command(TTS_COMMAND) is None
    assert parse_serve_command(
        TTS_COMMAND.replace("control_plane.runtimes.tts", "backend.models.runtimes.tts")
    ) is None


def test_an_sglang_serve_command_reads_its_own_flag_names():
    spec = parse_serve_command(SGLANG_COMMAND)
    assert spec is not None
    assert spec.runtime == "sglang"
    assert spec.model_id == "Qwen/Qwen3-8B"
    assert spec.tensor_parallel == 2
    assert spec.context_length == 40960
    assert spec.max_concurrent_seqs == 8
    assert spec.gpu_memory_utilization == 0.30
    assert spec.expert_parallel is True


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
# cluster_id_from_container_name: sparkrun's own naming convention.
# ==========================================================================


def test_a_sparkrun_solo_container_name_yields_its_cluster_id():
    assert (
        cluster_id_from_container_name("sparkrun_648b629fb11e_solo")
        == "sparkrun_648b629fb11e"
    )


def test_an_unrelated_container_name_is_not_sparkruns():
    assert cluster_id_from_container_name("ollama-test") is None
    assert cluster_id_from_container_name("derate") is None
    assert cluster_id_from_container_name(None) is None
    assert cluster_id_from_container_name("") is None
