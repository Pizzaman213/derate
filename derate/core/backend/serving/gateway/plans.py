"""The planner question both `/api/plan` and the quantization ladder ask.

Shared rather than imported from one router into the other: the ladder places
its rows the way the Verdict card places the model, and the only way to keep
that true is for both to ask through the same function with the same link.
"""

from __future__ import annotations

import logging

from backend.core.sigprobe import accepts_kwarg

log = logging.getLogger("gateway.plans")


def worst_link(links, node_ids: list[str]):
    """The slowest all-reduce path across these machines, or None.

    None for one machine (there is no wire) and when the lookup fails, which is
    logged: the planner then treats the link as unmeasured, which is the
    honest reading of a lookup that did not answer.
    """
    if len(node_ids) < 2:
        return None
    try:
        return links.worst_all_reduce(list(node_ids))
    except Exception:
        log.exception("link lookup failed while planning")
        return None


def rank_plans(
    planner,
    shape,
    nodes,
    link,
    target,
    concurrency,
    *,
    context_length,
    kv_dtype,
    allow_mixed_hardware,
    speculative_window=1,
    memory=None,
):
    """The ranked plans, best first, from whichever surface this planner has.

    `alternatives` is the planner's own extra API and is what `plan` calls
    internally, so asking for the whole list costs nothing beyond the one call
    that was already happening. A planner exposing only the frozen port still
    works; it just cannot say what it ranked second.

    Every keyword beyond the frozen five is offered only to a method whose
    signature declares it, never by catching a TypeError and retrying: a retry
    has to guess which keyword was refused, and guessing wrong drops the ones
    that were not -- `context_length` and `kv_dtype` included. `speculative_window`
    is offered only above one and `memory` only when given, so an ordinary plan
    asks exactly what it asked before either existed.
    """
    alternatives = getattr(planner, "alternatives", None)
    method = alternatives if callable(alternatives) else planner.plan
    offered = {
        "context_length": context_length,
        "kv_dtype": kv_dtype,
        "speculative_window": speculative_window if speculative_window > 1 else None,
        "memory": memory,
    }
    if callable(alternatives):
        offered["allow_mixed_hardware"] = allow_mixed_hardware
    kwargs = {
        name: value
        for name, value in offered.items()
        if value is not None and accepts_kwarg(method, name)
    }
    ranked = method(shape, nodes, link, target, concurrency, **kwargs)
    return ranked if callable(alternatives) else [ranked]
