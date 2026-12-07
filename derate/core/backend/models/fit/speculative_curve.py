"""Measured acceptance curves and the verify-step cost shared with the fit gate."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


def speculative_overhead(k: int, ratio: float) -> float:
    """What a verify step costs in bandwidth, relative to an ordinary one.

    ``1 + k * ratio``: the target's weights are read once either way, plus the
    draft's weights once per drafted token. Factored out rather than written
    twice because it is the denominator of BOTH the range the calculator states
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
