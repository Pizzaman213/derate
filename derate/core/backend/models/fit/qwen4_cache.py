"""Physical Qwen4 pool for vLLM f8d35134; logical decode reads stay in kv.py."""
from dataclasses import dataclass, fields, replace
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
    if any(type(getattr(plan, axis)) is not int or getattr(plan, axis) != 1
           for axis in QWEN4_DEGREES):
        raise ValueError("Qwen4 physical allocation requires TP=PP=EP=DP=1")
    if (type(context) is not int or context <= 0 or type(concurrency) is not int
            or concurrency <= 0 or kv_dtype != QWEN4_KV_DTYPE):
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
QWEN4_RUNTIME = "vllm"
QWEN4_KV_DTYPE = "fp8"
QWEN4_DEGREES = ("tensor_parallel", "pipeline_parallel", "expert_parallel", "data_parallel")
QWEN4_ENGINE_OPTIONS = EngineOptions(
    prefix_caching=False, max_num_batched_tokens=2048, reasoning_parser="qwen4",
)


def supported_qwen4_launch(shape: ModelShape) -> dict | None:
    """An explicit replacement request, never a rewrite of stored settings."""
    if from_json(shape.qwen4_cache, shape.num_layers) is None:
        return None
    from backend.models.deploy.relaunch import engine_options_wire

    return {
        "label": "Use supported Qwen4 settings",
        "image_id": QWEN4_IMAGE_ID,
        "request": {
            "model_id": shape.model_id,
            "runtime": QWEN4_RUNTIME,
            "target": "throughput",
            "context": 4096,
            "concurrency": 1,
            "kv_dtype": QWEN4_KV_DTYPE,
            "parallelism": dict.fromkeys(QWEN4_DEGREES, 1),
            "engine_options": engine_options_wire(QWEN4_ENGINE_OPTIONS),
            "trust_remote_code": True,
        },
    }


def require_qwen4_launch(shape, plan, runtime, image_id, kv_dtype, options,
                        speculative, speculative_tokens, extra_args, custom_command) -> None:
    """Only the proved allocator/runtime recipe may claim this physical pool."""
    if shape.qwen4_cache is None:
        return
    baseline = replace(QWEN4_ENGINE_OPTIONS, reasoning_parser=None)
    memory_options = replace(options, reasoning_parser=None, tool_call_parser=None,
                             generation_overrides=())
    incompatible = []
    for name, actual, expected in (
        ("runtime", runtime, QWEN4_RUNTIME),
        ("image_id", image_id, QWEN4_IMAGE_ID),
        ("kv_dtype", kv_dtype, QWEN4_KV_DTYPE),
    ):
        if actual != expected:
            incompatible.append(name)
    incompatible.extend(
        "parallelism." + axis for axis in QWEN4_DEGREES
        if type(getattr(plan, axis)) is not int or getattr(plan, axis) != 1
    )
    if len(plan.node_ids) != 1:
        incompatible.append("node_ids")
    incompatible.extend(
        "engine_options." + field.name for field in fields(EngineOptions)
        if getattr(memory_options, field.name) != getattr(baseline, field.name)
    )
    if type(memory_options) is not type(baseline):
        incompatible.append("engine_options")
    incompatible.extend(
        name for name, active in (
            ("speculative", speculative is not None), ("speculative_tokens", speculative_tokens),
            ("extra_args", extra_args), ("custom_command", custom_command),
        ) if active
    )
    if incompatible:
        raise ValueError(
            "Qwen4 requires vLLM image " + QWEN4_IMAGE_ID + ", TP=PP=EP=DP=1, FP8 KV, "
            "prefix_caching=false, max_num_batched_tokens=2048, no memory/layout or "
            "environment overrides, speculation, extra_args or custom_command. "
            "Incompatible fields: " + ", ".join(incompatible)
        )
