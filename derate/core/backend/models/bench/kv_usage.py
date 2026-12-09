"""Observed KV cache use: how much of its reservation a deployment really held.

The gate reserves every sequence at full context. The gateway's metrics loop
folds each scrape of vLLM's `kv_cache_usage_perc`, running/waiting gauges and
preemption counter into one record per served name, KV width and context
(`measurements/kv`), and a launch with ``kv_reserve="measured"`` reserves the
recorded peak plus headroom instead (`measured_kv_reservation`). A record for
another width or context MISSES: usage is a fraction of one reservation.

Split out of `measurements.py`, whose other records it follows the shape of.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.core.paths import data_dir
from backend.models.bench.measurements import _UNSAFE  # one filename rule for every record

log = logging.getLogger(__name__)

KV_USAGE_SUBDIR = "measurements/kv"

#: At or above this share of the reservation a window counts as FULL. A full
#: cache's peak is a floor, not a measurement -- the engine would have held
#: more had there been room -- so a record that ever saw one is never used to
#: shrink a reservation. vLLM's `kv_cache_usage_perc` counts evictable
#: prefix-cache blocks as free, so a full reading is genuine pressure.
KV_SATURATED_USAGE = 0.95

#: Windows a record needs before it may shrink anything. At the gateway's
#: 10 s scrape that is ten minutes of evidence; a launch that served for one
#: minute says nothing about what it will be asked to hold.
KV_MIN_SAMPLES = 60

#: Default multiplier over the measured peak when the policy is `measured`.
#: The peak is a GAUGE read once per scrape, so a burst between two reads is
#: missed; the margin covers that, and a preemption on the shrunk reservation
#: (which marks the record saturated) puts the next launch back at worst case.
KV_MEASURED_HEADROOM = 1.25


def kv_usage_records_dir() -> Path:
    return data_dir() / KV_USAGE_SUBDIR


def _width(kv_dtype: str | None) -> str:
    return (kv_dtype or "auto").strip().lower() or "auto"


def _kv_key(served_name: str, kv_dtype: str | None, context_length: int) -> str:
    """The record's filename. The readable name is cut and sanitized, so two
    served names can share it ("org/m", "org:m"); a short hash of the RAW name
    keeps them apart, and only the name part is ever truncated, so the width
    and the context always survive in the key."""
    name = _UNSAFE.sub("-", served_name).strip("-")[:120]
    tag = hashlib.sha256(served_name.encode("utf-8")).hexdigest()[:12]
    return f"{name}--{tag}--{_UNSAFE.sub('-', _width(kv_dtype))}--{int(context_length)}.json"


def _finite(value: float | None) -> float:
    """A gauge reading, or 0 for one that is absent or not a number. A +Inf
    from an engine's /metrics would otherwise ride the max() for ever and
    make the record unserializable as JSON."""
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


@dataclass(frozen=True)
class KvUsageRecord:
    """The most of its KV reservation one served model has actually held.

    Production traffic, like :class:`WorkloadRecord`, and keyed on the served
    name -- plus the two things that change what a byte of it means: the
    element width and the context. ONE record describes ONE reservation:
    ``fold_kv_usage`` starts over whenever ``reserved_bytes`` changes, so a
    peak measured against a large cache is never read against a small one.

    Bytes are PER RANK, the unit the fit gate's ``breakdown.kv_cache`` and the
    engine's ``--kv-cache-memory-bytes`` are both in.
    """

    served_name: str
    kv_dtype: str
    context_length: int
    reserved_bytes: int
    peak_used_bytes: int = 0
    #: The worst case the gate APPROVED for the plan this was measured under,
    #: per rank. A replan under the same name (another TP degree, other
    #: nodes) moves it, and a peak measured against one plan's ranks says
    #: nothing about another's. 0 on a record from before the field: misses.
    approved_bytes: int = 0
    peak_usage: float = 0.0
    peak_running: float = 0.0
    peak_waiting: float = 0.0
    preemptions: float = 0.0
    samples: int = 0
    since: float = 0.0
    measured_at: float = 0.0

    @property
    def saturated(self) -> bool:
        """The cache ran out at least once: the peak is a floor, not a fact."""
        return self.peak_usage >= KV_SATURATED_USAGE or self.preemptions > 0

    def filename(self) -> str:
        return _kv_key(self.served_name, self.kv_dtype, self.context_length)


def fold_kv_usage(
    previous: KvUsageRecord | None,
    *,
    served_name: str,
    kv_dtype: str | None,
    context_length: int,
    reserved_bytes: int,
    usage: float,
    approved_bytes: int = 0,
    running: float | None,
    waiting: float | None,
    preemptions: float | None,
    now: float,
) -> KvUsageRecord:
    """One scrape window folded into the record. Pure.

    A usage reading that is not a finite number is not a sample: sixty NaN
    readings must not count as ten minutes of evidence that nothing was used.
    """
    width = _width(kv_dtype)
    try:
        usable = math.isfinite(float(usage))
    except (TypeError, ValueError, OverflowError):
        usable = False
    if not usable:
        return previous if previous is not None else KvUsageRecord(
            served_name=served_name, kv_dtype=width, context_length=int(context_length),
            reserved_bytes=int(reserved_bytes), since=now,
        )
    usage = min(1.0, max(0.0, float(usage)))
    if (
        previous is None
        or previous.reserved_bytes != reserved_bytes
        or previous.approved_bytes != approved_bytes
        or previous.kv_dtype != width
        or previous.context_length != context_length
    ):
        previous = KvUsageRecord(
            served_name=served_name,
            kv_dtype=width,
            context_length=int(context_length),
            reserved_bytes=int(reserved_bytes),
            approved_bytes=int(approved_bytes),
            since=now,
        )
    used = int(usage * reserved_bytes)
    return KvUsageRecord(
        served_name=served_name,
        kv_dtype=width,
        context_length=int(context_length),
        reserved_bytes=int(reserved_bytes),
        approved_bytes=int(approved_bytes),
        peak_used_bytes=max(previous.peak_used_bytes, used),
        peak_usage=max(previous.peak_usage, usage),
        peak_running=max(previous.peak_running, _finite(running)),
        peak_waiting=max(previous.peak_waiting, _finite(waiting)),
        preemptions=previous.preemptions + max(0.0, _finite(preemptions)),
        samples=previous.samples + 1,
        since=previous.since or now,
        measured_at=now,
    )


def save_kv_usage(record: KvUsageRecord, *, directory: Path | None = None) -> Path | None:
    target = directory or kv_usage_records_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
        path = target / record.filename()
        path.write_text(json.dumps(asdict(record), indent=2, sort_keys=True))
        return path
    except OSError:
        log.warning("could not write the KV usage record", exc_info=True)
        return None


def load_kv_usage(
    served_name: str,
    kv_dtype: str | None,
    context_length: int,
    *,
    directory: Path | None = None,
) -> KvUsageRecord | None:
    """The record for exactly this name, width and context, or None. A record
    for any other width or context MISSES rather than approximating."""
    target = directory or kv_usage_records_dir()
    try:
        raw = json.loads((target / _kv_key(served_name, kv_dtype, context_length)).read_text())
        record = KvUsageRecord(**raw)
    except Exception:
        return None
    # The key is a hash and a cut-down name; the record's own fields are the
    # proof it is this deployment's, at this width and this context.
    if (record.served_name, record.kv_dtype, record.context_length) != (
        served_name, _width(kv_dtype), int(context_length)
    ):
        return None
    return record


@dataclass(frozen=True)
class KvReservation:
    """What a launch reserves for KV, and the sentence saying why.

    ``bytes`` is None when the worst case stands -- no record, too little of
    one, a full cache, or a measured figure no smaller -- and ``said`` names
    which, so a launch that did NOT shrink says so as plainly as one that did.
    """

    bytes: int | None
    said: str


def measured_kv_reservation(
    record: KvUsageRecord | None,
    *,
    worst_case_bytes: int,
    floor_bytes: int,
    headroom: float = KV_MEASURED_HEADROOM,
) -> KvReservation:
    """The per-rank KV reservation the `measured` policy asks for.

    ``max(floor, peak x headroom)``, never above the worst case the gate
    approved and never below ``floor_bytes`` -- one sequence at the full
    context, because vLLM refuses to start unless one ``max_model_len``
    sequence fits. Everything else falls back to the worst case.
    """
    gib = 1024**3
    worst = f"{worst_case_bytes / gib:.1f} GiB"
    if record is None:
        return KvReservation(
            None,
            f"Reserving the full {worst} of KV cache: nothing has measured "
            "this model at this width and context yet.",
        )
    if record.approved_bytes != worst_case_bytes:
        return KvReservation(
            None,
            f"Reserving the full {worst} of KV cache: the record was measured "
            f"under a plan that approved {record.approved_bytes / gib:.1f} GiB per "
            "rank, and a peak from one plan's ranks says nothing about another's.",
        )
    if record.saturated:
        return KvReservation(
            None,
            f"Reserving the full {worst} of KV cache: the last run filled its "
            f"{record.reserved_bytes / gib:.1f} GiB reservation"
            + (f" and preempted {record.preemptions:g} requests" if record.preemptions else "")
            + ", so its peak is a floor rather than a measurement.",
        )
    if record.samples < KV_MIN_SAMPLES:
        return KvReservation(
            None,
            f"Reserving the full {worst} of KV cache: {record.samples} of the "
            f"{KV_MIN_SAMPLES} readings a measured reservation needs.",
        )
    wanted = max(int(floor_bytes), int(record.peak_used_bytes * headroom))
    if wanted >= worst_case_bytes:
        return KvReservation(
            None,
            f"Reserving the full {worst} of KV cache: the measured peak of "
            f"{record.peak_used_bytes / gib:.1f} GiB, with {headroom:g}x "
            "headroom, needs all of it.",
        )
    return KvReservation(
        wanted,
        f"Reserving {wanted / gib:.1f} GiB of KV cache instead of {worst}: the "
        f"busiest moment in {record.samples} readings held "
        f"{record.peak_used_bytes / gib:.1f} GiB ({record.peak_usage:.0%}), "
        f"plus {headroom:g}x headroom, and never less than one full-context "
        f"sequence ({floor_bytes / gib:.1f} GiB). Set kv_reserve to "
        "worst_case to reserve all of it.",
    )
