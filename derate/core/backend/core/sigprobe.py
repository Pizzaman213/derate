"""Whether a callable takes a keyword -- a signature probe, not a try/except.

The gateway and the deploy manager compose ports they do not own, and every
additive keyword beyond a frozen signature has to be offered only to an
implementation that declares it. `try/except TypeError` around the call would
also swallow a genuine TypeError raised *inside* the callee, turning a real bug
into a silent fallback, and a retry has to guess which keyword was refused --
guess wrong and it drops the ones that were not.

A ``**kwargs`` counts as declaring every name, so a wrapper that forwards
``**kw`` to something narrower is taken at its word: the narrower callee must
accept the keyword too (`StubPlanner` mirrors the real planner's for that
reason).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any


def accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    """True when *fn* declares keyword *name* or takes ``**kwargs``."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):  # builtins, C callables, exotic proxies
        return False
    for param in sig.parameters.values():
        if param.name == name:
            return True
        if param.kind is inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def accepted_kwargs(fn: Callable[..., Any], **values: Any) -> dict[str, Any]:
    """The keyword arguments *fn* declares, with the unset (None) ones dropped:
    what to spread into a call to a port that may predate some of them."""
    return {
        name: value
        for name, value in values.items()
        if value is not None and accepts_kwarg(fn, name)
    }
