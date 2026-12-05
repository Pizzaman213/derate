"""One automatic choice, as the screen and the audit see it."""

from __future__ import annotations

from dataclasses import dataclass, field

#: The sentence rests on a record taken on this hardware.
MEASURED = "measured"
#: The sentence rests on a rule about the model or the cluster.
RULE = "rule"


@dataclass(frozen=True)
class Choice:
    """A setting derate picked because the request left it open."""

    #: The request field this fills (``runtime``, ``variant``...).
    field: str
    value: str
    #: One sentence, rendered verbatim beside the control.
    reason: str
    evidence: str = RULE
    #: What else was considered and why it lost or was refused, in the order
    #: considered: ``(value, sentence)``.
    passed_over: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return {
            "field": self.field,
            "value": self.value,
            "reason": self.reason,
            "evidence": self.evidence,
            "passed_over": [{"value": v, "reason": r} for v, r in self.passed_over],
        }
