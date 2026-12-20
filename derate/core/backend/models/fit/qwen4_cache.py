"""Physical Qwen4 pool for vLLM f8d35134 (SGLang is priced on the same pool);
logical decode reads stay in kv.py."""
from concurrent.futures import ThreadPoolExecutor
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


#: derate's GB10 default (row ``vllm-gguf-gb10``): what `supported_launch` names.
#: The measured build below plus the audio layer and vllm-gguf-plugin; it served
#: Qwen4 NVFP4 and FP8 on a bed on 2026-12-11 and 2026-12-14.
QWEN4_IMAGE_ID = "sha256:e10b42ec939ba86a21e165359a361d0e98ef3c452b58a2375373d8645ade4291"
#: Every image ID the recipe may run on, as a node's `docker image inspect {{.Id}}`
#: reports it. All are vLLM 0.35.0rc1.dev290 at commit f8d35134, so the
#: allocator above is one piece of code in each. A build is listed by config
#: digest (the classic overlay2 store's Id) and by the manifest or index digest
#: it is pulled by (the containerd store's Id). Never list the multi-arch
#: vllm-gguf:latest index: the x86 build in it is vLLM 0.35.0, another
#: allocator, and reports that same Id. A rebuild is a new id, refused until a
#: Qwen4 launch on it is proved (skill derate-vllm-gguf).
QWEN4_IMAGES = {
    QWEN4_IMAGE_ID: "vllm-gguf:gb10 (linux/arm64, measured)",
    "sha256:011deb92ae13b2694c4126927ed14a91cccb8ca45fa9af7c0004093e69907edf":
        "vllm-gguf:gb10 (manifest)",
    "sha256:00ec9aa12b05177bb990fce7f84cfae9e1a41d344796f95e55ab0fb155871688":
        "derate-local/qwen4-dflash:f8d35134 (linux/arm64, the nightly plus a DFlash patch, measured)",
    "sha256:f465c95474dafc03b91911e938bb9feb0b2f58b1c31e9fd62b9e95ac133129ad":
        "the upstream f8d35134 nightly (linux/amd64)",
    "sha256:8ff2a68cc617d42d5bdec17e6b564ecb3a88ba2f983a09dad2e6f74ae11b62f5":
        "the upstream f8d35134 nightly (linux/arm64)",
    "sha256:962500dbd74500dcedbb3fa25ade51912e33fe06794fb2dc58b2432acf5ae344":
        "the upstream f8d35134 nightly (index)",
}
#: The catalog rows that are an approved build, as the refusals name them.
QWEN4_VLLM_ROWS = ("vLLM at commit f8d35134 (release row vllm-gguf-gb10 on a DGX Spark, "
                   "upstream-nightly-f8d35134 on x86)")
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
    # The amd64 build in that index, as the classic overlay2 store names it.
    "sha256:108b438b4216ebaa08fa59786403ca472229887e31542a171fdf0f79029350a6":
        QWEN4_SGLANG_IMAGE + " (linux/amd64, config digest)",
}
#: What a Qwen4 checkpoint may call itself; the approved builds register each.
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


def qwen4_placement(deployments, shape: ModelShape, runtime: str, nodes: list,
                    warnings: list[str]) -> list:
    """The candidates whose engine image is a build Qwen4 is approved on: the one
    their Docker holds, or the one the reference's digest says a launch would pull.

    Asked of each node's agent, because the digest is what the launch guard
    compares and a tag can name different bytes on two machines. When none
    holds it the set is left alone, so the guard's own refusal names the field.
    """
    if shape.qwen4_cache is None or runtime not in QWEN4_RUNTIMES or len(nodes) < 2:
        return nodes
    adapter = deployments.adapter  # only asked of a Qwen4 shape: a fake may have none

    def held(node_id: str) -> bool:
        try:
            image = adapter.image_for(runtime, [node_id])
            return qwen4_image_approved(runtime, adapter.image_id_for(image, [node_id]))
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
    build = QWEN4_SGLANG_IMAGE if runtime == QWEN4_SGLANG_RUNTIME else QWEN4_VLLM_ROWS
    warnings.append(
        f"Qwen4 on {runtime} runs only on {build}, which "
        f"{', '.join(skipped)} {'does' if one else 'do'} not hold, so the planner left "
        f"{'it' if one else 'them'} out."
    )
    return keep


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


def qwen4_image_approved(runtime: str, image_id: str | None) -> bool:
    return image_id in (QWEN4_SGLANG_IMAGES if runtime == QWEN4_SGLANG_RUNTIME else QWEN4_IMAGES)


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
            f"Qwen4 requires {QWEN4_VLLM_ROWS}, and the selected node's vLLM image_id is "
            f"{image_id or 'not present'}. Each is already that machine's default, except on an "
            "RTX 3090-class card, so an older pin, DERATE_VLLM_IMAGE or the image a stored "
            "deployment was made with is choosing this build: pin the row again in Settings -> "
            "Engines, unset the variable, or launch the model anew. A 3090-class card can pin "
            "the x86 row too, but it loads no GGUF. An x86 card outside compute capability 7.5 "
            "to 12.0 has no such build."
        )
    if incompatible:
        raise ValueError(
            "Qwen4 requires " + QWEN4_VLLM_ROWS + ", TP=PP=EP=DP=1, FP8 KV, "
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
