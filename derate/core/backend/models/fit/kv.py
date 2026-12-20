"""KV cache sizing.

The one calculation everything else in this component leans on, and the one the
field most often gets wrong. Three rules, in order of how much damage getting
them wrong does:

1. ``num_kv_heads``, never ``num_attention_heads``. Llama 3.3 70B has 64 query
   heads over 8 KV heads; the mistake over-charges by exactly 8x.
2. A sliding-window layer caches the window, not the context. GPT-OSS-120B
   windows half its layers at 128 tokens; treating it as fully cached
   over-charges by multiples at long context.
3. Multi-head latent attention caches one compressed vector per layer per
   token, not per-head K and V. DeepSeek-V3 is an order of magnitude cheaper
   than its head count suggests.

A shape that carries a ``cache_layout`` (``resolver/cache_layout.py``) is
priced group by group: full layers cache the context, windowed layers the
window, ``state`` layers a fixed number of bytes per sequence whatever the
context, ``none`` layers nothing, and ``num_loops`` multiplies all of it. A
shape without one -- MLA, encoder-decoder, one stored before the layout
existed -- is priced by the two older fields, exactly as before.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from backend.contracts import ModelShape, ParallelismPlan
from backend.core.humanize import binary_bytes

from .constants import KV_ELEM_BYTES, KV_FALLBACK_DTYPE


def _is_auto(kv_dtype: str | None) -> bool:
    return (kv_dtype or "auto").strip().lower() in ("auto", "", "none", "model")


def kv_elem_bytes(kv_dtype: str, shape: ModelShape | None = None) -> float:
    """Bytes per cached element.

    ``auto`` follows the model's own dtype when that dtype is something a cache
    can actually be stored in, and falls back to bf16 otherwise: a model whose
    *weights* are mxfp4 or fp8 still computes, and so caches, in bf16. A
    checkpoint that declares an fp8 cache is `effective_kv_dtype`'s business.
    """
    key = (kv_dtype or "auto").strip().lower()
    if _is_auto(key):
        own = KV_ELEM_BYTES.get(shape.dtype.lower(), 0.0) if shape is not None else 0.0
        if own >= 2:
            return own
        return KV_ELEM_BYTES[KV_FALLBACK_DTYPE]
    return KV_ELEM_BYTES.get(key, KV_ELEM_BYTES[KV_FALLBACK_DTYPE])


def effective_kv_dtype(kv_dtype: str, shape: ModelShape, runtime: str) -> str:
    """The KV dtype the engine stores when asked for *kv_dtype*. Given no
    ``--kv-cache-dtype``, vLLM takes the precision the checkpoint declares, and
    derate passes none for auto or for any two-byte name
    (`flags.render_kv_cache_dtype`), the gateway's own default among them. No
    other engine here is known to, so for those the request stands, the larger
    charge."""
    declared = getattr(shape, "kv_cache_dtype", None)
    key = (kv_dtype or "auto").strip().lower()
    if declared and runtime == "vllm" and (_is_auto(key) or KV_ELEM_BYTES.get(key) == 2.0):
        return declared
    return kv_dtype


def is_known_kv_dtype(kv_dtype: str) -> bool:
    key = (kv_dtype or "auto").strip().lower()
    return _is_auto(key) or key in KV_ELEM_BYTES


def per_layer_per_token_bytes(shape: ModelShape, kv_dtype: str) -> float:
    """One layer, one token, one sequence, before sharding."""
    elem = kv_elem_bytes(kv_dtype, shape)
    if shape.mla_latent_dim:
        # One compressed latent plus the decoupled RoPE component cached
        # alongside it, not per-head K and V. The RoPE half is not optional:
        # dropping it under-counts DeepSeek-family caches by about 11 percent,
        # in the OOM direction.
        return (shape.mla_latent_dim + shape.effective_mla_rope_dim) * elem
    return 2 * shape.num_kv_heads * shape.effective_head_dim * elem


def _layout(shape: ModelShape):
    """The groups to price, or None for the older reading. MLA keeps its own."""
    layout = getattr(shape, "cache_layout", None)
    return layout if layout and not shape.mla_latent_dim else None


#: The layout kinds that hold K and V, and so shrink with the KV dtype.
_HOLDS_KV = ("full", "window", "stand_in")


def loops_of(shape: ModelShape) -> int:
    """How many passes over the layer stack one token takes (Nanbeige4.2: 2).
    Every pass reads every active weight again, and caches again."""
    return max(1, int(getattr(shape, "num_loops", 1) or 1))


def kv_bytes_per_token(shape: ModelShape, kv_dtype: str) -> float:
    """Bytes one token of one sequence adds to the cache, across all layers,
    before sharding.

    This is the full-attention rate. A sliding window caps the *total*, not the
    rate, so a windowed model's real cache is at or below this figure times the
    context. Use :func:`kv_cache_bytes` when you need the real total.

    Exported for the planner.
    """
    layout = _layout(shape)
    if layout is not None:
        elem = kv_elem_bytes(kv_dtype, shape)
        return loops_of(shape) * sum(
            layers * 2 * heads * dim * elem
            for kind, layers, heads, dim, _window, _state in layout
            if kind in _HOLDS_KV
        )
    return shape.num_layers * per_layer_per_token_bytes(shape, kv_dtype)


def cached_layer_tokens(shape: ModelShape, context: int) -> int:
    """Sum over layers of the tokens each layer actually caches.

    ``num_layers * context`` for a normal model. For an interleaved
    sliding-window model, full layers cache the context and windowed layers
    cache the window.
    """
    context = max(0, int(context))
    if shape.sliding_window and shape.layers_with_full_attention is not None:
        full = min(max(0, shape.layers_with_full_attention), shape.num_layers)
        windowed = shape.num_layers - full
        return full * context + windowed * min(shape.sliding_window, context)
    if shape.sliding_window:
        # Window set but no full-attention count: every layer is windowed.
        return shape.num_layers * min(shape.sliding_window, context)
    return shape.num_layers * context


#: vLLM's cache block, in tokens: what a windowed layer's reservation is
#: rounded up to, plus one block because a window rarely starts on an edge.
KV_BLOCK_TOKENS = 16


def in_flight_tokens(plan: ParallelismPlan, chunk_tokens: int) -> int:
    """Tokens scheduled but not yet settled, which a windowed layer holds on
    top of its window: one prefill chunk per concurrent batch. vLLM runs
    PP + 1 of them under async scheduling, its default
    (`VllmConfig.max_in_flight_tokens`)."""
    return (max(1, plan.pipeline_parallel) + 1) * max(0, int(chunk_tokens))


def _window_tokens(
    window: int, context: int, in_flight: int, block: int = KV_BLOCK_TOKENS
) -> int:
    """Tokens one windowed layer holds: the window when *in_flight* is 0 (what
    decoding reads), else what the engine reserves
    (`SlidingWindowSpec.max_admission_blocks_per_request`)."""
    if in_flight <= 0:
        return min(window, context)
    held = min(window - 1 + in_flight, context)
    return (-(-held // block) + 1) * block


#: What vLLM rounds a hybrid's cache block to, in tokens: 0.35 to 128, 0.28 to
#: 16. The coarser one, so the charge covers both.
HYBRID_BLOCK_ALIGN = 128
#: Blocks a sequence holds per group of state layers with prefix caching on,
#: vLLM's default: the state being written, the one before it, and in 0.35 a
#: prefill checkpoint (`MambaManager.max_allocated_blocks_per_request`).
STATE_BLOCKS = 3


def _hybrid_block(layout, elem: float) -> int:
    """Tokens in one cache block of a model that mixes attention with
    per-sequence state, or 0 when it does not.

    vLLM keeps one pool of equal blocks, so it grows the attention block until
    it is as large as a state and pads the state up to it. Nemotron 3 Nano's
    2 MB Mamba state makes a block 4,224 tokens instead of 16
    (`Platform._align_hybrid_block_size`).
    """
    state = max((g[5] for g in layout), default=0)
    per_token = max(
        (2 * heads * dim * elem for kind, _n, heads, dim, _w, _s in layout
         if kind in _HOLDS_KV), default=0.0,
    )
    if not state or not per_token:
        return 0
    return HYBRID_BLOCK_ALIGN * math.ceil(state / (HYBRID_BLOCK_ALIGN * per_token))


def _group_size(layout) -> int:
    """Layers per cache group in vLLM's pool.

    Layers of one kind share a block table, and every group holds the same
    number of layers, so a kind whose count is not a multiple of this is
    padded up to one and the padding is paid for on every token. The size is
    the smallest kind's count, or the largest's when they are within 1.5x
    (`kv_cache_planning.py` in vLLM 0.35, `kv_cache_utils.py` in 0.28: the
    same rule). 1 when there is one kind, which nothing pads.
    """
    counts: dict[tuple, int] = {}
    for kind, layers, _heads, _dim, window, _state in layout:
        if kind != "none" and layers > 0:
            key = (kind, window)
            counts[key] = counts.get(key, 0) + layers
            if _state and kind != "state":  # it holds a state beside its K and V
                counts[("state", 0)] = counts.get(("state", 0), 0) + layers
    if len(counts) < 2:
        return 1
    low, high = min(counts.values()), max(counts.values())
    return high if high < low * 1.5 else low


def kv_cache_bytes(
    shape: ModelShape, context: int, batch: int, kv_dtype: str, in_flight: int = 0,
    drafted: int = 0,
) -> float:
    """Total KV cache for the whole model, before sharding.

    *in_flight* (`in_flight_tokens`) prices what the engine RESERVES, which is
    what a pool is sized on. Left at 0 it is what a decode step READS.

    Those tokens are a limit on the whole engine, so a pool holds them once,
    beside what each sequence keeps when its prompt is read. vLLM's startup
    line counts them for every sequence. Read that way, a Gemma 3 1B pool it
    put at 6.09 sequences of 8,192 tokens ran 16 of 8,150 and evicted none,
    and Inkling 2 Mini ran 16 where it said 2.96 (spark-26af, 2026-12-20).

    What one sequence reserves is still the engine's own count. Charged
    the window alone, Olmo 3 7B was planned for 16 sequences and vLLM admitted
    12.3; without the group padding, LFM3 1.7B was planned for 16 and admitted
    9.7, its 6 full layers stored as 10 (beds, 2026-12-15).

    A reservation for a hybrid is whole blocks (`_hybrid_block`), and each
    state group holds several, plus one for each of the *drafted* tokens of a
    speculative step. Charged the raw state once, Nemotron 3 Nano at 17,408
    tokens was planned for 16 sequences and vLLM admitted 11.5.
    """
    layout = _layout(shape)
    if layout is not None:
        batch = max(0, int(batch))
        elem = kv_elem_bytes(kv_dtype, shape)
        one = loops_of(shape) * _sequence_bytes(layout, context, elem, in_flight, drafted)
        if in_flight <= 0 or batch < 2:
            return one * batch
        settled = loops_of(shape) * _sequence_bytes(
            layout, context, elem, settled_tokens(in_flight, drafted), drafted)
        return settled * batch + (one - settled)
    return (
        per_layer_per_token_bytes(shape, kv_dtype)
        * cached_layer_tokens(shape, context)
        * max(0, int(batch))
    )


def settled_tokens(in_flight: int, drafted: int = 0) -> int:
    """In-flight tokens of a sequence whose prompt is read: the one or two steps
    of decoding vLLM runs ahead, never less than a block."""
    return min(in_flight, max(KV_BLOCK_TOKENS, 2 * (1 + max(0, int(drafted)))))


def _sequence_bytes(layout, context: int, elem: float, in_flight: int, drafted: int) -> float:
    """One sequence's cache over one pass of the layers (`kv_cache_bytes`)."""
    context = max(0, int(context))
    per_sequence = 0.0
    group = _group_size(layout) if in_flight > 0 else 1
    block = _hybrid_block(layout, elem) if in_flight > 0 else 0
    page = block * max(
        (2 * g[2] * g[3] * elem for g in layout if g[0] not in ("state", "none")),
        default=0.0,
    )
    reserved = -(-context // block) * block if block else context
    for kind, layers, heads, dim, window, state in layout:
        if kind in _HOLDS_KV or (kind == "state" and block):
            layers = -(-layers // group) * group
        if kind == "full":
            per_sequence += layers * reserved * 2 * heads * dim * elem
        elif kind == "window":
            tokens = _window_tokens(window, context, in_flight, block or KV_BLOCK_TOKENS)
            per_sequence += layers * tokens * 2 * heads * dim * elem
        elif kind == "stand_in":
            per_sequence += layers * min(window, context) * 2 * heads * dim * elem
        if state:
            # Beside K and V on a layer that holds both. Its own dtype, set
            # by the model: a KV dtype does not shrink it.
            per_sequence += layers * (
                (STATE_BLOCKS + max(0, int(drafted))) * page if block else state
            )
    return per_sequence


def share_of_slot(
    shape: ModelShape, kv_dtype: str, context: int, tokens: float,
) -> float:
    """What a sequence of *tokens* holds, as a share of one filling *context*.

    A pool is sized for so many full sequences, so a request's price is this
    share of one of them, whatever its layers keep: RWKV-7 holds its whole
    share from the first token, a windowed layer stops growing at its window.
    """
    held = settled_tokens(KV_BLOCK_TOKENS)  # the prefill share is the engine's, not a request's
    whole = kv_cache_bytes(shape, context, 1, kv_dtype, held)
    if whole <= 0:
        return 1.0
    return min(1.0, kv_cache_bytes(shape, min(context, math.ceil(tokens)), 1, kv_dtype, held) / whole)


def measured_seq_bytes(
    estimate: Callable[[int], float], context: int, measured: int, at: int, source: str,
) -> tuple[float, list[str]]:
    """One sequence's cache at *context*, given that a launch at *at* tokens
    held *measured* bytes of it, and what the plan says about that.

    At that context the measurement is the figure. A longer sequence holds at
    least as much and a shorter one at most, so elsewhere it bounds the
    estimate: ignored there, the gate advised "drop context to" a larger one.

    And where the engine needed more than was estimated, the estimate is raised
    by the same share. The gaps measured come in two shapes: LFM3's grew with
    the context (510 MiB a sequence at 59,392 tokens, 821 at 99,328), while
    Nemotron 3's, gpt-oss's and Olmo 3's were the same at every context past
    their window. A share is right for the first. For the second it is too much
    above the context measured, which refuses a launch that may fit, and too
    little below it, which the next launch measures. The whole gap added
    below it instead refused small launches that had always run.
    """
    here, there = estimate(context), estimate(at)
    if at == context:
        told, guessed = binary_bytes(measured), binary_bytes(int(here))
        return float(measured), [
            f"KV cache measured {told} a sequence at {context:,} tokens on {source or 'an earlier launch'}; "
            + ("the estimate agrees" if told == guessed else f"charged that instead of the {guessed} estimate")]
    bound = max if context > at else min
    if there <= 0 or measured <= there:
        return bound(here, float(measured)), []
    more = measured / there
    # vLLM prints two decimals, so a gap under a hundredth is its rounding:
    # charged, since it may be real, and not worth a sentence.
    said = [] if more < 1.01 else [
        f"a launch at {at:,} tokens on {source or 'this engine'} needed {more - 1:.0%} more KV cache than "
        "estimated, so the estimate is raised by as much here"]
    return bound(here * more, float(measured)), said


def kv_shard_heads(shape: ModelShape) -> int:
    """The most tensor-parallel ranks that can split this model's cache."""
    heads = [g[2] for g in _layout(shape) or () if g[0] in _HOLDS_KV]
    return max(1, min([shape.num_kv_heads, *heads]))


def kv_divisor(shape: ModelShape, plan: ParallelismPlan) -> float:
    """How much of the cache one rank holds, as a divisor.

    Tensor parallel shards by KV head; pipeline parallel shards by layer. When
    both are active the divisor is their product.

    Three corrections that keep this honest rather than optimistic:

    - TP cannot shard past ``num_kv_heads``. A runtime asked for TP=8 on a
      model with 4 KV heads replicates the heads instead of splitting them.
    - A layout's groups can have fewer heads than the shape names (Gemma 4's
      global layers: 4 of 16), and those replicate first. The fewest decides
      for all, which over-charges the windowed layers beside them.
    - MLA caches a single latent per token, so there is nothing to split by
      head; every TP rank holds the whole thing.

    The pipeline term charges the busiest stage, matching the weights term.
    Stages are not evenly sized when the layer count does not divide.
    """
    tp = max(1, plan.tensor_parallel)
    pp = max(1, plan.pipeline_parallel)

    if shape.mla_latent_dim:
        tp_div = 1.0
    else:
        tp_div = float(min(tp, kv_shard_heads(shape)))

    return tp_div / stage_fraction(shape, pp)


def stage_fraction(shape: ModelShape, pipeline_parallel: int) -> float:
    """Fraction of the model's layers carried by the busiest pipeline stage.

    Pipeline splits can be uneven. 80 layers over 3 stages is 27/27/26, and the
    node that OOMs is the one holding 27.
    """
    pp = max(1, int(pipeline_parallel))
    if pp <= 1:
        return 1.0
    layers_on_busiest = math.ceil(shape.num_layers / pp)
    return layers_on_busiest / shape.num_layers
