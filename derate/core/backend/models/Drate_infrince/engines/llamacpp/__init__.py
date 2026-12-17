"""llama.cpp. The only host-memory engine: it spends RAM rather than VRAM,
and its ``--ctx-size`` is a SHARED pool, not a per-sequence window.
"""

from __future__ import annotations

from ..spec import RUNTIME_CACHE_DIR, ContainerDefaults, EngineSpec, Markers
from .functions import FUNCTIONS


# Every flag below was read off `llama-server --help` in the pinned image
# (`ghcr.io/ggml-org/llama.cpp:server`, version 0.4.0-dev build 10902, aarch64)
# rather than from documentation, and the spellings are its own:
# `-m <path>`, `-a/--alias`, `-c/--ctx-size`, `-np/--parallel`,
# `-ngl/--n-gpu-layers`. The notes on each live beside the field that
# carries it in `SPEC` below.


#: Read off a real launch rather than written from the source:
#: `ghcr.io/ggml-org/llama.cpp:server` (0.4.0-dev, build 10902, aarch64)
#: serving unsloth/Qwen3-0.6B-GGUF:Q4_K_M on this box, 2026-09-11. Its log is
#: prefixed with a timestamp and a severity (`0.06.717.405 I srv
#: llama_server: model loaded`), so every marker is matched anywhere in the
#: line. "model loaded" says loading FINISHED, so it is a `starting` marker;
#: there is very little after it for this runtime -- no compile, no graph
#: capture -- which is why a llama.cpp launch goes from `loading` to a port
#: that answers in about a second.
#:
#: The `fatal` line was produced rather than predicted: running the pinned
#: image with `-m /nope/missing.gguf` prints ten lines of increasingly general
#: failure and ends with this one, immediately before the process exits. It
#: matters more here than for the CUDA runtimes, because a launch that is not
#: going to answer has already decided that by the time the first log read
#: happens, and without it would be watched for the full READY_TIMEOUT_S.
#:
#: The source tag between the severity and the message is NOT part of any
#: marker. Build 10902 printed `srv  llama_server: model loaded`; the image
#: pulled on 2026-12-04 prints `srv  server_run_i: model loaded` and
#: `srv  server_on_li: listening on` for the same two events, and the markers
#: anchored on `llama_server:` stopped matching while the server behaved
#: exactly as before. The message text is what has held across builds
#: (`tests/Drate_infrince_data/engine_logs/llamacpp.log` is the newer capture).
MARKERS = Markers(
    loading=("load_model: loading model",),
    starting=(
        ": model loaded",
        "load_model: initializing",
        ": listening on http",
    ),
    fatal=("exiting due to model loading error",),
    shards_re=None,
)


# The CPU runtime, and the first entry here whose point is the machine
# rather than the model. vLLM and SGLang need a CUDA device; a Raspberry
# Pi, a NAS or a spare x86 box has none, and until this existed such a
# machine could join the roster and never serve anything -- which is what
# `addressable_memory == 0` meant when it was written.
SPEC = EngineSpec(
    name="llamacpp",
    default_image_env="DERATE_LLAMACPP_IMAGE",
    # A CPU build, deliberately not the CUDA-linked DGX Spark build
    # (`scitrera/dgx-spark-llama-cpp`), which
    # links libcuda -- present on a Spark and absent on every machine this
    # runtime exists for. Multi-arch, because GB10 and a Pi 5 are both
    # arm64 and the same tag has to serve an amd64 spare box too.
    default_image="ghcr.io/ggml-org/llama.cpp:server",
    # llama-server spells this one differently from the other three and
    # exits on an argument it does not recognise -- see `served_name_arg`.
    served_name_arg="--alias",
    # No experts, no draft head, no captured graph, no weight-quantization
    # flag, and no way to be told a KV width or a KV byte budget. Every one
    # of these is a None so the matching `*_refusal` in this module speaks
    # -- llama.cpp has its own spellings for some of them (`--cache-type-k`
    # is the KV width) and this build has run none of them. A refusal names
    # what to change; a dropped flag is a launch that quietly does
    # something else.
    expert_parallel_arg=None,
    kv_cache_bytes_arg=None,
    kv_cache_dtype_arg=None,
    quantization_arg=None,
    speculative_config_arg=None,
    enforce_eager_arg=None,
    cudagraph_capture_sizes_arg=None,
    # A GGUF carries no Python, so there is nothing to trust and llama-server
    # has no such flag -- and it EXITS on an argument it does not recognise.
    # None drops the pin rather than rendering a flag that kills the launch.
    trust_remote_code_arg=None,
    health_path="/health",
    # Read by llama-server itself, so the key is on no command line. `/health`
    # stays open and every other route answers 401 without it (probed on
    # `ghcr.io/ggml-org/llama.cpp:server`, 2026-12-16).
    api_key_env="LLAMA_API_KEY",
    # llama.cpp's own downloader writes here (`LLAMA_CACHE`), and without
    # it every launch re-downloads the GGUF into a container that is
    # removed on exit. Beside `hub/` rather than inside it, for the reason
    # RUNTIME_CACHE_DIR gives.
    cache_env=(("LLAMA_CACHE", RUNTIME_CACHE_DIR + "/llamacpp"),),
    context_is_shared_pool=True,
    memory_pool="host",
    # Not "prefers not to". llama.cpp does have an RPC mode that spans
    # machines, and nothing here has run it, so a plan above one rank would
    # commit machines to a launch this build cannot describe.
    shards=False,
    binary=("llama-server",),
    # The `-m <path>` form: derate's own weights job resolves the GGUF into
    # the node's cache and the launcher substitutes the container path
    # (`prepare.gguf_container_path`).
    model_arg="-m",
    # No parallelism flags at all -- `shards=False` means `sharding_refusal`
    # has refused any degree above 1 before a command is rendered, so there
    # is no decision being dropped in silence.
    tp_arg=None,
    pp_arg=None,
    context_arg="--ctx-size",
    max_seqs_arg="--parallel",
    gpu_util_arg=None,
    # `--n-gpu-layers 0` is a literal rather than a knob: this runtime exists
    # to serve a machine with no GPU and the fit gate budgets it against host
    # RAM on that basis. `--jinja` makes /v1/chat/completions apply the
    # checkpoint's own chat template; `--no-webui` keeps the served port an
    # API rather than also a UI on the gateway's origin. Both are written out
    # even where the build defaults them, because each is somebody else's
    # decision about behaviour derate depends on.
    #
    # `--metrics` because `metrics_path` below says `/metrics` and the server
    # answers 501 there unless told (`--metrics  enable prometheus compatible
    # metrics endpoint (default: disabled)`, read off the pinned image's own
    # --help, 2026-12-04). A path the spec names must answer.
    fixed_args=("--n-gpu-layers", "0", "--jinja", "--no-webui", "--metrics"),
    # `--gpus` is a `docker create` that FAILS on a machine with no NVIDIA
    # runtime, not a flag that is merely wasted there. `path_env`: the
    # upstream CPU image has the binary at `/app/llama-server`, as its
    # ENTRYPOINT and NOT on PATH, and derate replaces that entrypoint --
    # prepending rather than hardcoding keeps a CUDA image with the binary
    # at /usr/local/bin working under DERATE_LLAMACPP_IMAGE.
    container=ContainerDefaults(
        shm_size="2g",
        needs_gpu=False,
        path_env="/app:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    ),
    markers=MARKERS,
    # No Python in the image; the agent runs `llama-server --version` and
    # parses `version: (\S+)`.
    version_probe=None,
    metrics_path="/metrics",
    functions=FUNCTIONS,
)
