"""What stands between a healthy port and READY.

The manager hands in what it holds (the canary, a ``post`` bound to the
backend, the launch log, two small callbacks) and gets back a reason to refuse
the launch, or None. Kept here rather than in ``deploy/manager.py`` so that
file, which is already far over its size budget, does not carry the decision logic.

Only definite evidence refuses. A check that raises, or cannot tell, is logged
and ignored: these exist to catch a launch that is broken, not to add a new way
for a working one to fail.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from . import ibcheck
from .canary import Post

logger = logging.getLogger(__name__)


def refusal(
    *,
    canary: Callable[..., Any] | None,
    post: Post,
    model: str,
    hosts: int,
    log_lines: Iterable[str],
    scrub: Callable[[str], str],
    on_degraded: Callable[[str], None],
) -> str | None:
    """A sentence to fail the launch with, or None to let it become READY.

    ``canary`` is None for a model that does not chat (embedding, audio) and
    when the health probe is a test double: nothing is asked of it then.
    ``on_degraded`` is told about an interconnect that fell back to TCP; that
    is reported and never refused, because the launch does work, slowly.
    """
    if canary is not None:
        try:
            result = canary(post, model=model)
        except Exception:
            logger.debug("canary could not run", exc_info=True)
        else:
            if result.failed:
                return scrub(result.detail)
    if hosts > 1:
        interconnect = ibcheck.assess(log_lines)
        if interconnect.failed:
            on_degraded(interconnect.detail)
    return None
