"""What vLLM takes from the budget beyond the model's files, its cache and
FRAMEWORK_OVERHEAD: its own processes where the GPU shares the machine's
memory, what an expert model's kernels need, the model's position tables, one attention
kernel's workspace, and the room the GGUF plugin unpacks a weight in."""

from __future__ import annotations

import math
from collections.abc import Iterable

from backend.contracts import DeviceClass, ModelShape, NodeProfile, ParallelismPlan
from backend.core.humanize import binary_bytes

from .constants import (
    ACTIVATION_CHUNK_TOKENS, EXPERT_SETUP_DISCRETE, EXPERT_SETUP_UNIFIED, EXPERT_TILE, FLASHINFER_ELEM_BYTES,
    FLASHINFER_WORKSPACE, HOST_SHARE_UNIFIED,
)
from .kv import kv_elem_bytes
from .speed import moe_blocks

#: The smallest charge a plan spells out; below it the sentence would read 0.0 GiB.
SHOWN = 2**30 // 10


def expert_padding_bytes(shape: ModelShape, plan: ParallelismPlan | None = None) -> int:
    """What the busiest rank's experts gain when vLLM packs them for its kernels.

    Each expert is padded up to the kernel's tile (`constants.EXPERT_TILE`):
    gpt-oss's 2880 x 2880 becomes 2944 x 3072, 9% more. A width of 0 or a
    format with no tile pads nothing.
    """
    tile = EXPERT_TILE.get(shape.dtype)
    blocks = moe_blocks(shape)
    if tile is None or not blocks or not shape.routed_expert_params or not shape.hidden_size:
        return 0
    tp, ep, pp = (
        (max(1, plan.tensor_parallel), max(1, plan.expert_parallel), max(1, plan.pipeline_parallel))
        if plan is not None else (1, 1, 1)
    )
    # Gate, up and down: three matrices of hidden x width each.
    width = shape.routed_expert_params / (blocks * shape.num_experts * 3 * shape.hidden_size)
    if ep <= tp:
        width /= tp
    grown = 1.0
    for size, step in zip((width, shape.hidden_size), tile):
        if step and size >= 1:
            grown *= math.ceil(size / step) * step / size
    held = shape.routed_expert_params * shape.bytes_per_param() / (max(tp, ep) * pp)
    return int(held * (grown - 1))


def expert_setup_bytes(
    shape: ModelShape, profile: NodeProfile, runtime: str = "vllm",
    plan: ParallelismPlan | None = None,
) -> int:
    """What vLLM holds for an expert model on this GPU beyond what its files
    weigh: their padding, and a setup measured per kind of machine
    (`constants.EXPERT_SETUP_*`). 0 for a dense model, for a CPU, and for
    another engine: SGLang's is measured on its own (engines/sglang)."""
    if runtime != "vllm" or not shape.is_moe or profile.device_class is DeviceClass.CPU:
        return 0
    setup = EXPERT_SETUP_UNIFIED if profile.device_class.unified_memory else EXPERT_SETUP_DISCRETE
    return setup + expert_padding_bytes(shape, plan)


def position_bytes(shape: ModelShape, profile: NodeProfile, runtime: str = "vllm") -> int:
    """vLLM's rotary tables, whole on every rank. An expert model's setup on a
    shared pool was measured with Llama 4 Scout's 2.5 GiB of them in it."""
    if runtime != "vllm" or (shape.is_moe and profile.device_class.unified_memory):
        return 0
    return max(0, shape.position_table_bytes)


def prefill_chunk(profile: NodeProfile, runtime: str = "vllm", stated: int | None = None) -> int:
    """Prompt tokens one step reads. vLLM sizes this to the card when the
    launch does not say (`arg_utils.get_batch_defaults`), and a GB10 or an A100
    stays on the small step whatever it holds. The largest card in the box is
    assumed to be the one it asks."""
    card = max((g.total_memory for g in profile.gpus), default=profile.total_memory // max(1, profile.gpu_count))
    if stated or runtime != "vllm" or profile.device_class is DeviceClass.CPU:
        return stated or ACTIVATION_CHUNK_TOKENS
    if card >= 160 * 2**30:
        return 16384
    if card >= 70 * 2**30 and "a100" not in profile.gpu_name.lower() and profile.compute_capability != "12.1":
        return 8192
    return ACTIVATION_CHUNK_TOKENS


def shared_chunk(nodes: Iterable[NodeProfile], runtime: str = "vllm", stated: int | None = None) -> int:
    """The step every rank of one deployment uses. vLLM picks one, off the
    head's card; this is the largest any of *nodes* would pick."""
    return max((prefill_chunk(n, runtime, stated) for n in nodes), default=stated or ACTIVATION_CHUNK_TOKENS)


def workspace_bytes(
    shape: ModelShape, profile: NodeProfile, runtime: str = "vllm", kv_dtype: str = "bf16",
    chunk_tokens: int | None = None, plan: ParallelismPlan | None = None,
) -> int:
    """FlashInfer's attention workspace, on the launches vLLM runs on it.

    0.35.0 takes FlashInfer first on an sm10x card. Elsewhere it is what is left
    when FlashAttention cannot do the job: a quantized cache, or images whose
    tokens attend both ways, except on sm90, whose FlashAttention does both.
    Gemma 3 27B died for this on a 3090 Ti, with both prompts in (2026-12-15).
    An expert model's setup has room for it: Nemotron 3 Nano ran on FlashInfer
    there at 8,192 tokens x 11 and held 2 GiB less than its charge without this.
    """
    if runtime != "vllm" or shape.is_moe or profile.device_class is DeviceClass.CPU:
        return 0
    if len({group[3] for group in shape.cache_layout or () if group[3]}) > 1:
        return 0  # Gemma 4: vLLM forces TRITON_ATTN where the layers' heads differ in width
    card = profile.compute_capability.split(".")[0]
    needs_it = shape.bidirectional_images or kv_elem_bytes(kv_dtype, shape) < 2
    if not (card == "10" or (needs_it and card != "9")):
        return 0
    heads = shape.num_attention_heads * shape.effective_head_dim // max(1, plan.tensor_parallel if plan else 1)
    return max(FLASHINFER_WORKSPACE, prefill_chunk(profile, runtime, chunk_tokens) * heads * FLASHINFER_ELEM_BYTES)


def unpack_bytes(
    shape: ModelShape, runtime: str = "vllm", plan: ParallelismPlan | None = None,
) -> int:
    """Room for the largest matrix the GGUF plugin expands to 16 bits. Past 8
    tokens it has no batch kernel for the IQ formats, so it multiplies by the
    unpacked weight: 0.43 GiB on Gemma 4 31B, which died for want of it.

    vLLM keeps a layer's gate and up matrices as one, which is that largest. A
    width nobody read is taken as the usual four times the hidden size.
    """
    if runtime != "vllm" or not shape.dtype.startswith("iq"):
        return 0
    width = shape.intermediate_size if shape.intermediate_size > 0 else 4 * shape.hidden_size
    return 2 * width * max(0, shape.hidden_size) * 2 // max(1, plan.tensor_parallel if plan is not None else 1)


def host_share_bytes(profile: NodeProfile, runtime: str = "vllm") -> int:
    """What serving takes from a pool the GPU shares with the OS that
    `nvidia-smi` does not count: vLLM's own processes and the driver's side of
    the allocation. 0 where they live in RAM the budget never included, and for
    an engine nobody measured."""
    return HOST_SHARE_UNIFIED if runtime == "vllm" and profile.device_class.unified_memory else 0


def _charges(
    shape: ModelShape, node: NodeProfile, runtime: str, plan: ParallelismPlan | None,
    kv_dtype: str, chunk_tokens: int | None,
) -> tuple[tuple[int, str], ...]:
    """Every charge here, and what the plan says each one is for."""
    return (
        (expert_setup_bytes(shape, node, runtime, plan),
         f"this mixture-of-experts model needs on {node.node_id} on top of its files, "
         "because the engine stores expert weights in a larger layout"),
        (host_share_bytes(node, runtime),
         "for vLLM's own processes and the GPU driver, which share one memory with the GPU "
         f"on {node.node_id}"),
        (position_bytes(shape, node, runtime),
         "of position tables, which vLLM sizes to the model's whole window whatever "
         "context is served"),
        (workspace_bytes(shape, node, runtime, kv_dtype, chunk_tokens, plan),
         f"for the attention kernel vLLM uses for this launch on {node.node_id}"),
        (unpack_bytes(shape, runtime, plan),
         "to unpack one weight at a time: vLLM's GGUF plugin has no kernel that reads a "
         f"long prompt in {shape.dtype.upper()}"),
    )


def engine_notes(
    shape: ModelShape, node: NodeProfile, runtime: str = "vllm",
    plan: ParallelismPlan | None = None, kv_dtype: str = "bf16", chunk_tokens: int | None = None,
) -> list[str]:
    """The sentence for each charge large enough to show."""
    return [f"the memory figure includes {binary_bytes(size)} {what}"
            for size, what in _charges(shape, node, runtime, plan, kv_dtype, chunk_tokens) if size >= SHOWN]


def engine_bytes(
    shape: ModelShape, profile: NodeProfile, runtime: str = "vllm",
    plan: ParallelismPlan | None = None, kv_dtype: str = "bf16", chunk_tokens: int | None = None,
) -> int:
    """All of them, for the gate and for every search."""
    return sum(size for size, _ in _charges(shape, profile, runtime, plan, kv_dtype, chunk_tokens))
