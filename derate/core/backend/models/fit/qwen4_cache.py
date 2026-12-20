"""Physical Qwen4 pool for vLLM f8d35134 (SGLang is priced on the same pool);
logical decode reads stay in kv.py."""
from dataclasses import dataclass, fields, replace
from math import lcm

from backend.contracts import EngineOptions, ModelShape, ParallelismPlan, is_discrete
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
        raise ValueError(
            "Qwen4 requires positive integer context/concurrency and FP8 KV; got "
            f"context={context!r}, concurrency={concurrency!r}, kv_dtype={kv_dtype!r}"
        )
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


QWEN4_RUNTIME = "vllm"
QWEN4_KV_DTYPE = "fp8"
#: SGLang is the second Qwen4 runtime, for the one build that carries the
#: Qwen4 kernels (QSA indexer, PLE offload, DFlash block verification).
#: The recipe it renders is `Drate_infrince/engines/sglang/qwen4.py`, measured on an RTX
#: 5090 on 2026-12-08.
QWEN4_SGLANG_RUNTIME = "sglang"
#: What a Qwen4 checkpoint may call itself; the engines' Qwen4 builds register each.
QWEN4_ARCHITECTURES = frozenset({
    "Qwen4MoeForConditionalGeneration", "Qwen4ExpForConditionalGeneration", "Qwen4ExpForCausalLM",
})
QWEN4_RUNTIMES = (QWEN4_RUNTIME, QWEN4_SGLANG_RUNTIME)
QWEN4_DEGREES = ("tensor_parallel", "pipeline_parallel", "expert_parallel", "data_parallel")
QWEN4_ENGINE_OPTIONS = EngineOptions(
    prefix_caching=False, max_num_batched_tokens=2048, reasoning_parser="qwen4",
    tool_call_parser="qwen4",
)


def qwen4_defaults(shape: ModelShape, kv_dtype: str | None, options: EngineOptions,
                   default_kv_dtype: str, runtime: str = QWEN4_RUNTIME) -> tuple[str, EngineOptions]:
    """Fill what a request LEFT to the planner with the one proved recipe.

    Absence is the plan API's "the planner picks", and for a Qwen4 shape there
    is exactly one pick: FP8 KV, prefix caching off, 2048 batched tokens, the
    qwen4 reasoning and tool-call parsers. A value the caller named is kept as named, so ``require_qwen4_launch`` still
    refuses it by field rather than this quietly overriding a choice -- except
    a contrary KV width, refused here because the planner prices it first.
    """
    if shape.qwen4_cache is None:
        return kv_dtype or default_kv_dtype, options
    if kv_dtype not in (None, QWEN4_KV_DTYPE):
        # Refused before planning: the gate cannot price this pool at any other
        # width, so it would otherwise raise without naming the field.
        raise ValueError(
            f"Qwen4 is served only with an FP8 KV cache, and kv_dtype names {kv_dtype}. "
            "Set the KV cache dtype to fp8, or leave it on Auto."
        )
    if runtime == QWEN4_SGLANG_RUNTIME:
        # SGLang's recipe renders its own radix-cache and chunk flags; of the
        # engine options it takes only the parsers, filled like vLLM's.
        return QWEN4_KV_DTYPE, replace(
            options,
            reasoning_parser=(QWEN4_ENGINE_OPTIONS.reasoning_parser
                              if options.reasoning_parser is None else options.reasoning_parser),
            tool_call_parser=(QWEN4_ENGINE_OPTIONS.tool_call_parser
                              if options.tool_call_parser is None else options.tool_call_parser),
        )
    return QWEN4_KV_DTYPE, replace(
        options,
        prefix_caching=(QWEN4_ENGINE_OPTIONS.prefix_caching
                        if options.prefix_caching is None else options.prefix_caching),
        max_num_batched_tokens=(QWEN4_ENGINE_OPTIONS.max_num_batched_tokens
                                if options.max_num_batched_tokens is None
                                else options.max_num_batched_tokens),
        # The parsers too: left unset, vLLM returned the model's thinking in
        # `content` and its <tool_call> blocks as plain text, with no
        # `tool_calls` -- an agent saw a model that never calls a tool.
        # SGLang's recipe renders the same two itself.
        reasoning_parser=(QWEN4_ENGINE_OPTIONS.reasoning_parser
                          if options.reasoning_parser is None else options.reasoning_parser),
        tool_call_parser=(QWEN4_ENGINE_OPTIONS.tool_call_parser
                          if options.tool_call_parser is None else options.tool_call_parser),
    )


def qwen4_kv_dtype(shape: ModelShape, kv_dtype: str) -> str:
    """The KV width a catalogue row is judged at. A Qwen4 shape has one servable
    width, so "what runs here" at any other is not a question the launch can
    be asked -- and pricing it raises in ``qwen4_allocation``."""
    return QWEN4_KV_DTYPE if shape.qwen4_cache is not None else kv_dtype


def ple_tables_at(shape: ModelShape, runtime: str, head) -> str | None:
    """Where a launch on *head* must put Qwen4's n-gram PLE tables to match what
    the gate charged (``calculator.device_weight_bytes``): "host" off a discrete
    card, "device" on a GPU sharing the machine's memory, None to say nothing
    (no tables, or a discrete card charged for them because nobody read their size)."""
    if is_discrete(head):
        return "host" if shape.host_table_bytes is not None else None
    *_, ple_layers, _state_bytes = from_json(shape.qwen4_cache, shape.num_layers) or (0, 0)
    shared = head is not None and head.device_class.unified_memory
    return "device" if runtime == QWEN4_RUNTIME and ple_layers and shared else None


def supported_qwen4_launch(shape: ModelShape) -> dict | None:
    """An explicit replacement request, never a rewrite of stored settings."""
    if from_json(shape.qwen4_cache, shape.num_layers) is None:
        return None
    from backend.models.deploy.relaunch import engine_options_wire

    return {
        "label": "Use supported Qwen4 settings",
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


def require_qwen4_launch(shape, plan, runtime, kv_dtype, options,
                        speculative, speculative_tokens, extra_args, custom_command) -> None:
    """Only the proved allocator/runtime recipe may claim this physical pool."""
    if shape.qwen4_cache is None:
        return
    if runtime == QWEN4_SGLANG_RUNTIME:
        return _require_qwen4_sglang(plan, kv_dtype, options, speculative,
                                     speculative_tokens, extra_args, custom_command)
    baseline = replace(QWEN4_ENGINE_OPTIONS, reasoning_parser=None, tool_call_parser=None)
    memory_options = replace(options, reasoning_parser=None, tool_call_parser=None,
                             generation_overrides=())
    incompatible = []
    for name, actual, expected in (
        ("runtime", runtime, QWEN4_RUNTIME),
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
            "Qwen4 requires TP=PP=EP=DP=1, FP8 KV, "
            "prefix_caching=false, max_num_batched_tokens=2048, no memory/layout or "
            "environment overrides, speculation, extra_args or custom_command. "
            "Incompatible fields: " + ", ".join(incompatible)
        )


def _require_qwen4_sglang(plan, kv_dtype, options, speculative,
                          speculative_tokens, extra_args, custom_command) -> None:
    """The SGLang recipe's own gate: one rank, FP8 KV, no
    engine options but the two parsers, and speculation only as a
    named DFlash draft -- the one method its block was measured with."""
    from backend.contracts import SpeculativeMethod

    incompatible = []
    if kv_dtype != QWEN4_KV_DTYPE:
        incompatible.append("kv_dtype")
    incompatible.extend(
        "parallelism." + axis for axis in QWEN4_DEGREES
        if type(getattr(plan, axis)) is not int or getattr(plan, axis) != 1
    )
    if len(plan.node_ids) != 1:
        incompatible.append("node_ids")
    # The parsers move no memory and SGLang takes them; nothing else.
    if replace(options, env=(), reasoning_parser=None, tool_call_parser=None) != EngineOptions():
        incompatible.append("engine_options")
    if speculative is not None and (
        speculative.method is not SpeculativeMethod.DFLASH or not speculative.model
    ):
        incompatible.append("speculative")
    incompatible.extend(
        name for name, active in (
            ("speculative_tokens", speculative_tokens),
            ("extra_args", extra_args), ("custom_command", custom_command),
        ) if active
    )
    if incompatible:
        raise ValueError(
            "Qwen4 on SGLang requires TP=PP=EP=DP=1, FP8 KV, no engine "
            "options but the reasoning and tool-call parsers, speculation only as a DFlash draft head, and no extra_args or "
            "custom_command. Incompatible fields: " + ", ".join(incompatible)
        )
