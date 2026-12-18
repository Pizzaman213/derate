"""How fast a plan decodes: bytes read per token, the rate, and what drafting does to it.

`speed.py` holds what was measured and fits a step's cost to it. This turns a
shape, a machine and a cache into the figures a verdict shows: the decode range,
the ceiling per user, the prefill floor, and the speculative range and best k.
The gate (`calculator.py`) reads it; nothing here decides whether a plan fits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from backend.contracts import ModelShape, SpeculativeSpec

from . import speed
from .kv import loops_of


def weight_bytes_per_token(shape: ModelShape) -> float:
    """Weight bytes one decoded token reads: the active weights, once a pass."""
    return shape.effective_active_params * shape.bytes_per_param() * loops_of(shape)


@dataclass(frozen=True)
class DecodeFacts:
    """What is known about decoding on the machine a plan is for: its GPU, the
    rates this cluster measured on it, and whether the engine is the one
    `speed.MEASURED` was taken under."""

    gpu_name: str = ""
    measured: tuple[speed.SpeedSample, ...] = ()
    shipped: bool = True


def decode_estimate(
    shape: ModelShape,
    bandwidth_gbps: float,
    kv_read_bytes: float,
    facts: DecodeFacts = DecodeFacts(),
) -> speed.Estimate | None:
    """One decode step's fastest and slowest time; None with no bandwidth.

    ``kv_read_bytes`` is the unsharded cache for one sequence, matching the
    unsharded weight term: tensor parallel divides both the bytes and multiplies
    the aggregate bandwidth, so the ratio holds.
    """
    bytes_per_token = weight_bytes_per_token(shape) + max(0.0, kv_read_bytes)
    if bandwidth_gbps <= 0 or bytes_per_token <= 0:
        return None
    return speed.estimate(
        facts.gpu_name,
        bandwidth_gbps,
        bytes_per_token,
        speed.moe_blocks(shape),
        model_id=shape.model_id,
        weight_bytes=weight_bytes_per_token(shape),
        measured=facts.measured,
        shipped=facts.shipped,
    )


def predict_decode_tps(
    shape: ModelShape,
    bandwidth_gbps: float,
    kv_read_bytes: float,
    facts: DecodeFacts = DecodeFacts(),
) -> float:
    """Decode tokens per second, single stream: the SLOW end of the estimate,
    which is the one `DEGRADED_TPS_THRESHOLD` judges and the router seeds from.

    Decoding one token reads every **active** weight plus the whole cache for
    that sequence, then pays the machine's time per step and per expert block
    (`fit/speed.py`, with the measurements behind it). 0.0 when nothing knows
    the bandwidth.
    """
    found = decode_estimate(shape, bandwidth_gbps, kv_read_bytes, facts)
    return 1e3 / found.slow_ms if found else 0.0


def bandwidth_ceiling_tps(
    shape: ModelShape,
    bandwidth_gbps: float,
    kv_read_bytes: float,
    users: int,
    facts: DecodeFacts = DecodeFacts(),
) -> float:
    """Decode tok/s EACH, for `users` sequences decoding together, if reading
    memory is all that slows them.

    One step reads the active weights once and every sequence's cache. At one
    user this IS `predict_decode_tps` -- it is computed by it -- which is what
    ties the users chart to the number on the Verdict card: the LOW end of the
    estimate there. With more users it is a ceiling in one respect only: past a
    few, decode turns compute-bound, and nothing here models that.
    """
    return predict_decode_tps(
        shape, bandwidth_gbps, max(0.0, kv_read_bytes) * max(1, int(users)), facts
    )


def prefill_floor_seconds(
    shape: ModelShape,
    prompt_tokens: int,
    tflops: float,
    tensor_parallel: int,
) -> float | None:
    """Seconds to prefill one prompt, as a FLOOR, from measured compute.

    ``2 * active_params * prompt_tokens`` FLOPs over the measured matmul rate,
    split across the tensor-parallel ranks. Dense weights only -- attention
    FLOPs, scheduling and queueing are excluded -- and no efficiency constant,
    so the real first token is never sooner than this. The compute counterpart
    of the decode ceiling. None when there is no rate to divide by.
    """
    if not tflops or tflops <= 0:
        return None
    return (
        2 * shape.effective_active_params * loops_of(shape) * prompt_tokens
        / (tflops * 1e12 * max(1, int(tensor_parallel)))
    )


def speculative_decode_tps_range(
    shape: ModelShape,
    bandwidth_gbps: float,
    kv_read_bytes: float,
    spec: SpeculativeSpec,
    facts: DecodeFacts = DecodeFacts(),
) -> tuple[float, float]:
    """Decode tokens per second under speculative decoding, floor and ceiling.

    One verify step reads every active weight once, exactly as an ordinary
    decode step does, and settles up to ``k + 1`` positions instead of one. It
    also reads the draft's own weights ``k`` times to produce those tokens. So
    against the ordinary rate:

    * **ceiling** -- every drafted token accepted::

          base * (k + 1) / (1 + k * draft_ratio)

    * **floor** -- none accepted, and the draft read for nothing::

          base / (1 + k * draft_ratio)

    where ``draft_ratio`` is the draft's parameters over the model's active
    ones, so the draft's own bandwidth cost is already subtracted from both
    ends. That makes the ceiling tighter than a bare ``(k+1)x``, and it makes
    the floor **lower than the ordinary rate**, which is the half of this that
    a recommendation must not hide: speculative decoding on a workload that
    never accepts a draft is slower than not using it.

    What decides where in that range a real workload lands is the acceptance
    rate, and derate does not measure acceptance rate. There is deliberately no
    assumed constant in this function -- an estimate here would be a throughput
    figure this project cannot back, which is the one thing every number on
    these screens is supposed not to be. Both ends are returned; the caller
    states them both.

    ngram has ``draft_params == 0``, so its floor is the ordinary rate exactly
    and its ceiling is ``(k + 1)x``: it reads no weights to draft with.
    """
    base = predict_decode_tps(shape, bandwidth_gbps, kv_read_bytes, facts)
    k = max(0, int(spec.num_speculative_tokens))
    if base <= 0 or k == 0:
        return base, base
    overhead = speculative_overhead(k, draft_ratio(shape, spec.draft_params))
    return base / overhead, base * (k + 1) / overhead


def draft_ratio(shape: ModelShape, draft_params: int) -> float:
    """The draft's parameters over the model's active ones.

    Zero for ngram, which reads no weights to draft with, and zero for a shape
    that reports no active parameters -- in both cases the draft costs no
    bandwidth and the overhead term below collapses to 1.
    """
    active = shape.effective_active_params or 0
    return (max(0, draft_params) / active) if active > 0 else 0.0


def speculative_overhead(k: int, ratio: float) -> float:
    """What a verify step costs in bandwidth, relative to an ordinary one.

    ``1 + k * ratio``: the target's weights are read once either way, plus the
    draft's weights once per drafted token. Factored out rather than written
    twice because it is the denominator of BOTH the range this module states
    and the measured figure ``speculative_best_k`` solves for -- and a second
    copy is how the two would come to disagree about the same launch.
    """
    return 1.0 + max(0, int(k)) * max(0.0, ratio)


@dataclass(frozen=True)
class KPoint:
    """What one drafted-token count is worth, given measured acceptance."""

    k: int
    #: Drafted tokens settled per step, measured. Not counting the bonus token.
    expected_accepted: float
    tps: float


def speculative_best_k(
    base_tps: float, ratio: float, accept_cumulative: Sequence[float]
) -> list[KPoint]:
    """Throughput at every drafted-token count, from measured acceptance.

    ``accept_cumulative[i]`` is the fraction of draft rounds in which position
    ``i`` was accepted -- vLLM's own
    ``num_accepted_tokens_per_pos / num_drafts``. It is CUMULATIVE, not
    conditional: a draft is only checked at position 2 if position 1 was
    accepted first. That is what makes the sum below correct without assuming
    the positions are independent, which they are not.

        E[accepted](k) = sum(accept_cumulative[:k])
        TPS(k)         = base * (1 + E[accepted](k)) / (1 + k * ratio)

    The two ends of ``speculative_decode_tps_range`` are the two ends of this:
    all-ones acceptance reproduces its ceiling exactly and all-zeros its floor,
    so a measured point always lands inside the range the screen already
    showed. Both are asserted in the tests, because that invariant is the only
    thing tying this number to the claim it narrows.

    Returns a point per ``k`` from 1 to however many positions were measured,
    in order. ``max(..., key=tps)`` is the best one; it is deliberately not
    computed here, so a caller can show the curve rather than only its peak --
    the shape is what says whether the optimum is sharp or flat.
    """
    if base_tps <= 0:
        return []
    points: list[KPoint] = []
    running = 0.0
    for k, share in enumerate(accept_cumulative, start=1):
        running += max(0.0, float(share))
        points.append(
            KPoint(
                k=k,
                expected_accepted=running,
                tps=base_tps * (1.0 + running) / speculative_overhead(k, ratio),
            )
        )
    return points


def rate_range(full: float, empty: float) -> str:
    """The two ends of one estimate, as a range. "50 at short context, falling
    to 20" read as two promises; ``decode_basis`` says what the ends are."""
    low, high = (f"{rate:.1f}" if rate < 10 else f"{rate:.0f}" for rate in sorted((full, empty)))
    return low if low == high else f"between {low} and {high}"
