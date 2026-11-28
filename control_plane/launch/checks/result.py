"""What a check says. Three answers, because two would hide the third."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Status = Literal["ok", "failed", "inconclusive"]


@dataclass(frozen=True)
class CheckResult:
    """``inconclusive`` is absence of evidence: the check could not tell, and
    the caller must not read it as ``failed`` (the same rule as the adapter's
    three-valued ``is_running``)."""

    status: Status
    detail: str = ""

    @property
    def failed(self) -> bool:
        return self.status == "failed"

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def ok(detail: str = "") -> CheckResult:
    return CheckResult("ok", detail)


def failed(detail: str) -> CheckResult:
    return CheckResult("failed", detail)


def inconclusive(detail: str) -> CheckResult:
    return CheckResult("inconclusive", detail)
