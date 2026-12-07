"""The CPU runtime: what reaches llama-server, and what comes back.

Sibling to `test_tts_runtime.py`, and here for the same reason that file gives:
a runtime is a set of seams between this control plane and somebody else's
program, every seam is a string, and nothing type-checks a string. What is
different about this one is that the program on the other side runs on a
machine with no GPU, so it also has to be the first runtime whose PLACEMENT is
a decision rather than an assumption.

Every literal asserted below was read off the pinned image rather than written
from documentation -- `ghcr.io/ggml-org/llama.cpp:server`, version 0.4.0-dev
build 10902, aarch64, 2026-09-11. Where a test cites an observation it says
which one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.contracts import (
    DeviceClass,
    ModelShape,
    NodeProfile,
    ParallelismKind,
    ParallelismPlan,
)
from backend.models.Drate_infrince.command import render
from backend.models.Drate_infrince.container import create_args, env_file
from backend.models.deploy.adopt import parse_serve_command
from backend.models.Drate_infrince.engines import ENGINES, SUPPORTED, spec_for
from backend.models.Drate_infrince.flags import (
    is_hub_gguf_blob,
    llamacpp_model_refusal,
    placement_refusal,
    sharding_refusal,
)
from tests.unit.fakes import GGUF_CONTAINER_PATH, launch_ctx

GGUF_REF = "hf://unsloth/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M.gguf"
#: The SAME blob as GGUF_REF, spelled the way it comes back out of a resolve.
#: `ModelResolver.resolve_gguf_full` sets `name = f"{repo}/{filename}"`, so the
#: scheme is gone by the time `manager.launch` and the renderer see it -- and
#: both of them are what call the two functions below.
RESOLVED_GGUF_REF = "unsloth/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_K_M.gguf"


def _shape(model_id: str = GGUF_REF) -> ModelShape:
    return ModelShape(
        model_id=model_id,
        num_layers=28,
        hidden_size=1024,
        num_attention_heads=16,
        num_kv_heads=8,
        vocab_size=151936,
        total_params=600_000_000,
        dtype="q4_k_m",
    )


def _plan(nodes: list[str] | None = None, tp: int = 1, pp: int = 1) -> ParallelismPlan:
    return ParallelismPlan(
        kind=ParallelismKind.SINGLE_NODE,
        tensor_parallel=tp,
        pipeline_parallel=pp,
        expert_parallel=1,
        data_parallel=1,
        node_ids=nodes or ["connor-pi"],
        reason="one machine holds it",
        measured_link_gbps=None,
        rejected=[],
    )


def _start(*, context: int = 4096, seqs: int = 2, **kw):
    return render(
        launch_ctx(
            "llamacpp",
            shape=_shape(kw.pop("model_id", RESOLVED_GGUF_REF)),
            plan=kw.pop("plan", _plan()),
            context_length=context,
            max_concurrent_seqs=seqs,
            served_name="qwen3-0.6b",
            **kw,
        ),
        0,
    )


def _argv(**kw) -> list[str]:
    return list(_start(**kw).argv)


# ---- the runtime exists, once ------------------------------------------------


def test_the_runtime_is_registered_under_one_name():
    assert "llamacpp" in SUPPORTED
    assert spec_for("llamacpp").binary == ("llama-server",)


# ---- the context trap --------------------------------------------------------


def test_the_context_flag_carries_the_whole_pool_not_one_sequence():
    """The quietest failure available in this runtime, and the reason
    `EngineSpec.context_is_shared_pool` exists.

    llama.cpp divides `--ctx-size` by its slot count. Measured on the pinned
    image: `--ctx-size 2048 --parallel 2` prints `n_slots = 2, n_ctx_slot =
    1024`, and `--ctx-size 8192 --parallel 4` prints `n_ctx_slot = 2048`.
    derate's `context_length` is the per-sequence number -- it is what the fit
    gate approves and what the Verdict card puts on screen -- so handing the
    flag that number directly would serve every request a FRACTION of the
    approved window, with nothing anywhere saying so.

    Nothing errors when this is wrong. The launch comes up READY and the
    deployment record, the card and the gate all agree with each other and
    disagree with the server.
    """
    argv = _argv(context=4096, seqs=2)
    assert argv[argv.index("--ctx-size") + 1] == "8192"
    assert argv[argv.index("--parallel") + 1] == "2"


@pytest.mark.parametrize("context,seqs", [(4096, 1), (8192, 4), (1024, 16)])
def test_the_pool_round_trips_through_adoption(context, seqs):
    """The other half of the same fact, and the one a restart depends on.

    `deploy/adopt.py` rebuilds a Deployment from a running container's command
    line. Reading `--ctx-size` back as the context would report a window twice
    (or sixteen times) the one being served, and the fit record rebuilt from it
    would be priced against that.
    """
    adopted = parse_serve_command(" ".join(_argv(context=context, seqs=seqs)))
    assert adopted is not None
    assert adopted.runtime == "llamacpp"
    assert adopted.context_length == context
    assert adopted.max_concurrent_seqs == seqs


def test_adoption_reads_the_model_from_either_spelling_of_the_flag():
    """The launcher renders `-m <container path>` once the node's weights job
    has placed the file; a container somebody started by hand may carry
    `-hf <repo>`. The parser has to find both -- otherwise a llama.cpp
    deployment becomes unadoptable the moment the control plane restarts."""
    base = (
        "llama-server {model} --alias q --host 0.0.0.0 --port 8100 "
        "--ctx-size 4096 --parallel 1 --n-gpu-layers 0 --jinja --no-webui"
    )
    by_repo = parse_serve_command(base.replace("{model}", "-hf owner/repo-GGUF:Q4_K_M"))
    by_path = parse_serve_command(base.replace("{model}", "-m /cache/huggingface/x.gguf"))

    assert by_repo is not None and by_repo.model_id == "owner/repo-GGUF:Q4_K_M"
    assert by_path is not None and by_path.model_id == "/cache/huggingface/x.gguf"


def test_a_short_flag_is_not_matched_inside_a_long_one():
    """`-m` must miss `--model`, `--max-model-len` and `--no-webui`. A plain
    substring search finds all three, and would adopt a vLLM container as a
    llama.cpp one with a nonsense model id."""
    vllm = (
        "vllm serve meta-llama/Llama-3.1-8B --served-model-name x --port 8100 "
        "--max-model-len 4096"
    )
    adopted = parse_serve_command(vllm)
    assert adopted is not None and adopted.runtime == "vllm"


# ---- the container itself ----------------------------------------------------


def test_the_start_asks_for_no_gpu_and_finds_the_binary_in_the_image_derate_defaults_to():
    """Two `docker create` facts, and one of them is fatal.

    `--gpus` is a `docker create` that FAILS on a machine with no NVIDIA
    runtime, not a flag that is merely wasted there, so the llamacpp start
    says `needs_gpu=False` and the executor emits none. And derate does not
    use the CUDA-linked DGX Spark llama.cpp image -- it cannot run on the
    machines this runtime exists for -- so the binary is the upstream CPU
    build's `/app/llama-server`, which is the image ENTRYPOINT and is NOT on
    PATH; the executor replaces every image's entrypoint with the engine's
    own argv[0], so a bare `llama-server` resolves against PATH alone and dies
    with `llama-server: not found` unless `/app` is on it. Prepending rather
    than hardcoding an absolute path keeps DERATE_LLAMACPP_IMAGE pointed at
    a CUDA image working, where the binary is at /usr/local/bin.
    """
    start = _start()
    assert start.needs_gpu is False
    assert start.path_env is not None and start.path_env.startswith("/app:")
    args = create_args(start, hf_cache_root=Path("/cache"), uid_gid=(1000, 1000), infiniband=False)
    assert "--gpus" not in args
    assert args[args.index("--entrypoint") + 1] == "llama-server"
    assert b"PATH=/app:" in env_file(start)


def test_the_command_names_no_flag_the_binary_does_not_take():
    """llama-server EXITS on an unrecognised argument rather than ignoring it,
    so a flag borrowed from another runtime's renderer is a launch that dies
    at argv parsing. These four are the ones a copy-paste would bring."""
    argv = _argv()
    for absent in (
        "--gpu-memory-utilization",
        "--tensor-parallel-size",
        "--served-model-name",
        "--trust-remote-code",
    ):
        assert absent not in argv, absent
    # And the one it does spell differently.
    assert argv[argv.index("--alias") + 1] == "qwen3-0.6b"


def test_the_served_name_flag_is_per_runtime_and_reaches_a_custom_command():
    """The renderer appends host, port and the served name to an operator's
    own command. It used to write all three literally, justified by every
    runtime taking them under the same names -- true of three runtimes and
    false of this one."""
    argv = _argv(custom_command=("--foo", "1"))
    assert "--alias" in argv
    assert "--served-model-name" not in argv


# ---- the model id ------------------------------------------------------------


def test_the_container_path_is_what_lands_in_the_argv():
    """The node's weights job places the GGUF; the launcher hands the
    renderer its container-side path, and that -- never the `hf://`
    reference -- is what follows `-m`."""
    argv = _argv()
    assert argv[argv.index("-m") + 1] == GGUF_CONTAINER_PATH
    assert not any("hf://" in token for token in argv)


def test_a_local_gguf_path_is_refused_rather_than_launched():
    """It resolves here and names nothing on the node the container starts on,
    which is the whole point of a CPU runtime: that node is somewhere else."""
    refusal = llamacpp_model_refusal("llamacpp", "/home/somebody/models/x.gguf")
    assert refusal and "repository" in refusal
    # And the refusal is this runtime's, not a general rule: the other three
    # launch onto machines a model is downloaded to first.
    assert llamacpp_model_refusal("vllm", "/home/somebody/models/x.gguf") is None
    assert llamacpp_model_refusal("llamacpp", GGUF_REF) is None
    # Relative and home-anchored paths are paths too, and neither carries a
    # scheme to tell them apart from a hub reference.
    for local in ("./x.gguf", "../models/x.gguf", "~/models/x.gguf"):
        assert llamacpp_model_refusal("llamacpp", local), local


def test_a_resolved_hub_gguf_is_not_mistaken_for_a_local_path():
    """The refusal above reads "does this end in .gguf and lack a scheme", and
    a RESOLVED hub blob answers yes to both -- `manager.launch` passes
    `shape.model_id`, and the resolver drops the scheme. So every legitimate
    hub GGUF was refused as a file on the coordinator, which is the opposite of
    what the refusal is for and the first thing that fires on a llamacpp
    launch. `is_hub_gguf_blob` is the distinction; it is narrow on purpose,
    because the thing it must not swallow is a genuine local path."""
    assert llamacpp_model_refusal("llamacpp", RESOLVED_GGUF_REF) is None
    assert is_hub_gguf_blob(RESOLVED_GGUF_REF)
    # A path that also ends in .gguf and also has three segments, but is a
    # path. The leading sigil is what separates them.
    assert not is_hub_gguf_blob("/home/somebody/models/x.gguf")
    assert not is_hub_gguf_blob("./a/b/x.gguf")
    # Two-segment repository spellings are not blobs and must pass through
    # this predicate untouched.
    assert not is_hub_gguf_blob("unsloth/Qwen3-0.6B-GGUF:Q4_K_M")
    assert not is_hub_gguf_blob("meta-llama/Llama-3.1-8B")


# ---- placement ---------------------------------------------------------------


PI = NodeProfile(
    node_id="connor-pi",
    hostname="connor-pi",
    address="10.0.0.9",
    device_class=DeviceClass.CPU,
    gpu_name="",
    gpu_count=0,
    total_memory=0,
    addressable_memory=0,
    memory_bandwidth_gbps=0.0,
    compute_capability="",
    driver_version="",
)


def test_a_gpu_runtime_is_refused_on_a_machine_with_no_gpu():
    refusal = placement_refusal("vllm", PI.node_id, PI.addressable_memory, None)
    assert refusal and "no addressable GPU memory" in refusal


def test_a_cpu_runtime_is_refused_on_a_machine_that_has_a_gpu():
    """Both directions are refusals, which is the half a single
    `addressable_memory > 0` test cannot express.

    And the REASON is asserted, not just the refusal, because the tempting
    reason is the wrong one. "llama.cpp would not use the GPU" is a preference,
    and a preference is not grounds for a refusal in this project -- it would
    run on a Spark's CPU perfectly well, just slowly, and nothing would break.

    What derate cannot do is budget it there. `registry.allocatable_bytes`
    returns host memory only for `DeviceClass.CPU` and a GPU figure for every
    other class, so the fit gate would compare a host-RAM demand against a GPU
    number -- wrong in both directions, able to approve a launch that exhausts
    RAM as easily as refuse one that would have fitted.
    """
    refusal = placement_refusal("llamacpp", "spark-01", 120 * 1024**3, None)
    assert refusal and "vllm" in refusal
    # The mechanism, not the preference.
    assert "host RAM" in refusal
    assert "wrong pool" in refusal
    assert "would not use" not in refusal


def test_a_cpu_runtime_refuses_a_machine_nothing_has_measured():
    """The one place in derate where a missing live reading refuses instead of
    degrading, and it does so because degrading would mean fabricating.

    A GPU node with no sample falls back to its nameplate, which describes a
    real device. A CPU node has no nameplate -- `addressable_memory` is 0 and
    always will be -- so there is nothing to fall back to.
    """
    refusal = placement_refusal("llamacpp", PI.node_id, 0, None)
    assert refusal and "measured" in refusal

    # With a reading, it is a serving node like any other.
    assert placement_refusal("llamacpp", PI.node_id, 0, 5 * 1024**3) is None


def test_it_refuses_to_shard_rather_than_launching_one_rank_of_two():
    """`shards=False` is a claim about what has been verified, not about what
    llama.cpp can do -- it has an RPC mode that spans machines and nothing here
    has run it. Either way a plan above one rank must not launch."""
    assert sharding_refusal("llamacpp", 2, 1, 1, 1) is not None
    assert sharding_refusal("llamacpp", 1, 1, 1, 1) is None


# ---- what it cannot be told --------------------------------------------------


def test_every_knob_it_cannot_take_refuses_rather_than_being_dropped():
    """A flag the engine's table does not have could be dropped in silence.
    For most flags that is merely wasteful; for these the FIT GATE has already
    priced the launch at the value being dropped, so the caller has been handed
    a verdict computed against something that will not happen."""
    spec = spec_for("llamacpp")
    for field in (
        "kv_cache_dtype_arg",
        "quantization_arg",
        "speculative_config_arg",
        "enforce_eager_arg",
        "cudagraph_capture_sizes_arg",
        "kv_cache_bytes_arg",
        "expert_parallel_arg",
    ):
        assert getattr(spec, field) is None, field


def test_its_cache_is_pointed_at_the_one_writable_mount():
    """Without this every launch re-downloads the GGUF into a container that is
    removed on exit. The env file is the only channel that reaches a launched
    container, and the cache is its one writable mount."""
    spec = spec_for("llamacpp")
    assert dict(spec.cache_env)["LLAMA_CACHE"].startswith(
        "/cache/huggingface/derate-runtime-cache"
    )


def test_the_flags_table_and_the_resolver_table_know_the_same_runtimes():
    """`tests/unit/test_single_source.py` holds this too, through the contracts
    manifest. Asserted here as well because the failure it prevents is specific
    and silent: a runtime the launcher can start and the resolver has never
    heard of answers `unknown runtime` for every model."""
    from backend.models.resolver.support import RUNTIMES as RESOLVER_RUNTIMES

    assert set(ENGINES) == set(RESOLVER_RUNTIMES)
