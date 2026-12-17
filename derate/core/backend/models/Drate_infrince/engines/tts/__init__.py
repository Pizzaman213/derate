"""derate's own speech server -- the one engine here that this repository
also implements (``derate/core/backend/models/runtimes/tts.py``).
"""

from __future__ import annotations

from ..spec import RUNTIME_CACHE_DIR, ContainerDefaults, EngineSpec, Markers
from .functions import FUNCTIONS


#: `fatal` is a verbatim copy of `runtimes.tts.FATAL_MARKER`, printed
#: immediately before the server gives up: a copy rather than an import
#: because nothing outside a model container may import that module (torch
#: and transformers are its dependencies), and `tests/unit/test_tts_runtime.py`
#: asserts the two strings match so the copy cannot drift. The server does
#: the whole of its parse-load-build before `uvicorn.run`, so a checkpoint
#: whose remote code does not answer, a config with no codec, or a `--tp 2`
#: it refuses all exit with no port ever bound -- exactly the shape of
#: failure a fatal marker exists to catch.
#:
#: The progress lines were read off a real launch of
#: `Audio8/Audio8-TTS-Preview-0.6b` on the locally built image (2026-12-04;
#: the capture is `tests/Drate_infrince_data/engine_logs/tts.log`). The
#: server's first line is its own `default voices:` note, then transformers'
#: weight bar (`Loading weights: 100%|...| 226/226`, which is what
#: `shards_re` reads), then `loaded <model> on cuda in 14.2s`, which says
#: loading FINISHED and so belongs to `starting`, with uvicorn's own two
#: lines after it. The whole of `starting` is about a second long here.
MARKERS = Markers(
    loading=("derate.tts default voices:", "Loading weights:"),
    starting=(
        "derate.tts loaded ",
        "Application startup complete",
        "Uvicorn running on",
    ),
    fatal=("fatal: the speech server failed to start.",),
    shards_re=r"Loading weights.*?(?<!\d)(\d+)\s*/\s*(\d+)",
)


# Text-to-speech. derate's own server, and the only binary here that this
# repository implements. The flags deliberately mirror `vllm serve` where the
# concept exists: every flag the renderer emits is read by
# derate/core/backend/models/runtimes/tts.py, and the two parallelism ones are
# read in order to REFUSE anything but 1 -- consumed, not ignored. The
# container gets HF_HUB_OFFLINE=1 and the cache mount like every engine: the
# node downloads the checkpoint before the container starts.
SPEC = EngineSpec(
    name="tts",
    default_image_env="DERATE_TTS_IMAGE",
    default_image="ghcr.io/pizzaman213/derate/tts:latest",
    # No expert parallelism: there are no experts, and appending a flag
    # the server does not take would fail the launch at argv parsing.
    expert_parallel_arg=None,
    # And no speculative decoding, for the same reason plus a stronger one:
    # derate/core/backend/models/runtimes/tts.py calls `generate() -> codes` on the
    # checkpoint's own remote code. There is no draft head, no verify step
    # and no argument for one.
    speculative_config_arg=None,
    # Neither concept applies: this server runs the checkpoint's own
    # eager PyTorch, nothing calls torch.compile, and there is no
    # captured graph to disable or trim (see the cache_env comment
    # below, which says the same thing for the same reason).
    enforce_eager_arg=None,
    cudagraph_capture_sizes_arg=None,
    health_path="/health",
    # Not a compile cache -- this server runs the checkpoint's own eager
    # PyTorch, nothing calls torch.compile, and there is no compiled
    # artifact to keep. It is the voice library, and it is here because
    # the env file is the only channel that reaches a launched container
    # and the HuggingFace cache is
    # the one writable mount. The image defaults DERATE_TTS_VOICE_DIR to
    # /voices, which nothing mounts, so without this line the library is
    # empty on every launch and zero-shot cloning is a feature nobody can
    # reach. Beside `hub/` and never inside it, for the reason
    # RUNTIME_CACHE_DIR states: modelcache.py walks `hub/models--*` and
    # would bill a reference clip as weights.
    cache_env=(("DERATE_TTS_VOICE_DIR", RUNTIME_CACHE_DIR + "/voices"),),
    shards=False,
    api_key_env="DERATE_TTS_API_KEY",
    revision_arg="--revision {revision}",
    # `python3 -m control_plane.runtimes.tts` is the IMAGE's module name, not
    # this tree's: every tts image already built answers to it
    # (docker/tts.Dockerfile copies the source back to that path), so the
    # name is an interface and stays while the source lives under
    # `models/runtimes/`.
    binary=("python3", "-m", "control_plane.runtimes.tts"),
    model_arg="--model",
    # Read in order to REFUSE anything but 1 -- consumed, not ignored (the
    # server's own argparse table, `models/runtimes/tts.py`).
    tp_arg="--tensor-parallel-size",
    pp_arg="--pipeline-parallel-size",
    context_arg="--max-model-len",
    max_seqs_arg="--max-num-seqs",
    gpu_util_arg="--gpu-memory-utilization",
    container=ContainerDefaults(shm_size="32g", needs_gpu=True),
    markers=MARKERS,
    # The server sits on vLLM's image (docker/tts.Dockerfile), so the engine
    # version a pin verifies is that image's vLLM.
    version_probe="import vllm; print(vllm.__version__)",
    metrics_path=None,
    functions=FUNCTIONS,
)
