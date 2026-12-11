"""The link lookup both `/api/plan` and the quantization ladder hand the planner.

Shared rather than imported from one router into the other, so both ask with
the same link.
"""

from __future__ import annotations

import logging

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
