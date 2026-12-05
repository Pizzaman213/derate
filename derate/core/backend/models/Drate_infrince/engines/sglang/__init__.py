"""SGLang. Reads its memory fraction against device FREE rather than device
TOTAL, which is the one thing about it that is not vLLM-shaped.
"""

from __future__ import annotations

from ..spec import RUNTIME_CACHE_DIR, ContainerDefaults, EngineSpec, Markers, MultiNode


#: Thin, and deliberately so. Until 2026-09-10 no sglang container had ever
#: been launched on a box that could watch one die, and the two `fatal`
#: lines are what a solo launch of Qwen/Qwen3-0.6B against
#: scitrera/dgx-spark-sglang:0.5.9-t5 printed on its way out: the engine
#: crashed in `init_memory_pool` (`RuntimeError: Not enough memory. Please
#: try to increase --mem-fraction-static.`) and the deployment sat at
#: `state=launching, last_error=None` for the full timeout because nothing
#: matched a line it printed. "Received sigquit from a child process. It
#: usually means the child failed." is sglang's top-level process saying one
#: of its workers died -- general to WHICH and WHY; "Scheduler hit an
#: exception:" is narrower and fires first when it is the scheduler.
#:
#: Read off `tests/Drate_infrince_data/engine_logs/sglang.log` (the pinned
#: image serving Qwen2.5-0.5B-Instruct, 2026-12-04): SGLang shares vLLM's
#: `Loading safetensors checkpoint shards` bar and brackets it with its own
#: `Load weight begin` / `Load weight end`; graph capture is `Capture cuda
#: graph begin` (vLLM's is `Capturing CUDA graphs`); the ready line is
#: `The server is fired up and ready to roll!`, after uvicorn's own.
MARKERS = Markers(
    loading=("Load weight begin", "Loading safetensors checkpoint shards"),
    starting=(
        "Load weight end",
        "Capture cuda graph begin",
        "Uvicorn running on",
        "The server is fired up and ready to roll",
    ),
    fatal=(
        "Received sigquit from a child process",
        "Scheduler hit an exception:",
    ),
    shards_re=r"checkpoint shards.*?(?<!\d)(\d+)\s*/\s*(\d+)",
)


SPEC = EngineSpec(
    name="sglang",
    default_image_env="DERATE_SGLANG_IMAGE",
    # Digest-pinned 2026-11-18 (`docker buildx imagetools inspect`): a tag
    # on Docker Hub can be re-pushed, a digest cannot. Bump both together.
    default_image="scitrera/dgx-spark-sglang:0.5.9-t5@sha256:a055011be7feb2e43ad8dbc365e3903f869c63b992864691f7edf83015bb941d",
    expert_parallel_arg="--enable-ep-moe",
    # SGLang spells this the same way vLLM does -- one --quantization
    # flag taking a scheme name. Unlike --speculative-algorithm above,
    # there is no shape difference to reverse-engineer.
    quantization_arg="--quantization {quantization}",
    # Absent on purpose, and not because SGLang cannot do this. It spells
    # the same concept as a set of separate flags
    # (--speculative-algorithm/--speculative-num-steps/...) rather than one
    # JSON object, so the rendered flag would be a different shape -- and the
    # pinned SGLang image is not on the box this was written on, exactly as
    # the cache_env note below says. Writing one from the documentation
    # would be a claim about somebody else's argparse table that nothing
    # here has run. A None means the fit gate still prices speculative
    # decoding for this runtime and the launch path refuses it, which is the
    # honest pair.
    speculative_config_arg=None,
    # Absent for the same reason speculative_config_arg is: SGLang has
    # its own graph-capture controls (--disable-cuda-graph, plus
    # batch-size-keyed capture rather than an arbitrary size list), a
    # different shape from the pair in `vllm.py`, and this exact pairing has
    # not been checked against the image the way the cache_env below now
    # has been. A None means the launch path falls back to this
    # runtime's own default graph behavior rather than silently ignoring
    # what was asked for -- see graph_capture_refusal.
    enforce_eager_arg=None,
    cudagraph_capture_sizes_arg=None,
    health_path="/health",
    # torch's own cache variables rather than an SGLang one. Verified
    # 2026-09-10 against `scitrera/dgx-spark-sglang:0.5.12` (the pinned
    # default is 0.5.9-t5; that exact tag was not launched) by running a
    # real derate launch, sending it a chat completion, and reading the
    # host side of the one bind mount afterward. TRITON_CACHE_DIR holds
    # real compiled kernels (`.cubin`/`.ptx`/`.so`, e.g.
    # `create_flashinfer_kv_indices_triton.*`) that survive the
    # container being removed -- confirmed, not assumed.
    # TORCHINDUCTOR_CACHE_DIR is correctly pointed but stays empty: the
    # renderer never passes `--enable-torch-compile`, so SGLang's default
    # path never calls Inductor at all, only Triton JIT. Both env vars
    # are still worth setting -- Triton compiles unconditionally and
    # would otherwise recompile from cold under `HOME=/tmp` on every
    # launch, exactly as vLLM's did before `VLLM_CACHE_ROOT` was set.
    cache_env=(
        ("TORCHINDUCTOR_CACHE_DIR", RUNTIME_CACHE_DIR + "/sglang/inductor"),
        ("TRITON_CACHE_DIR", RUNTIME_CACHE_DIR + "/sglang/triton"),
    ),
    api_key_env="SGLANG_API_KEY",
    api_key_arg="--api-key {api_key}",
    revision_arg="--revision {revision}",
    cache_per_model=True,
    binary=("python3", "-m", "sglang.launch_server"),
    model_arg="--model-path",
    tp_arg="--tp-size",
    pp_arg="--pp-size",
    context_arg="--context-length",
    max_seqs_arg="--max-running-requests",
    gpu_util_arg="--mem-fraction-static",
    # /metrics is off by default in sglang (vllm serves it unasked); L6 and
    # the metrics scrape read it, so every launch turns it on.
    fixed_args=("--enable-metrics",),
    # SGLang's own rendezvous: `--nnodes/--node-rank/--dist-init-addr` on
    # every rank, no `--headless`, no torch master port.
    multinode=MultiNode("sglang-dist", ()),
    container=ContainerDefaults(shm_size="32g", needs_gpu=True),
    markers=MARKERS,
    version_probe="import sglang; print(sglang.__version__)",
    metrics_path="/metrics",
)
