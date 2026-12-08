"""Allowlisted link measurements and NCCL calibration evidence for the UI."""

from __future__ import annotations

from backend.contracts import LinkMeasurement


def link_payload(link: LinkMeasurement) -> dict:
    payload = {
        "src": link.src,
        "dst": link.dst,
        "all_reduce_gbps": link.all_reduce_gbps,
        "sendrecv_gbps": link.sendrecv_gbps,
        "latency_us": link.latency_us,
        "gpudirect_rdma": link.gpudirect_rdma,
        "measured_at": link.measured_at,
        "method": link.method,
    }
    # AnnotatedLink (backend.cluster.links.record) carries the honesty metadata
    # a plain contract LinkMeasurement cannot hold. Present only when there is
    # one: a bare LinkMeasurement (the stub, a hand-built fixture) says nothing
    # about estimation rather than implying "measured, not estimated".
    annotation = getattr(link, "annotation", None)
    if annotation is not None:
        payload["estimated"] = annotation.estimated
        payload["raw_gbps"] = annotation.raw_gbps
        payload["scale_factor"] = annotation.scale_factor
        payload["notes"] = list(annotation.notes)
        # Provenance for the UI's link-provenance rail (audit M-7): which QSFP
        # cages were up, whose fabric view supplied that count, whether/how
        # GPUDirect RDMA was detected, and how long the probe itself took.
        # Same rule as the four fields above -- absent on a bare LinkMeasurement,
        # never defaulted, because a plain contract type says nothing about how
        # the number was obtained.
        payload["active_ports"] = annotation.active_ports
        payload["total_ports"] = annotation.total_ports
        payload["ports_inspected_on"] = annotation.ports_inspected_on
        payload["gdr_detected_by"] = annotation.gdr_detected_by
        payload["duration_s"] = annotation.duration_s
    return payload


def link_tuning(
    src: str, dst: str, *, image: str, prefer: str = "balanced"
) -> dict:
    """One pair's NCCL calibration as the screen reads it.

    Kept beside the link payload so the measurement and its calibration evidence
    have one wire boundary. An allowlist, not `asdict`.

    **`calibrated` is a separate field from `env`, and that is the whole
    point.** `tuning_env` answers `{}` for two states a reader must tell apart:
    nobody has measured this pair, and somebody measured it and the DEFAULT
    won. Collapsing them offers to redo finished work and reports a completed
    calibration as a gap.

    `rows` carries the evidence, not just the verdict. The choice is a trade
    between two regimes four decades apart in message size, so "chose
    NCCL_MAX_NCHANNELS=2" is an assertion while "=4 was faster in bulk and 24%
    slower at decode" is the argument. A screen showing only the winner cannot
    be checked by the person reading it.

    Keyed by the CURRENT image: a row taken under another NCCL is a different
    measurement, and reporting it would be showing a number from a library
    this cluster is not running.
    """
    from backend.models.bench import measurements

    rows = measurements.matching_nccl(src, dst, image=image)
    if not rows:
        return {"calibrated": False, "env": {}, "rows": []}
    return {
        "calibrated": True,
        "env": measurements.tuning_env(src, dst, image=image, prefer=prefer),
        "nccl_version": rows[0].nccl_version,
        "measured_at": max(r.measured_at for r in rows),
        "rows": [
            {
                "size_band": r.size_band,
                "microseconds": r.microseconds,
                "busbw_gbps": r.busbw_gbps,
                "env": dict(r.env),
                "error": r.error,
            }
            for r in sorted(rows, key=lambda r: (r.size_band, sorted(r.env.items())))
        ],
    }
