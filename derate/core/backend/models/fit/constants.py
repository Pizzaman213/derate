"""Tuning constants for the fit calculator.

These live in ``contracts/constants.py`` when day 0 has landed them; the local
values are the fit calculator's own defaults and keep this module importable
against a partially written contracts package. Contracts always win.
"""

from __future__ import annotations

from backend.contracts import constants as _k

# Chunked-prefill scratch width, in tokens.
ACTIVATION_CHUNK_TOKENS: int = getattr(_k, "ACTIVATION_CHUNK_TOKENS", 2048)

# The tile vLLM pads each expert to, (intermediate, hidden), by weight format; 0
# leaves that side alone. Read from its source (`mxfp4_round_up_hidden_size_...`,
# `align_trtllm_fp4_moe_hidden_dim_for_fi`) and met on hardware: 5.1 and 0.85 GiB
# for gpt-oss-120b and -20b against 5.4 and 1.0 measured, 0.73 for Nemotron 3
# Nano against 0.66. Only Blackwell pads NVFP4; an older card is charged it too.
EXPERT_TILE: dict[str, tuple[int, int]] = {"mxfp4": (128, 256), "nvfp4": (0, 256)}

#: FlashInfer's workspace in vLLM 0.35.0 (`VLLM_FLASHINFER_WORKSPACE_BUFFER_SIZE`,
#: and the bytes per token and head element it grows to past that).
FLASHINFER_WORKSPACE = 394 * 2**20
FLASHINFER_ELEM_BYTES = 16

# What vLLM holds for a mixture-of-experts model beyond its padded files, its
# cache and FRAMEWORK_OVERHEAD: what repacking leaves reserved, and on a GB10
# the workspace of the kernel autotune a first launch runs. Each is the worst
# measured on that kind of GPU, rounded up (2026-12-15): gpt-oss-20b on a
# 3090 Ti at 1.2 GiB, Llama 4 Scout on a GB10 at 4.4. Dense models held
# 0.04 GiB over at most, and pay nothing.
EXPERT_SETUP_DISCRETE: int = int(1.5 * 1024**3)
EXPERT_SETUP_UNIFIED: int = int(4.5 * 1024**3)

# What a served vLLM's own processes take of a machine's memory, per GPU: 3.0 GiB
# on GB10 and 2.8 beside a 3090 Ti with nothing offloaded (2026-12-15).
HOST_PROCESSES: int = 3 * 1024**3
# What it takes from a GB10's shared pool beyond what nvidia-smi says it holds:
# those processes and 1.9 GiB of the driver's, with gpt-oss-120b at rest
# (2026-12-15, cgroup and /proc/meminfo at 1 Hz).
HOST_SHARE_UNIFIED: int = HOST_PROCESSES + 2 * 1024**3
# Most that pinning a tensor takes over its size: PyTorch rounds each block up to
# a power of two. 6 GiB offloaded took 8.6 (Olmo 3 7B) and 11.3 (gpt-oss-20b).
HOST_PIN_FACTOR: int = 2

# Context suggestions are reported on this grain. Page sizes are powers of two
# and a suggestion of 18944 is easier to act on than 18991.
CONTEXT_ROUNDING: int = getattr(_k, "CONTEXT_ROUNDING", 512)

# Ceiling for the max-context search. Nothing serves past this today, and an
# unbounded search on a sliding-window model would not terminate usefully.
MAX_CONTEXT_SEARCH: int = 1 << 21  # 2,097,152 tokens

# Ceiling for min_nodes_required. Past this the answer is "buy a different
# machine", not "add another Spark".
MAX_SEARCH_NODES: int = 64

# Bytes per KV cache element. Distinct from BYTES_PER_PARAM: sub-byte weight
# quantization schemes do not apply to the cache, runtimes cache in fp8 at the
# smallest.
KV_ELEM_BYTES: dict[str, float] = {
    "fp32": 4.0,
    "float32": 4.0,
    "fp16": 2.0,
    "float16": 2.0,
    "half": 2.0,
    "bf16": 2.0,
    "bfloat16": 2.0,
    "fp8": 1.0,
    "fp8_e4m3": 1.0,
    "fp8_e5m2": 1.0,
    "float8": 1.0,
    "int8": 1.0,
    "uint8": 1.0,
}

# Fallback when the caller names a cache dtype we do not know. Charging two
# bytes over-estimates; the alternative is a gate that lets an OOM through.
KV_FALLBACK_DTYPE = "bf16"

# Quantizations we are willing to suggest, best quality first.
QUANT_SUGGESTION_ORDER: tuple[str, ...] = (
    "fp32",
    "bf16",
    "fp16",
    "q8_0",
    "fp8",
    "q6_k",
    "q5_k_m",
    "q4_k_m",
    "nvfp4",
    "mxfp4",
    "q3_k_m",
    "q2_k",
)
