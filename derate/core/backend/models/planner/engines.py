"""Which engine serves a model, when the operator named none.

Rule 2 of the README. An engine is eligible when it loads this architecture
in this format and quantization (the resolver's `supported_by`, which reads
the engine image's own registry when it has been probed) and at least one
machine here can run it (an image for that CPU architecture, and the memory
pool the engine serves from). The first eligible engine in `ENGINES` order
wins; when none is, the refusal names every engine and why.

Both questions are passed in rather than imported so this file stays a rule
and not a second copy of the checks.
"""

from __future__ import annotations

from collections.abc import Callable

from backend.contracts import ModelShape, NodeProfile
from backend.models.Drate_infrince.engines import ENGINES

#: (shape, engine) -> (loads it?, why not)
Supports = Callable[[ModelShape, str], tuple[bool, str]]
#: (engine, machines) -> the machines it can run on
Runnable = Callable[[str, list[NodeProfile]], list[NodeProfile]]


def pick(shape: ModelShape, nodes: list[NodeProfile], *, supports: Supports, runnable: Runnable) -> str:
    """The engine to serve *shape* with. Raises `ValueError` naming every
    engine's reason when none can."""
    why_not: list[str] = []
    for name in ENGINES:
        ok, reason = supports(shape, name)
        if not ok:
            why_not.append(f"{name}: {reason}")
            continue
        if not runnable(name, nodes):
            why_not.append(f"{name}: no machine here can run it")
            continue
        return name
    raise ValueError(
        f"No engine here can serve {shape.model_id} as {shape.dtype}. "
        + "; ".join(why_not)
        + "."
    )
