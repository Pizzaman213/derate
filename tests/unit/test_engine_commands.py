"""``Drate_infrince/command.py::render`` and the four ``engines/<name>/command.py``.

The argv a rank starts with is the product -- a flag in the wrong place or
a value in the wrong unit is a launch that comes up READY and serves
something other than what the Verdict card approved -- so the baseline is
pinned as a whole list, and every flag any case here renders has to be in
that engine's ``RENDERED_FLAGS``, which is what the pin-time flag check
holds a candidate image to.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from backend.contracts import (
    EngineOptions,
    ParallelismKind,
    ParallelismPlan,
    SpeculativeMethod,
    SpeculativeSpec,
)
from backend.models.Drate_infrince import flags
from backend.models.Drate_infrince.command import (
    IFACE_SENTINEL,
    LaunchContext,
    Rendezvous,
    WorkloadStart,
    check_context,
    engine_module,
    render,
)
from backend.models.Drate_infrince.engines import RUNTIME_CACHE_DIR, SUPPORTED, spec_for
from backend.models.Drate_infrince.engines.render import ENGINE_OPTION_FLAGS
from backend.models.Drate_infrince.flags import cache_env_for
import tests.fixtures as fx
from tests.unit.fakes import GGUF_CONTAINER_PATH as GGUF_PATH, launch_ctx as ctx

SHA = "0123456789abcdef0123456789abcdef01234567"
KEY = "derate-rt_s3cretkey"

#: Every context rendered by this file, so the RENDERED_FLAGS check below
#: covers all of them rather than the ones somebody remembered to list.
RENDERED: list[tuple[str, list[str]]] = []


def argv_of(c: LaunchContext, rank: int = 0) -> list[str]:
    out = engine_module(c.engine.name).argv(c, rank)
    RENDERED.append((c.engine.name, out))
    return out


def two_node_plan(dp: int = 1, nodes: int = 2) -> ParallelismPlan:
    return ParallelismPlan(
        kind=ParallelismKind.TENSOR if dp == 1 else ParallelismKind.HYBRID,
        tensor_parallel=nodes // dp,
        pipeline_parallel=1,
        expert_parallel=1,
        data_parallel=dp,
        node_ids=[f"spark-0{i + 1}" for i in range(nodes)],
        reason="test",
        measured_link_gbps=19.2,
        rejected=[],
    )


# --------------------------------------------------------------------------
# The baseline, whole
# --------------------------------------------------------------------------


def test_the_baseline_vllm_argv_is_exactly_the_old_template_as_a_list():
    assert argv_of(ctx()) == [
        "vllm", "serve", "meta-llama/Llama-3.3-70B-Instruct",
        "--served-model-name", "llama",
        "--host", "0.0.0.0",
        "--port", "8100",
        "--tensor-parallel-size", "1",
        "--pipeline-parallel-size", "1",
        "--max-model-len", "8192",
        "--max-num-seqs", "4",
        "--gpu-memory-utilization", "0.90",
        "--enable-prompt-tokens-details",
    ]


def test_sglang_and_tts_spell_the_model_and_the_plan_their_own_way():
    sglang = argv_of(ctx("sglang"))
    assert sglang[:5] == [
        "python3", "-m", "sglang.launch_server", "--model-path", "meta-llama/Llama-3.3-70B-Instruct",
    ]
    assert sglang[sglang.index("--tp-size") + 1] == "1"
    assert "--mem-fraction-static" in sglang and "--context-length" in sglang
    tts = argv_of(ctx("tts", shape=fx.AUDIO8_TTS_0_6B))
    assert tts[:5] == [
        "python3", "-m", "control_plane.runtimes.tts", "--model", "Audio8/Audio8-TTS-Preview-0.6b",
    ]
    assert "--enable-prompt-tokens-details" not in tts


def test_llamacpp_multiplies_the_shared_context_pool_and_reads_the_gguf_by_path():
    out = argv_of(ctx("llamacpp", context_length=4096, max_concurrent_seqs=2))
    assert out[:3] == ["llama-server", "-m", GGUF_PATH]
    assert out[out.index("--alias") + 1] == "llama"
    assert out[out.index("--ctx-size") + 1] == "8192"
    assert out[out.index("--parallel") + 1] == "2"
    assert out[-5:] == ["--n-gpu-layers", "0", "--jinja", "--no-webui", "--metrics"]
    assert "--tensor-parallel-size" not in out and "--gpu-memory-utilization" not in out


def test_llamacpp_refuses_to_render_before_the_weights_job_named_the_file():
    with pytest.raises(ValueError, match="model_path_in_container"):
        engine_module("llamacpp").argv(ctx("llamacpp", model_path_in_container=None), 0)


# --------------------------------------------------------------------------
# Keys, pins and the custom command
# --------------------------------------------------------------------------


def test_only_sglang_puts_the_api_key_on_the_command_line():
    sglang = argv_of(ctx("sglang", runtime_api_key=KEY))
    assert sglang[-2:] == ["--api-key", KEY]
    for engine in ("vllm", "tts", "llamacpp"):
        shape = {"tts": fx.AUDIO8_TTS_0_6B}.get(engine)
        c = ctx(engine, runtime_api_key=KEY, **({"shape": shape} if shape else {}))
        out = argv_of(c)
        assert KEY not in out, engine
        env = engine_module(engine).env(c, 0)
        if spec_for(engine).api_key_env:
            assert env[spec_for(engine).api_key_env] == KEY


def test_the_pins_come_last_and_a_short_sha_pins_nothing():
    out = argv_of(ctx(
        trust_remote_code=True, revision=SHA, runtime_api_key=KEY,
        extra_args=("--seed", "0"),
    ))
    assert out[-9:] == [
        "--seed", "0",
        "--trust-remote-code",
        "--revision", SHA, "--code-revision", SHA, "--tokenizer-revision", SHA,
    ]
    unpinned = argv_of(ctx(revision="abc1234"))
    assert "--revision" not in unpinned
    assert argv_of(ctx("sglang", revision=SHA))[-2:] == ["--revision", SHA]


def test_the_custom_command_keeps_only_the_model_and_puts_routing_last():
    out = argv_of(ctx(
        custom_command=("--max-model-len", "4096", "--port", "9"),
        trust_remote_code=True, revision=SHA,
    ))
    assert out == [
        "vllm", "serve", "meta-llama/Llama-3.3-70B-Instruct",
        "--max-model-len", "4096", "--port", "9",
        "--host", "0.0.0.0", "--port", "8100",
        "--served-model-name", "llama",
        "--trust-remote-code",
        "--revision", SHA, "--code-revision", SHA, "--tokenizer-revision", SHA,
    ]
    llama = argv_of(ctx("llamacpp", custom_command=("--threads", "4")))
    assert llama[:3] == ["llama-server", "-m", GGUF_PATH]
    assert llama[-6:] == ["--host", "0.0.0.0", "--port", "8100", "--alias", "llama"]


# --------------------------------------------------------------------------
# The conditional flags
# --------------------------------------------------------------------------


def test_the_json_flags_are_single_tokens_in_the_old_order():
    spec = SpeculativeSpec(
        method=SpeculativeMethod.EAGLE3, num_speculative_tokens=3,
        draft_bytes=1, draft_params=1, model="AngelSlim/Qwen3-4B_eagle3",
    )
    out = argv_of(ctx(
        kv_cache_memory_bytes=12 * fx.GIB,
        speculative=spec,
        cudagraph_capture_sizes=(1, 2, 4),
        kv_dtype="fp8",
        engine_options=EngineOptions(prefix_caching=False, generation_overrides=(("top_k", 20),)),
        extra_args=("--seed", "0"),
    ))
    i = out.index("--kv-cache-memory-bytes")
    tail = out[i:]
    assert tail[:2] == ["--kv-cache-memory-bytes", str(12 * fx.GIB)]
    assert tail[2] == "--speculative-config"
    assert json.loads(tail[3]) == {
        "method": "eagle3", "model": "AngelSlim/Qwen3-4B_eagle3", "num_speculative_tokens": 3,
    }
    # nargs="+": one token per size. `"1 2 4"` as one token is what vLLM
    # refused with `invalid int value` on a real launch.
    assert tail[4:8] == ["--cudagraph-capture-sizes", "1", "2", "4"]
    assert tail[8:10] == ["--kv-cache-dtype", "fp8"]
    assert tail[10] == "--no-enable-prefix-caching"
    assert tail[11] == "--override-generation-config"
    assert json.loads(tail[12]) == {"top_k": 20}
    assert tail[13:] == ["--seed", "0"]


def test_mtp_tokens_render_the_generic_mtp_config_on_vllm_only():
    out = argv_of(ctx(speculative_tokens=4))
    i = out.index("--speculative-config")
    assert json.loads(out[i + 1]) == {"method": "mtp", "num_speculative_tokens": 4}
    assert "--speculative-config" not in argv_of(ctx("sglang", speculative_tokens=4))


def test_expert_parallel_and_eager_render_where_the_engine_has_the_flag():
    plan = dataclasses.replace(fx.single_node_plan(), expert_parallel=2)
    assert "--enable-expert-parallel" in argv_of(ctx(plan=plan, enforce_eager=True))
    assert "--enforce-eager" in argv_of(ctx(enforce_eager=True))
    assert "--enable-ep-moe" in argv_of(ctx("sglang", plan=plan))
    assert "--enforce-eager" not in argv_of(ctx("sglang", enforce_eager=True))


# --------------------------------------------------------------------------
# The refusals, with the sentences the recipe synthesis used
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over,sentence",
    [
        (
            dict(extra_args=("--a",), custom_command=("--b",)),
            "extra_args and custom_command are mutually exclusive: extra_args "
            "appends to the generated serve command, custom_command replaces "
            "it, and a request cannot mean both at once",
        ),
        (
            dict(enforce_eager=True, cudagraph_capture_sizes=(1, 2)),
            "enforce_eager and cudagraph_capture_sizes are mutually exclusive: "
            "enforce_eager disables CUDA graph capture entirely, leaving "
            "nothing for a trimmed capture list to apply to",
        ),
        (
            dict(custom_command=("--x",), engine_options=EngineOptions(prefix_caching=False)),
            "engine options and a custom command can't be combined: the "
            "custom command replaces every derived flag.",
        ),
    ],
)
def test_the_three_mutual_exclusions_keep_their_sentences(over, sentence):
    with pytest.raises(ValueError) as said:
        check_context(ctx(**over))
    assert str(said.value) == sentence


def test_the_grammars_refuse_the_same_inputs_as_before():
    for bad in ("org/name\r\ncommand: evil", "org/name\x00hidden", "- item", "", "~"):
        with pytest.raises(ValueError):
            check_context(ctx(shape=dataclasses.replace(fx.LLAMA_3_3_70B, model_id=bad)))
    with pytest.raises(ValueError, match="trust_remote_code field"):
        check_context(ctx(extra_args=("--trust-remote-code",)))
    with pytest.raises(ValueError, match="loads Python"):
        check_context(ctx(custom_command=("--tool-parser-plugin=x",)))
    with pytest.raises(ValueError, match="container image"):
        check_context(ctx(image="not an image"))
    with pytest.raises(ValueError, match="image must name"):
        check_context(ctx(image=""))
    with pytest.raises(ValueError, match="runtime_api_key"):
        check_context(ctx(runtime_api_key="has space"))
    with pytest.raises(ValueError, match="vLLM option"):
        check_context(ctx("sglang", engine_options=EngineOptions(prefix_caching=False)))
    # Every legitimate id form, including a local path and a quant tag.
    for good in (
        "TheBloke/Llama-2-7B-Chat-GGUF:Q4_K_M", "/data/models/x.gguf", "~/models/x", "org.name/m_v1.0",
    ):
        check_context(ctx(shape=dataclasses.replace(fx.LLAMA_3_3_70B, model_id=good)))


# --------------------------------------------------------------------------
# Multi-node
# --------------------------------------------------------------------------

RV = Rendezvous(master_addr="192.168.11.13", master_port=25000, dp_address="192.168.11.13", dp_rpc_port=13345)
HOSTS = ("192.168.11.13", "192.168.11.14")


def test_vllm_renders_torch_rendezvous_and_headless_off_the_head():
    c = ctx(plan=two_node_plan(), hosts=HOSTS, rendezvous=RV)
    head, worker = argv_of(c, 0), argv_of(c, 1)
    block = ["--nnodes", "2", "--node-rank", "0", "--master-addr", "192.168.11.13", "--master-port", "25000"]
    assert head[head.index("--nnodes"):head.index("--nnodes") + 8] == block
    assert "--headless" not in head
    assert worker[worker.index("--nnodes"):worker.index("--nnodes") + 9] == [
        *block[:3], "1", *block[4:], "--headless",
    ]
    # Each rank is one host: TP=2 across two nodes.
    assert head[head.index("--tensor-parallel-size") + 1] == "2"
    for rank in (0, 1):
        env = engine_module("vllm").env(c, rank)
        assert env["NCCL_SOCKET_IFNAME"] == IFACE_SENTINEL
        assert env["GLOO_SOCKET_IFNAME"] == IFACE_SENTINEL
        assert env["NCCL_CUMEM_ENABLE"] == "0" and env["OMP_NUM_THREADS"] == "4"
    # A single host renders none of it and none of the env.
    solo = argv_of(ctx())
    assert "--nnodes" not in solo
    assert "NCCL_SOCKET_IFNAME" not in engine_module("vllm").env(ctx(), 0)


def test_vllm_data_parallel_replicas_each_get_their_own_master_and_one_dp_coordinator():
    hosts = ("10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4")
    rv = Rendezvous("10.0.0.1", 25000, "10.0.0.1", 13345)
    c = ctx(plan=two_node_plan(dp=2, nodes=4), hosts=hosts, rendezvous=rv)
    r2 = argv_of(c, 2)
    assert r2[r2.index("--nnodes"):r2.index("--nnodes") + 8] == [
        "--nnodes", "2", "--node-rank", "0", "--master-addr", "10.0.0.3", "--master-port", "25000",
    ]
    assert "--headless" not in r2
    assert r2[r2.index("--data-parallel-size"):r2.index("--data-parallel-size") + 8] == [
        "--data-parallel-size", "2", "--data-parallel-rank", "1",
        "--data-parallel-address", "10.0.0.1", "--data-parallel-rpc-port", "13345",
    ]
    r3 = argv_of(c, 3)
    assert "--headless" in r3 and r3[r3.index("--data-parallel-rank") + 1] == "1"
    # Pure DP over two hosts: no torch rendezvous at all, DP flags only.
    pure = argv_of(ctx(plan=two_node_plan(dp=2, nodes=2), hosts=HOSTS, rendezvous=RV), 1)
    assert "--nnodes" not in pure and pure[pure.index("--data-parallel-rank") + 1] == "1"


def test_sglang_renders_its_own_dist_init_addr_on_every_rank():
    c = ctx("sglang", plan=two_node_plan(), hosts=HOSTS, rendezvous=RV)
    for rank in (0, 1):
        out = argv_of(c, rank)
        i = out.index("--nnodes")
        assert out[i:i + 6] == [
            "--nnodes", "2", "--node-rank", str(rank), "--dist-init-addr", "192.168.11.13:25000",
        ]
        assert "--headless" not in out and "--master-port" not in out
    assert engine_module("sglang").env(c, 1)["NCCL_SOCKET_IFNAME"] == IFACE_SENTINEL


def test_sglang_refuses_expert_parallel_over_single_host_replicas():
    """One host per replica gets no rendezvous: each is a lone server holding
    every expert, where the gate priced 1/EP of them."""
    pure_dp = two_node_plan(dp=2, nodes=2)
    engine_module("sglang").argv(ctx("sglang", plan=pure_dp, hosts=HOSTS, rendezvous=RV), 0)
    with_ep = dataclasses.replace(pure_dp, expert_parallel=2)
    with pytest.raises(ValueError, match="every expert"):
        engine_module("sglang").argv(ctx("sglang", plan=with_ep, hosts=HOSTS, rendezvous=RV), 0)


def test_several_hosts_without_a_rendezvous_or_in_an_uneven_split_are_refused():
    with pytest.raises(ValueError, match="rendezvous"):
        engine_module("vllm").argv(ctx(plan=two_node_plan(), hosts=HOSTS), 0)
    with pytest.raises(ValueError, match="data-parallel replicas"):
        engine_module("vllm").argv(
            ctx(plan=two_node_plan(dp=2, nodes=2), hosts=HOSTS + ("10.0.0.9",), rendezvous=RV), 0
        )


# --------------------------------------------------------------------------
# The environment and the cache
# --------------------------------------------------------------------------


def test_cache_env_is_keyed_by_engine_version_then_model():
    vllm, sglang, tts, llama = (spec_for(n) for n in ("vllm", "sglang", "tts", "llamacpp"))
    assert dict(cache_env_for(vllm, "Org/Model-A", "0.11.0")) == {
        "VLLM_CACHE_ROOT": RUNTIME_CACHE_DIR + "/vllm/0.11.0/org-model-a",
    }
    assert dict(cache_env_for(vllm, "Org/Model-A", "")) == {
        "VLLM_CACHE_ROOT": RUNTIME_CACHE_DIR + "/vllm/unpinned/org-model-a",
    }
    assert dict(cache_env_for(sglang, "a/b", "0.5.9")) == {
        "TORCHINDUCTOR_CACHE_DIR": RUNTIME_CACHE_DIR + "/sglang/0.5.9/inductor/a-b",
        "TRITON_CACHE_DIR": RUNTIME_CACHE_DIR + "/sglang/0.5.9/triton/a-b",
        "SGLANG_CACHE_DIR": RUNTIME_CACHE_DIR + "/sglang/0.5.9/cache/a-b",
        # nvcc-built sgl_kernel_jit_* modules: ~3.5 min a launch when cold.
        "SGLANG_JIT_CACHE_DIR": RUNTIME_CACHE_DIR + "/sglang/0.5.9/jit/a-b",
    }
    # Data, not compiled artifacts: a GGUF llama.cpp downloaded and a voice
    # clip the operator recorded are wanted under the next build too, so a
    # pin change must not move them. Unversioned, and the same for any model.
    assert dict(cache_env_for(llama, "a/b", "b6000")) == dict(cache_env_for(llama, "c/d", "")) == {
        "LLAMA_CACHE": RUNTIME_CACHE_DIR + "/llamacpp",
    }
    assert dict(cache_env_for(tts, "a/b", "0.11.0")) == {
        "DERATE_TTS_VOICE_DIR": RUNTIME_CACHE_DIR + "/voices",
    }


def test_env_carries_the_measured_nccl_settings_over_the_defaults():
    c = ctx(
        plan=two_node_plan(), hosts=HOSTS, rendezvous=RV,
        nccl_env=(("NCCL_MAX_NCHANNELS", "2"), ("NCCL_SOCKET_IFNAME", "enp1s0f0")),
        runtime_api_key=KEY,
    )
    env = engine_module("vllm").env(c, 0)
    assert env["NCCL_MAX_NCHANNELS"] == "2"
    assert env["NCCL_SOCKET_IFNAME"] == "enp1s0f0"
    assert env["VLLM_API_KEY"] == KEY
    assert env["VLLM_CACHE_ROOT"].endswith("/vllm/0.11.0/meta-llama-llama-3-3-70b-instruct")


# --------------------------------------------------------------------------
# render(): the WorkloadStart
# --------------------------------------------------------------------------


def test_render_builds_the_start_off_the_spec_and_binds_the_port_on_rank_zero_only():
    plan = dataclasses.replace(two_node_plan(), gpu_ids=(0, 2))
    c = ctx(plan=plan, hosts=HOSTS, rendezvous=RV, runtime_api_key=KEY)
    head = render(c, 0)
    worker = render(c, 1)
    assert isinstance(head, WorkloadStart)
    assert (head.workload_id, head.deployment_id, head.engine, head.engine_version, head.image) == (
        "dw-0123456789ab", "dep-1", "vllm", "0.11.0", "ghcr.io/example/engine:1.0",
    )
    assert head.port == 8100 and worker.port is None
    assert head.rank == 0 and worker.rank == 1
    assert head.gpu_ids == (0, 2)
    assert head.needs_gpu is True and head.shm_size == "32g" and head.path_env is None
    assert head.mount_hf_cache is True and head.ephemeral is False
    assert dict(head.env)["VLLM_API_KEY"] == KEY
    assert head.argv == tuple(engine_module("vllm").argv(c, 0))
    assert "--headless" in worker.argv
    llama = render(ctx("llamacpp"), 0)
    assert llama.needs_gpu is False and llama.shm_size == "2g"
    assert llama.path_env == "/app:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    assert llama.gpu_ids is None


def test_render_runs_check_context_first():
    with pytest.raises(ValueError, match="mutually exclusive"):
        render(ctx(extra_args=("--a",), custom_command=("--b",)), 0)


# --------------------------------------------------------------------------
# RENDERED_FLAGS covers everything above
# --------------------------------------------------------------------------


def test_engine_option_flags_is_exactly_what_the_items_function_emits():
    everything = EngineOptions(
        reasoning_parser=sorted(flags.VLLM_REASONING_PARSERS)[0],
        tool_call_parser=sorted(flags.VLLM_TOOL_CALL_PARSERS)[0],
        prefix_caching=True,
        max_num_batched_tokens=2048,
        async_scheduling=True,
        limit_mm_per_prompt=(("image", 2),),
        mm_processor_cache_gb=4.0,
        language_model_only=True,
        rope_factor=2.0,
        rope_theta=10000.0,
        generation_overrides=(("temperature", 0.7),),
        cpu_offload_gb=6.0,
        cpu_offload_experts=True,
        kv_offload_gb=8.0,
    )
    rendered = {
        f for f, _ in flags._engine_option_items(everything, original_window=4096)
    } | {"--no-enable-prefix-caching"}
    assert rendered == set(ENGINE_OPTION_FLAGS)
    # Every field is covered by that construction, so a new field has to
    # show up here before it can render anywhere.
    assert flags.engine_options_set_fields(everything) == [
        f.name for f in dataclasses.fields(EngineOptions) if f.name not in ("env", "functions")
    ]
    assert set(ENGINE_OPTION_FLAGS) <= set(engine_module("vllm").RENDERED_FLAGS)
    # SGLang takes the two parsers and nothing else of vLLM's set.
    assert set(ENGINE_OPTION_FLAGS) & set(engine_module("sglang").RENDERED_FLAGS) == {
        "--reasoning-parser", "--tool-call-parser"}


def test_every_flag_any_case_rendered_is_in_that_engines_rendered_flags():
    # Runs last by position: pytest collects in file order, and RENDERED is
    # filled by every argv_of() above. The safety flags in custom_command and
    # extra_args are the operator's and deliberately not in the list.
    operator_text = {"--seed", "--max-model-len", "--threads", "--port", "--a", "--b", "--x"}
    assert len(RENDERED) > 20
    for engine in SUPPORTED:
        allowed = set(engine_module(engine).RENDERED_FLAGS)
        seen = {
            tok for name, argv in RENDERED if name == engine
            for tok in argv[len(spec_for(engine).binary):] if tok.startswith("-")
        }
        assert seen - operator_text <= allowed, (engine, sorted(seen - operator_text - allowed))
    assert engine_module("vllm").RENDERED_FLAGS[:3] == ("--host", "--port", "--served-model-name")
