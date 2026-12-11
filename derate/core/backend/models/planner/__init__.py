"""The planner: which engine, which machines, which GPUs, which split.

    from backend.models.planner import Ask, place
    placement = place(Ask(shape, nodes, runtime, kv_dtype, context, concurrency), fit)

README.md is the whole design in five rules.
"""

from .engines import pick as pick_engine
from .place import Ask, Placement, Refused, place
from .shape import DegreeRefusal, IllegalDegrees, check_degrees, legal_tp
from .slots import per_machine

__all__ = [
    "Ask",
    "DegreeRefusal",
    "IllegalDegrees",
    "Placement",
    "Refused",
    "check_degrees",
    "legal_tp",
    "per_machine",
    "pick_engine",
    "place",
]
