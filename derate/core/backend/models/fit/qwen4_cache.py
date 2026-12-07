"""Physical Qwen4 pool for vLLM f8d35134; logical decode reads stay in kv.py."""
from dataclasses import dataclass, replace
from math import lcm

from backend.contracts import EngineOptions, ModelShape, ParallelismPlan
from backend.models.resolver.qwen4_layout import from_json


@dataclass(frozen=True)
class Qwen4Allocation:
    shared_bytes: int
    sequence_bytes: int
    total_bytes: int


def qwen4_allocation(shape: ModelShape, plan: ParallelismPlan, context: int,
                     concurrency: int, kv_dtype: str) -> Qwen4Allocation:
    """Reserve independently rounded, full-context resident slots plus padding."""
    facts = from_json(shape.qwen4_cache, shape.num_layers)
    if facts is None:
        raise ValueError("Qwen4 physical allocation requires validated cache facts")
    if any(type(d) is not int or d != 1 for d in (plan.tensor_parallel, plan.pipeline_parallel,
                           plan.expert_parallel, plan.data_parallel)):
        raise ValueError("Qwen4 physical allocation requires TP=PP=EP=DP=1")
    if (type(context) is not int or context <= 0 or type(concurrency) is not int
            or concurrency <= 0 or kv_dtype != "fp8"):
        raise ValueError("Qwen4 requires positive integer context/concurrency and FP8 KV")
    full, linear, conv, temporal, head, ratio, ple, ple_bytes = facts
    main = shape.num_kv_heads * shape.effective_head_dim * 2
    if type(main) is not int or main <= 0:
        raise ValueError("Qwen4 attention cache width must be positive")
    alignment = lcm(64, ratio)
    block_tokens = alignment * -(-max(conv + temporal, ple_bytes) // (alignment * main))
    page = block_tokens * main
    index_page = block_tokens // ratio * head * 2
    stride = full * (page + index_page)
    states_per_block = max(1, stride // page)
    linear_groups = -(-linear // states_per_block)
    ple_groups = -(-ple // states_per_block)
    ring_length = 1 << (ratio - 1).bit_length()
    ring_page = ring_length * (head * 2 + 3 * 8)
    ring_groups = -(-full // max(1, stride // ring_page))
    sequence = stride * (-(-context // block_tokens) + linear_groups + ple_groups + ring_groups)
    return Qwen4Allocation(stride, sequence, stride + concurrency * sequence)


QWEN4_IMAGE_ID = "sha256:00ec9aa12b05177bb990fce7f84cfae9e1a41d344796f95e55ab0fb155871688"


def require_qwen4_launch(shape, plan, runtime, image_id, kv_dtype, options,
                        speculative, speculative_tokens, extra_args, custom_command) -> None:
    """Only the proved allocator/runtime recipe may claim this physical pool."""
    if shape.qwen4_cache is None:
        return
    baseline = EngineOptions(prefix_caching=False, max_num_batched_tokens=2048)
    memory_options = replace(options, reasoning_parser=None, tool_call_parser=None,
                             generation_overrides=())
    if (runtime != "vllm" or image_id != QWEN4_IMAGE_ID or kv_dtype != "fp8"
            or any(type(d) is not int or d != 1 for d in (plan.tensor_parallel, plan.pipeline_parallel,
                                   plan.expert_parallel, plan.data_parallel))
            or len(plan.node_ids) != 1 or memory_options != baseline
            or speculative is not None or speculative_tokens or extra_args or custom_command):
        raise ValueError(
            "Qwen4 requires vLLM image " + QWEN4_IMAGE_ID + ", TP=PP=EP=DP=1, FP8 KV, "
            "prefix_caching=false, max_num_batched_tokens=2048, no memory/layout or "
            "environment overrides, speculation, extra_args or custom_command"
        )
