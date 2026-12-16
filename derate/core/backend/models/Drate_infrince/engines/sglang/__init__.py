"""SGLang. Reads its memory fraction against device FREE rather than device
TOTAL, which is the one thing about it that is not vLLM-shaped.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from backend.contracts import NodeProfile, is_discrete

from ..spec import RUNTIME_CACHE_DIR, ContainerDefaults, EngineSpec, Markers, MultiNode
from .functions import FUNCTIONS

#: Memory SGLang needs beyond its static pool on a discrete card. Measured
#: once, 2026-12-08, on an RTX 5090 (32 GB) serving
#: RadixArk/Qwen4-35B-A3B-NVFP4 + DFlash2 at 4 sequences: ~1.2 GB for graph
#: capture and DFlash's buffers (rounded up to the base), then prefill
#: working memory that grows with the prompt -- ~360 MiB at 5k tokens,
#: ~11 MiB per 1k after -- which is what killed a 90k prompt when 1.08 GB
#: was left. Charged at the deployment's context, the longest prompt it admits.
OUTSIDE_POOL_BYTES = 2 * 1024**3
OUTSIDE_POOL_BYTES_PER_TOKEN = 12 * 1024


class OutsidePool(NamedTuple):
    """What SGLang holds beyond the pool it is told to fill, on every rank: a
    fixed part and a part per token of context. Zero for every other launch."""

    fixed: int = 0
    per_token: int = 0

    def at(self, context: int) -> int:
        """The bytes at *context*, the deployment's longest admitted prompt."""
        return self.fixed + self.per_token * max(0, int(context))

    def kwargs(self) -> dict[str, int]:
        """As `FitRequest`, `GateCharges` and the searches name it."""
        return {"outside_pool_bytes": self.fixed, "outside_pool_bytes_per_token": self.per_token}


def outside_pool(runtime: str | None, nodes: Iterable[NodeProfile]) -> OutsidePool:
    """What this launch's engine holds beyond the pool it is told to fill.

    SGLang on discrete cards: SGLang sizes its pool as a share of each card's
    free memory, so every rank on a discrete card needs this much left beside
    it, however many cards the machine has or the plan uses -- and the launch
    caps the pool on every discrete node's cards (deploy/manager.py
    ``_sglang_discrete_share``). The fit gate charges it whenever the plan has
    a discrete card: on a plan that mixes in a GB10 that charges the GB10's
    ranks too, which costs them headroom and never approves a pool the
    launch then has to shrink. GB10 alone keeps the general utilization path,
    as measured there.
    """
    if runtime != "sglang" or not any(is_discrete(n) for n in nodes or ()):
        return OutsidePool()
    return OutsidePool(OUTSIDE_POOL_BYTES, OUTSIDE_POOL_BYTES_PER_TOKEN)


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
    #
    # SGLANG_JIT_CACHE_DIR is the expensive one. SGLang builds its own CUDA
    # kernels (`sgl_kernel_jit_*`) with nvcc on first use, into
    # ~/.cache/sglang/jit -- under HOME=/tmp, so every launch rebuilt them.
    # Measured on an RTX 5090 with Qwen4 + DFlash2: 13 modules, ~3.5 minutes,
    # paid by whichever step first runs the model (the FlashInfer autotune
    # pass, or with autotune off, CUDA graph capture: 211.8 s against 1.3 s).
    # It does NOT follow SGLANG_CACHE_DIR, so it is set on its own.
    #
    # SGLANG_CACHE_DIR is the rest: CUDA_CACHE_PATH (~570 MB of PTX JIT for
    # this model), the FlashInfer autotune JSON, CuTe AOT objects and the
    # FlashInfer workspace. SGLang only setdefaults the per-library variables
    # from it, so the two above still win for Inductor and Triton. On SM 12.x
    # (RTX 50-series, GB10) FlashInfer's newer tuner is not persisted by this
    # build whatever the directory -- the image enables its managed store for
    # SM 9.x/10.x only -- so some autotune time remains on those cards.
    cache_env=(
        ("TORCHINDUCTOR_CACHE_DIR", RUNTIME_CACHE_DIR + "/sglang/inductor"),
        ("TRITON_CACHE_DIR", RUNTIME_CACHE_DIR + "/sglang/triton"),
        ("SGLANG_CACHE_DIR", RUNTIME_CACHE_DIR + "/sglang/cache"),
        ("SGLANG_JIT_CACHE_DIR", RUNTIME_CACHE_DIR + "/sglang/jit"),
    ),
    api_key_env="SGLANG_API_KEY",
    api_key_arg="--api-key {api_key}",
    revision_arg="--revision {revision}",
    cache_per_model=True,
    # Its two parsers, rendered by `flags.render_engine_options` against
    # SGLang's own name lists; every other engine option is vLLM's.
    engine_options_supported=frozenset({"env", "reasoning_parser", "tool_call_parser"}),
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
    functions=FUNCTIONS,
)
