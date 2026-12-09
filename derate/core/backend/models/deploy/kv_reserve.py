"""Which KV reservation a launch makes, and whether its engine can hear it.

`Deployment.kv_reserve` is "worst_case" (every sequence at full context, what
the gate approved) or "measured" (the deployment's recorded peak plus
headroom, `bench/kv_usage.measured_kv_reservation`). This is the rule for
the request and the default; the manager applies the reservation at launch.
"""

from __future__ import annotations

from backend.contracts.deployment import check_kv_reserve, check_kv_reserve_headroom
from backend.models.Drate_infrince.engines import spec_for


def engine_told_kv_bytes(runtime: str) -> bool:
    """Whether *runtime*'s command carries the KV byte budget, which is the
    only way a reservation other than the engine's own reaches it."""
    try:
        return bool(spec_for(runtime).kv_cache_bytes_arg)
    except Exception:
        return False


def kv_reserve_refusal(
    runtime: str, kv_reserve: object, headroom: object = None
) -> str | None:
    """Why this launch cannot take this KV reservation policy, or None.

    Refused rather than dropped, like every other launch option here: a
    "measured" policy on an engine that is not told a KV byte budget would be
    recorded on the deployment and never reach the engine. Qwen4 is not
    refused -- its physical slot layout always reserves exactly, and the
    manager says nothing different for it -- because that is the shape's
    rule, not the operator's.
    """
    try:
        check_kv_reserve(kv_reserve)
        if headroom is not None:
            check_kv_reserve_headroom(headroom)
    except ValueError as exc:
        return str(exc)
    if headroom is not None and kv_reserve != "measured":
        return (
            "kv_reserve_headroom applies only with kv_reserve measured; "
            f"this launch reserves {kv_reserve}."
        )
    if kv_reserve == "measured":
        if not engine_told_kv_bytes(runtime):
            return (
                f"kv_reserve measured needs an engine that is told its KV cache "
                f"size in bytes, and {runtime} is not: the reservation would be "
                f"recorded and never reach it. Use worst_case."
            )
    return None


def kv_reserve_with_default(
    options: dict, runtime: str, default: str, default_headroom: float | None
) -> dict:
    """*options* with the coordinator's KV reservation policy (Settings >
    Memory safeguards) filled in when the request named none.

    Only where the policy can reach the engine: a coordinator set to
    "measured" must not turn every SGLang or llama.cpp launch into a refusal
    for a choice nobody made on it. A NAMED policy is left alone, so an
    explicit "measured" on such an engine is refused in its own words.
    """
    out = dict(options)
    if "kv_reserve" not in out and default != "worst_case":
        if kv_reserve_refusal(runtime, default) is None:
            out["kv_reserve"] = default
    if (
        out.get("kv_reserve") == "measured"
        and "kv_reserve_headroom" not in out
        and default_headroom is not None
    ):
        out["kv_reserve_headroom"] = float(default_headroom)
    return out
