"""Did NCCL actually bind the InfiniBand fabric?

Without ``--device /dev/infiniband`` (or with the fabric down) NCCL reports
``NET/IB : No device found`` and silently drops to TCP over the management LAN:
243 us for an 8 KB all-reduce against 17 us over RoCE, and nothing else says
so. The two lines are the only evidence there is, and both are NCCL's own.

**It can only decide when NCCL printed.** NCCL prints those lines at its INFO
log level, so a launch run without ``NCCL_DEBUG=INFO`` yields no line either
way, and the honest answer then is ``inconclusive``, never ``ok``. Making a
multi-rank launch print them is a separate change to the NCCL environment and
is not made here.
"""

from __future__ import annotations

from collections.abc import Iterable

from .result import CheckResult, failed, inconclusive, ok

BOUND_MARK = "NET/IB : Using"
NO_DEVICE_MARK = "NET/IB : No device found"


def assess(lines: Iterable[str]) -> CheckResult:
    bound = None
    for line in lines:
        if NO_DEVICE_MARK in line:
            return failed(
                "NCCL found no InfiniBand device and fell back to TCP over the "
                "management network: %s" % line.strip()[:200]
            )
        if bound is None and BOUND_MARK in line:
            bound = line.strip()[:200]
    if bound:
        return ok(bound)
    return inconclusive(
        "NCCL printed neither line (it only does at NCCL_DEBUG=INFO), so the "
        "interconnect transport is unknown"
    )
