"""vLLM. The default engine, and the only one whose speculative decoding
the fit gate knows how to price.
"""

from __future__ import annotations

from ..spec import (
    ALL_ENGINE_OPTIONS,
    RUNTIME_CACHE_DIR,
    ContainerDefaults,
    EngineSpec,
    Markers,
    MultiNode,
)
from .functions import FUNCTIONS


#: Read off real launches of the pinned image. `loading` is the checkpoint
#: loader; `starting` begins with "Loading weights took", which announces
#: that loading FINISHED and so belongs to what comes next -- the compile,
#: capture and KV profile that are minutes on a cold cache and were the least
#: visible part of the whole launch.
#:
#: The four `fatal` lines are verified terminal in the shipped image: the
#: first two are logged in `run_engine_core`'s except block, one line above
#: `raise e`; the third is the RuntimeError the API server raises when the
#: core process is gone; the fourth is not a message but the CLI entrypoint's
#: own frame (`sys.exit(main())` in `/usr/local/bin/vllm`), which a config
#: error caught nowhere else unwinds back to -- what a launch whose
#: `max_model_len` exceeded the model's own `max_position_embeddings`
#: printed, before `EngineCore` ever forked, so none of the first three fired.
#:
#: `shards_re` reads the loader's own `5/11`
#: (`Loading safetensors checkpoint shards:  45% Completed | 5/11 [...]`).
#: The lookbehind keeps the count starting at the beginning of a digit run:
#: without it every position inside a long run is retried, which is quadratic
#: under the GIL on the coordinator's loop.
MARKERS = Markers(
    loading=(
        "Loading safetensors checkpoint shards",
        "Loading pt checkpoint shards",
        "Starting to load model",
    ),
    starting=(
        "Loading weights took",
        "Compiling a graph for compile range",
        "torch.compile",
        "Capturing CUDA graphs",
        "Capturing cudagraphs",
        "Available KV cache memory",
        "init engine",
        "Application startup complete",
        "Uvicorn running on",
    ),
    fatal=(
        "EngineCore failed to start.",
        "EngineCore encountered a fatal error.",
        "Engine core initialization failed.",
        'File "/usr/local/bin/vllm"',
    ),
    shards_re=r"checkpoint shards.*?(?<!\d)(\d+)\s*/\s*(\d+)",
)


# `docker/audio.Dockerfile` is one pip layer over the DGX Spark vLLM nightly;
# the renderer (`command.py` beside this file) starts `vllm serve` as the
# container's PID 1.
SPEC = EngineSpec(
    name="vllm",
    default_image_env="DERATE_VLLM_IMAGE",
    # Not the upstream image, and the difference is one pip layer over
    # exactly it (docker/audio.Dockerfile). The upstream image cannot read
    # an audio file at all -- no torchcodec, no soundfile, no PyAV, no
    # system ffmpeg -- so a Whisper deployment launched from it comes up
    # READY, passes the health identity check, is offered on
    # /v1/audio/transcriptions, and refuses every upload with "Invalid or
    # unsupported audio file." Every gate in this project says that launch
    # is fine, because every one of them is asking a question the missing
    # decoder does not answer.
    #
    # A text deployment cannot tell the two images apart. Set
    # DERATE_VLLM_IMAGE to go back to upstream exactly.
    #
    # And one more layer over that: vllm-gguf-plugin (docker/vllm-gguf.Dockerfile),
    # because vLLM removed its own GGUF loader and derate's vLLM always reads a
    # GGUF. The GB10 catalog row, by digest: a Spark kept whatever an older
    # `:latest` pull left there, and served Qwen4 on none of those builds.
    default_image="ghcr.io/pizzaman213/derate/vllm-gguf:gb10@sha256:011deb92ae13b2694c4126927ed14a91cccb8ca45fa9af7c0004093e69907edf",
    # Built FROM a DGX Spark nightly (docker/audio.Dockerfile), so arm64 and
    # sm121 only; `releases.json` beside this file is where an x86 machine --
    # a discrete-GPU box joined to the cluster -- gets upstream vLLM instead,
    # which has no audio decoder (a Whisper launch there has the gap the
    # comment above describes; text is unaffected).
    expert_parallel_arg="--enable-expert-parallel",
    kv_cache_bytes_arg="--kv-cache-memory-bytes {kv_cache_memory_bytes}",
    kv_cache_dtype_arg="--kv-cache-dtype {kv_cache_dtype}",
    quantization_arg="--quantization {quantization}",
    speculative_config_arg="--speculative-config '{speculative_config}'",
    # Verified against the live image (vllm serve --help=enforce-eager /
    # --help=CompilationConfig, version 0.28.1rc1.dev462+g9ca97b28b):
    # --enforce-eager is a plain boolean (no value, also spelled
    # --no-enforce-eager) that "disables both torch.compile and CUDA
    # graphs", and --cudagraph-capture-sizes is its own top-level CLI
    # flag taking a space-separated list of ints -- not JSON, and no
    # --compilation-config blob needed.
    enforce_eager_arg="--enforce-eager",
    cudagraph_capture_sizes_arg="--cudagraph-capture-sizes {cudagraph_capture_sizes}",
    health_path="/health",
    # vLLM resolves VLLM_CACHE_ROOT to `~/.cache/vllm` (envs.py, read out
    # of the shipped image), and the container runs with `HOME=/tmp` and
    # nothing but the cache mounted. So torch.compile output, the Inductor cache
    # and the FlashInfer autotune cache were being written into the
    # container's own filesystem and destroyed with it -- every launch of
    # every model recompiled from cold, and that compile is the part of
    # "launching" that happens after the download, when a person watching
    # has already been told the slow part is over. One variable moves the
    # whole tree onto the one mount that survives.
    cache_env=(("VLLM_CACHE_ROOT", RUNTIME_CACHE_DIR + "/vllm"),),
    api_key_env="VLLM_API_KEY",
    revision_arg="--revision {revision} --code-revision {revision} --tokenizer-revision {revision}",
    cache_per_model=True,
    engine_options_supported=ALL_ENGINE_OPTIONS,
    binary=("vllm", "serve"),
    model_arg=None,
    tp_arg="--tensor-parallel-size",
    pp_arg="--pipeline-parallel-size",
    context_arg="--max-model-len",
    max_seqs_arg="--max-num-seqs",
    gpu_util_arg="--gpu-memory-utilization",
    # `--enable-prompt-tokens-details` makes vLLM report
    # `usage.prompt_tokens_details.cached_tokens`, which is the only
    # per-request figure for how much of a prompt the prefix cache served --
    # per-key telemetry reads it into `cache_read_tokens` /
    # `prefix_cache_hit_rate`, and without it every local row says
    # `cache_error: not_reported`. Read off the pinned image
    # (vllm/entrypoints/launchers/cli_args.py, `enable_prompt_tokens_details:
    # bool = False`); it changes the usage block and nothing about generation.
    fixed_args=("--enable-prompt-tokens-details",),
    # torch's own multi-node rendezvous. The two variables are what the
    # external launcher this replaced set on every rank of a vLLM cluster
    # (sparkrun 0.2.40, `get_cluster_env` in its runtimes/vllm_distributed.py):
    # NCCL_CUMEM_ENABLE=0 because cuMem allocation breaks IB registration on
    # this kernel, OMP_NUM_THREADS=4 so the torch CPU side does not fight the
    # engine for cores.
    multinode=MultiNode(
        "torch-nnodes", (("NCCL_CUMEM_ENABLE", "0"), ("OMP_NUM_THREADS", "4"))
    ),
    container=ContainerDefaults(shm_size="32g", needs_gpu=True),
    markers=MARKERS,
    version_probe="import vllm; print(vllm.__version__)",
    metrics_path="/metrics",
    functions=FUNCTIONS,
)


#: How to ask THIS image which flags it accepts. See
#: ``engines/flagcatalog.py`` for why it is asked rather than written down.
#:
#: Two things this has already taught us, both of which a hand-kept table would
#: have got wrong. The module keeps moving -- ``vllm.entrypoints.openai.cli_args``
#: became ``vllm.entrypoints.launchers.cli_args`` (the GB10 nightly), and
#: upstream v0.34.0 has it at ``vllm.entrypoints.common.cli_args`` -- so the
#: import is a ladder rather than a path, and a ladder with no rung left says
#: which modules it tried rather than dying on ``None.make_arg_parser``. And
#: ``nargs == 0`` is load-bearing next to the action class name: vLLM spells
#: its switches with a custom paired action (``--enforce-eager`` /
#: ``--no-enforce-eager``) whose class is in none of the obvious sets, so
#: reading only the class name records a switch as value-taking and lets
#: ``--enforce-eager=yes`` through.
#:
#: Needs a visible GPU even though it loads no model: vLLM builds this parser
#: through device-aware config and raises `Failed to infer device type`
#: without one.
FLAG_PROBE_NEEDS_GPU = True
FLAG_PROBE = r"""
import json, importlib
import vllm
mod = None
_LADDER = ("vllm.entrypoints.launchers.cli_args",
           "vllm.entrypoints.common.cli_args",
           "vllm.entrypoints.openai.cli_args")
for _name in _LADDER:
    try:
        mod = importlib.import_module(_name)
        break
    except Exception:
        continue
if mod is None or not hasattr(mod, "make_arg_parser"):
    raise SystemExit("no make_arg_parser in any of: " + ", ".join(_LADDER)
                     + " (vllm " + vllm.__version__ + ")")
try:
    from vllm.utils import FlexibleArgumentParser
except Exception:
    from vllm.utils.argparse_utils import FlexibleArgumentParser
p = mod.make_arg_parser(FlexibleArgumentParser())
NOVAL = {"_StoreTrueAction", "_StoreFalseAction", "_CountAction",
         "_HelpAction", "_VersionAction"}
APPEND = {"_AppendAction", "_AppendConstAction", "_ExtendAction"}
flags = []
for a in p._actions:
    if not a.option_strings:
        continue
    kind = type(a).__name__
    nargs = a.nargs if isinstance(a.nargs, str) else (
        None if a.nargs is None else int(a.nargs))
    flags.append({
        "names": [name for name, action in p._option_string_actions.items() if action is a],
        "takes_value": kind not in NOVAL and nargs != 0,
        "nargs": nargs,
        "choices": sorted(map(str, a.choices)) if a.choices else None,
        "repeatable": kind in APPEND,
    })
flags.sort(key=lambda f: f["names"][0])
print("derate-flagprobe:" + json.dumps(
    {"engine": "vllm", "version": vllm.__version__, "flags": flags}))
"""
