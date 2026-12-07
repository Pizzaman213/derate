"""Persisted benchmark evidence matched to a plan and presented on the API.

Persisted records remain owned by ``models.bench``; the selection and wire views
used by planning and cluster endpoints live here.
"""

from __future__ import annotations

import logging

from . import serialize

log = logging.getLogger("gateway.api")


def attach_measurements(options: list[dict], model_id: str, nodes: list) -> list[dict]:
    """Add any measured record that is about THIS model on THESE machines.

    A record is a fact about one workload on one GPU under one image
    (`derate/core/backend/models/bench/measurements.py` says why each of those is part of the key),
    so the criteria are read off the plan's own nodes rather than off the
    coordinator's. A sweep taken on a GB10 must not be cited for a launch the
    planner just placed on something else.

    Every matching workload is attached, not the best one. Which to believe is
    the reader's call -- acceptance on code that mostly copies its input is a
    different number from acceptance on prose, and picking one here would be
    picking the flattering one.

    Failure is silence. A missing record, an unreadable estate and a
    coordinator with no measurements at all are the same thing to the screen:
    the range is still stated, and it is still true.
    """
    if not options:
        return options
    try:
        from backend.models.bench import measurements
    except Exception:
        return options

    gpu = bandwidth = None
    for node in nodes:
        if getattr(node, "memory_bandwidth_gbps", 0):
            gpu = getattr(node, "gpu_name", None)
            bandwidth = node.memory_bandwidth_gbps
            break
    version = None
    try:
        from backend.models.resolver import support

        probed = support.probed("vllm")
        version = getattr(probed, "version", None) if probed else None
    except Exception:
        version = None

    out: list[dict] = []
    for option in options:
        try:
            found = measurements.matching(
                model_id, option.get("method", ""), gpu_name=gpu,
                memory_bandwidth_gbps=bandwidth, runtime_version=version,
            )
        except Exception:
            log.exception("reading speculative measurements failed")
            found = []
        out.append({
            **option,
            "measured": [serialize.measurement(r) for r in found],
        })
    return out


def measured_decode(model_id: str, nodes: list, context_length: int) -> dict | None:
    """The measured decode rate for THIS model on THESE machines, or None.

    The same argument as :func:`attach_measurements`, applied to the ordinary
    decode rate rather than the speculative one: a record is a fact about one
    model on one GPU under one image, so the criteria come off the plan's own
    nodes and a mismatch on any of them misses rather than approximating.

    Cited BESIDE the predicted range and never in place of it. The range is
    still what is true for a context nobody has run; this says what one machine
    actually did, and on the box this was written for the two disagreed by 2x --
    which is the whole reason the range now has two ends.

    Context matters here in a way it does not for acceptance: decode reads the
    cache for the tokens actually present, so a rate measured at 300 tokens is
    not the rate at 8192. The band is matched on, and `matching_decode` orders
    nearest-first rather than excluding, so a neighbouring band is offered
    rather than nothing at all.

    Failure is silence, on the same terms as the speculative path.
    """
    try:
        from backend.models.bench import measurements
    except Exception:
        return None

    gpu = bandwidth = None
    for node in nodes:
        if getattr(node, "memory_bandwidth_gbps", 0):
            gpu = getattr(node, "gpu_name", None)
            bandwidth = node.memory_bandwidth_gbps
            break
    if gpu is None:
        return None
    try:
        found = measurements.matching_decode(
            model_id,
            gpu_name=gpu,
            memory_bandwidth_gbps=bandwidth,
            context_band=measurements.band(context_length),
        )
    except Exception:
        log.exception("reading decode measurements failed")
        return None
    if not found:
        return None
    best = found[0]
    return {
        "decode_tps": best.decode_tps,
        "context_band": best.context_band,
        "concurrency_band": best.concurrency_band,
        "requests": best.requests,
        "measured_at": best.measured_at,
        # What the gate said when this was taken, so a reader can see the
        # disagreement rather than having to recompute it against a prediction
        # that may since have moved.
        "predicted_tps": best.predicted_tps,
    }


def link_tuning(
    src: str, dst: str, *, image: str, prefer: str = "balanced"
) -> dict:
    """One pair's NCCL calibration as the screen reads it.

    Here rather than in `measurements.py`: a wire shape belongs in one place,
    and `test_single_source` exists to catch the second copy. An allowlist,
    not `asdict`.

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
