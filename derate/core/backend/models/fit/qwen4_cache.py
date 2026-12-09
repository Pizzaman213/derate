"""Physical Qwen4 pool for vLLM f8d35134 (SGLang is priced on the same pool);
logical decode reads stay in kv.py."""
from concurrent.futures import ThreadPoolExecutor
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


#: The image the recipe was measured on (GB10, arm64): what `supported_launch` names.
QWEN4_IMAGE_ID = "sha256:00ec9aa12b05177bb990fce7f84cfae9e1a41d344796f95e55ab0fb155871688"
QWEN4_NIGHTLY = "vllm/vllm-openai:nightly-f8d35134050854e7f3fabae9d16a070d98132e05"
#: Every image ID the recipe may run on, as a node's `docker image inspect {{.Id}}`
#: reports it. All are vLLM 0.35.0rc1.dev290 at commit f8d35134, so the
#: allocator above is one piece of code in each. The local build adds only a
#: DFlash patch (speculation, which this recipe refuses) over the nightly's
#: index sha256:962500db. The nightly is listed by config digest (the classic
#: overlay2 store's Id) and by index digest (the containerd store's Id), read
#: off the registry manifest on 2026-12-08.
QWEN4_IMAGES = {
    QWEN4_IMAGE_ID: "derate-local/qwen4-dflash:f8d35134 (linux/arm64, measured)",
    "sha256:f465c95474dafc03b91911e938bb9feb0b2f58b1c31e9fd62b9e95ac133129ad":
        QWEN4_NIGHTLY + " (linux/amd64)",
    "sha256:8ff2a68cc617d42d5bdec17e6b564ecb3a88ba2f983a09dad2e6f74ae11b62f5":
        QWEN4_NIGHTLY + " (linux/arm64)",
    "sha256:962500dbd74500dcedbb3fa25ade51912e33fe06794fb2dc58b2432acf5ae344":
        QWEN4_NIGHTLY + " (containerd image store)",
}
QWEN4_RUNTIME = "vllm"
QWEN4_KV_DTYPE = "fp8"
#: SGLang is the second Qwen4 runtime, for the one build that carries the
#: Qwen4 kernels (QSA indexer, PLE offload, DFlash block verification).
#: Image IDs as `docker image inspect {{.Id}}` reports them; the recipe it
#: renders is `Drate_infrince/engines/sglang/qwen4.py`, measured on an RTX
#: 5090 on 2026-12-08.
QWEN4_SGLANG_RUNTIME = "sglang"
QWEN4_SGLANG_IMAGE = "lmsysorg/sglang:qwen4"
QWEN4_SGLANG_IMAGES = {
    "sha256:a574b8c4d271459718a64f9dacd5ba373fcd4e75ee99770abeab4203557eccbd":
        QWEN4_SGLANG_IMAGE + " (SGLang 0.5.24.dev1+gcd1dc28, linux/amd64, measured)",
}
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
    qwen4 reasoning and tool-call parsers. A
    value the caller named is kept as named, so ``require_qwen4_launch`` still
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


def qwen4_placement(deployments, shape: ModelShape, runtime: str, nodes: list,
                    warnings: list[str]) -> list:
    """The candidates whose own Docker holds an image Qwen4 is approved on.

    Asked of each node's agent, because the digest is what the launch guard
    compares and a tag can name different bytes on two machines. When none
    holds it the set is left alone, so the guard's own refusal names the field.
    """
    if shape.qwen4_cache is None or runtime not in QWEN4_RUNTIMES or len(nodes) < 2:
        return nodes
    approved = QWEN4_SGLANG_IMAGES if runtime == QWEN4_SGLANG_RUNTIME else QWEN4_IMAGES
    adapter = deployments.adapter  # only asked of a Qwen4 shape: a fake may have none

    def held(node_id: str) -> bool:
        try:
            image = adapter.image_for(runtime, [node_id])
            return adapter.image_id_for(image, [node_id]) in approved
        except Exception:
            # Absent, unreachable or unanswerable: not a machine to place on.
            return False

    with ThreadPoolExecutor(max_workers=len(nodes)) as pool:
        found = list(pool.map(held, [n.node_id for n in nodes]))
    keep = [n for n, ok in zip(nodes, found) if ok]
    if not keep or len(keep) == len(nodes):
        return nodes
    skipped = [n.node_id for n, ok in zip(nodes, found) if not ok]
    one = len(skipped) == 1
    build = QWEN4_SGLANG_IMAGE if runtime == QWEN4_SGLANG_RUNTIME else (
        f"vLLM at commit f8d35134 ({QWEN4_NIGHTLY})")
    warnings.append(
        f"Qwen4 on {runtime} runs only on {build}, which "
        f"{', '.join(skipped)} {'does' if one else 'do'} not hold, so the planner left "
        f"{'it' if one else 'them'} out."
    )
    return keep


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
    if runtime == QWEN4_SGLANG_RUNTIME:
        return _require_qwen4_sglang(plan, image_id, kv_dtype, options, speculative,
                                     speculative_tokens, extra_args, custom_command)
    baseline = replace(QWEN4_ENGINE_OPTIONS, reasoning_parser=None, tool_call_parser=None)
    memory_options = replace(options, reasoning_parser=None, tool_call_parser=None,
                             generation_overrides=())
    incompatible = [] if image_id in QWEN4_IMAGES else ["image_id"]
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
    if incompatible == ["image_id"]:
        raise ValueError(
            f"Qwen4 requires vLLM at commit f8d35134, and the selected node's vLLM image_id is "
            f"{image_id or 'not present'}. Pin the upstream-nightly-f8d35134 row in "
            f"Settings -> Engines (it pulls {QWEN4_NIGHTLY}, amd64 or arm64), or on a "
            "DGX Spark use derate-local/qwen4-dflash:f8d35134; then verify the image."
        )
    if incompatible:
        raise ValueError(
            "Qwen4 requires vLLM at commit f8d35134 (" + QWEN4_NIGHTLY + "), TP=PP=EP=DP=1, FP8 KV, "
            "prefix_caching=false, max_num_batched_tokens=2048, no memory/layout or "
            "environment overrides, speculation, extra_args or custom_command. "
            "Incompatible fields: " + ", ".join(incompatible)
        )


def _require_qwen4_sglang(plan, image_id, kv_dtype, options, speculative,
                          speculative_tokens, extra_args, custom_command) -> None:
    """The SGLang recipe's own gate: the measured image, one rank, FP8 KV, no
    engine options but the two parsers, and speculation only as a
    named DFlash draft -- the one method its block was measured with."""
    from backend.contracts import SpeculativeMethod

    incompatible = [] if image_id in QWEN4_SGLANG_IMAGES else ["image_id"]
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
    if incompatible == ["image_id"]:
        raise ValueError(
            f"Qwen4 on SGLang requires {QWEN4_SGLANG_IMAGE}, and the selected node's SGLang "
            f"image_id is {image_id or 'not present'}. Pull {QWEN4_SGLANG_IMAGE} on that "
            "node (linux/amd64, sm120), or serve Qwen4 on vLLM."
        )
    if incompatible:
        raise ValueError(
            f"Qwen4 on SGLang requires {QWEN4_SGLANG_IMAGE}, TP=PP=EP=DP=1, FP8 KV, no engine "
            "options but the reasoning and tool-call parsers, speculation only as a DFlash draft head, and no extra_args or "
            "custom_command. Incompatible fields: " + ", ".join(incompatible)
        )
