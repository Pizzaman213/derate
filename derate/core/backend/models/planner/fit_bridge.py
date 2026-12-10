"""Capacity questions the planner asks, answered by `backend.models.fit` when
it exports them.

The planner needs exactly two numbers from the fit calculator:

    min_nodes_required(shape, profile, context, max_seqs) -> int
    kv_bytes_per_token(shape, kv_dtype) -> float

`backend.models.fit` owns both and exports them. If it is not importable, or
does not yet export them, this module answers them itself, using the memory
budget from the fit specification so the two implementations agree on method
even before they agree on the last byte.

The fallback is deliberately conservative: it may ask for one node more than
strictly necessary, never one fewer. Over-provisioning produces a slower plan;
under-provisioning produces an OOM five minutes into a model load.

This lives in the planner's own package rather than in ``derate/core/backend/models/fit/``
because that path belongs to the fit calculator. It is imported lazily and by
name (see `default_fit_helpers` below) so the planner never hard-depends on a
module version that might not export what it expects.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Protocol

from backend.contracts import (
    COMM_BUFFER_BYTES,
    EP_EXTRA_BUFFER_BYTES,
    FRAMEWORK_OVERHEAD,
    ModelShape,
    NodeProfile,
    SpeculativeSpec,
)

from .constants import DEFAULT_KV_DTYPE, MAX_NODES_CONSIDERED

log = logging.getLogger(__name__)

# Bytes per KV element. The resolver's quantization table owns weight
# quantization; KV cache dtype is a separate axis and a much shorter list.
_KV_ELEM_BYTES: dict[str, float] = {
    "fp32": 4.0,
    "fp16": 2.0,
    "bf16": 2.0,
    "fp8": 1.0,
    "int8": 1.0,
}

# Prefill chunk used to size compute scratch. `backend.models.fit` owns the
# authoritative value; 2048 is the figure the fit specification names.
_ACTIVATION_CHUNK_TOKENS = 2048


@dataclass(frozen=True)
class GateCharges:
    """What the fit gate charges beyond the shape, handed to the node count.

    One object rather than one more keyword per fact on four planner entry
    points and two gateway call paths: the measured weights, a draft head's
    weights and cache, the multimodal processor cache and the prefill chunk.
    Each was charged by the gate and not by `min_nodes_required`, so the plan
    could stay on one node while the gate refused for want of a second. Every
    field is a `FitRequest` field of the same name, and a test holds them to
    it: a charge the gate gains has to be offered to the node count too.
    """

    weight_bytes: int | None = None
    speculative: SpeculativeSpec | None = None
    extra_replicated_bytes: int = 0
    chunk_tokens: int | None = None
    outside_pool_bytes: int = 0
    outside_pool_bytes_per_token: int = 0

    def kwargs(self) -> dict[str, Any]:
        """The keywords `min_nodes_required` takes, only the ones that are set."""
        out: dict[str, Any] = {}
        if self.weight_bytes:
            out["weight_bytes"] = int(self.weight_bytes)
        if self.speculative is not None:
            out["speculative"] = self.speculative
        if self.extra_replicated_bytes:
            out["extra_replicated_bytes"] = int(self.extra_replicated_bytes)
        if self.chunk_tokens:
            out["chunk_tokens"] = int(self.chunk_tokens)
        if self.outside_pool_bytes:
            out["outside_pool_bytes"] = int(self.outside_pool_bytes)
        if self.outside_pool_bytes_per_token:
            out["outside_pool_bytes_per_token"] = int(self.outside_pool_bytes_per_token)
        return out


class FitHelpers(Protocol):
    """The slice of `backend.models.fit` the planner depends on."""

    def min_nodes_required(
        self,
        shape: ModelShape,
        profile: NodeProfile,
        context: int,
        max_seqs: int,
        kv_dtype: str = DEFAULT_KV_DTYPE,
        weight_bytes: int | None = None,
        *,
        speculative: SpeculativeSpec | None = None,
        extra_replicated_bytes: int = 0,
        chunk_tokens: int | None = None,
        outside_pool_bytes: int = 0,
        outside_pool_bytes_per_token: int = 0,
    ) -> int: ...

    def kv_bytes_per_token(self, shape: ModelShape, kv_dtype: str) -> float: ...


def kv_elem_bytes(kv_dtype: str) -> float:
    return _KV_ELEM_BYTES.get(kv_dtype.lower(), 2.0)


def kv_bytes_per_token(shape: ModelShape, kv_dtype: str = DEFAULT_KV_DTYPE) -> float:
    """KV bytes for one token across all layers, before any sharding.

    Uses ``num_kv_heads``, not ``num_attention_heads``. Under GQA those differ by
    the grouping ratio -- 8x on Llama 3.3 70B -- and using the query head count
    is the most common over-estimate in this field.

    For a sliding-window model this returns the marginal cost of one more token
    of context, which is the full-attention layers only: windowed layers stop
    growing once the window is full. The windowed layers' fixed cost is charged
    by ``kv_total_bytes``, which knows the context length.
    """
    elem = kv_elem_bytes(kv_dtype)

    if shape.mla_latent_dim:
        # Multi-head latent attention caches one compressed vector per layer per
        # token, plus the decoupled RoPE component cached alongside it -- never
        # the latent alone. Dropping the RoPE half under-counts a DeepSeek-family
        # cache by roughly 11 percent, in the OOM direction.
        return (
            shape.num_layers
            * (shape.mla_latent_dim + shape.effective_mla_rope_dim)
            * elem
        )

    per_layer = 2 * shape.num_kv_heads * shape.effective_head_dim * elem
    if shape.sliding_window and shape.layers_with_full_attention is not None:
        return per_layer * shape.layers_with_full_attention
    return per_layer * shape.num_layers


def kv_total_bytes(
    shape: ModelShape, kv_dtype: str, context: int, batch: int
) -> float:
    """Total KV cache for ``batch`` sequences at ``context`` tokens, unsharded."""
    elem = kv_elem_bytes(kv_dtype)

    if shape.mla_latent_dim:
        # Same correction as kv_bytes_per_token: latent plus decoupled RoPE,
        # never the latent alone.
        per_token = (
            shape.num_layers
            * (shape.mla_latent_dim + shape.effective_mla_rope_dim)
            * elem
        )
        return per_token * context * batch

    per_layer_per_token = 2 * shape.num_kv_heads * shape.effective_head_dim * elem

    if shape.sliding_window and shape.layers_with_full_attention is not None:
        full = shape.layers_with_full_attention
        windowed = max(0, shape.num_layers - full)
        # Full layers cache the whole context; windowed layers cache the window.
        # Treating a windowed model as fully cached over-estimates by multiples.
        layer_tokens = full * context + windowed * min(shape.sliding_window, context)
        return per_layer_per_token * layer_tokens * batch

    return per_layer_per_token * shape.num_layers * context * batch


def activation_bytes(
    shape: ModelShape, batch: int, chunk_tokens: int | None = None
) -> float:
    """Logits buffer plus compute scratch. Replicated on every node."""
    logits = shape.vocab_size * batch * 4
    scratch = (chunk_tokens or _ACTIVATION_CHUNK_TOKENS) * shape.hidden_size * 4 * 6
    return logits + scratch


def min_nodes_required(
    shape: ModelShape,
    profile: NodeProfile,
    context: int,
    max_seqs: int,
    kv_dtype: str = DEFAULT_KV_DTYPE,
    weight_bytes: int | None = None,
    *,
    speculative: SpeculativeSpec | None = None,
    extra_replicated_bytes: int = 0,
    chunk_tokens: int | None = None,
    outside_pool_bytes: int = 0,
    outside_pool_bytes_per_token: int = 0,
) -> int:
    """Fewest nodes of this profile that can hold the model at this workload.

    ``weight_bytes`` is the resolver's measured on-disk total. Unlike the
    calculator, which prefers any positive measured figure, this fallback takes
    the larger of the two: it is a floor, and a measured figure below the
    formula would make it optimistic. The other keywords are the rest of what
    the gate charges, on the busiest-rank rule below: a draft head's weights
    whole on one rank, its drafted positions and own cache with the KV, the
    processor cache replicated, and ``chunk_tokens`` sizing the scratch.

    Walks the node count upward and charges the same budget the fit calculator
    charges, with one deliberate simplification: rather than searching TP and PP
    shards separately the way the real calculator does, every candidate ``n`` is
    charged as the real calculator charges its *busiest pipeline stage* --
    ``ceil(num_layers / n) / num_layers`` of the shardable weights and KV,
    never a flat ``1/n``. An even divide is optimistic whenever the layer count
    does not divide evenly by ``n`` (80 layers over 3 nodes is 27/27/26, and the
    node holding 27 is the one that OOMs); charging the ceil'd fraction is what
    keeps this fallback's own docstring promise -- it may ask for one node more
    than strictly necessary, never one fewer. Activations and framework
    overhead are replicated, and communication buffers only appear once
    anything is sharded at all. Returns ``MAX_NODES_CONSIDERED`` when nothing in
    range works, which the caller surfaces rather than silently truncating.
    """
    usable = profile.usable_memory()
    # Vision params come OUT of the shardable pool and are charged whole in
    # `replicated` below, exactly as `calculator.weight_bytes_per_rank` does.
    # Until 2026-09-11 they were left in `weights` as well and added again as
    # `replicated`, so a vision checkpoint was charged its tower twice.
    vision = min(max(0, shape.vision_params), shape.total_params)
    weights = (shape.total_params - vision) * shape.bytes_per_param()
    replicated = vision * shape.bytes_per_param()
    if weight_bytes and weight_bytes > weights + replicated:
        weights = float(weight_bytes) - replicated
    # Routed experts are deliberately NOT divided by an expert-parallel degree
    # here, though the real calculator now divides them. This function has no
    # plan -- it is searching for a node COUNT -- and its whole promise is that
    # it may ask for one node more than strictly necessary and never one fewer.
    # Dividing experts would make it optimistic, which is the one direction a
    # floor may not move.
    kv = kv_total_bytes(shape, kv_dtype, context, max_seqs)
    replicated += max(0, int(extra_replicated_bytes))
    # What the engine holds outside its pool, on every rank, as the gate charges it.
    replicated += max(0, int(outside_pool_bytes)) + max(0, int(outside_pool_bytes_per_token)) * max(0, int(context))
    # The draft, as `fit.calculator.speculative_{weight,kv}_bytes_per_rank`
    # charge it but whole on one rank: this module may not import that one.
    draft = 0.0
    if speculative is not None:
        draft = float(max(0, speculative.draft_bytes))
        k = max(0, int(speculative.num_speculative_tokens))
        ratio = max(0.0, float(speculative.draft_kv_ratio or 0.0))
        kv += kv_bytes_per_token(shape, kv_dtype) * k * max_seqs + kv * ratio
    activations = activation_bytes(shape, max_seqs, chunk_tokens)
    layers = max(1, shape.num_layers)

    for n in range(1, MAX_NODES_CONSIDERED + 1):
        if n == 1:
            comm = 0.0
            stage_fraction = 1.0
        else:
            comm = float(COMM_BUFFER_BYTES)
            # Expert-parallel staging is the term other planners forget, and
            # forgetting it is what produces a config that passes a fit check
            # and then OOMs on the first batch. Charge it whenever a MoE model
            # is sharded at all.
            if shape.is_moe:
                comm += float(EP_EXTRA_BUFFER_BYTES)
            stage_fraction = math.ceil(layers / n) / layers

        needed = (
            (weights + kv) * stage_fraction
            + activations
            + replicated
            + draft
            + comm
            + FRAMEWORK_OVERHEAD
        )
        if needed <= usable:
            return n

    return MAX_NODES_CONSIDERED


class _FallbackFit:
    """Object form of the functions above, matching the ``FitHelpers`` protocol."""

    source = "planner-fallback"

    min_nodes_required = staticmethod(min_nodes_required)
    kv_bytes_per_token = staticmethod(kv_bytes_per_token)


def default_fit_helpers() -> FitHelpers:
    """`backend.models.fit`'s helpers if they exist, the conservative fallback otherwise.

    Imported lazily and by name so that the planner does not hard-depend on a
    module that may land after it, and so that a partially written fit package
    does not take the planner down with it. Either way, swapping in the
    fallback changes the capacity arithmetic a plan's reason and warnings rest
    on, so it is never silent: falling back logs a warning naming why, at
    import time, once per process -- not buried behind a passed exception a
    reader would have to go looking for.
    """
    try:
        from backend.models import fit as _fit  # noqa: PLC0415

        if hasattr(_fit, "min_nodes_required") and hasattr(_fit, "kv_bytes_per_token"):
            return _fit  # type: ignore[return-value]
        log.warning(
            "backend.models.fit is importable but does not export "
            "min_nodes_required/kv_bytes_per_token; planner falling back to "
            "its own conservative capacity arithmetic (source=%r)",
            _FallbackFit.source,
        )
    except Exception:
        log.warning(
            "backend.models.fit is not importable; planner falling back to its "
            "own conservative capacity arithmetic (source=%r) instead of "
            "the real fit calculator",
            _FallbackFit.source,
            exc_info=True,
        )
    return _FallbackFit()
