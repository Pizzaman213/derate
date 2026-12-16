"""Wire encoding for the contract dataclasses this package sends over HTTP.

Kept explicit rather than generic. These payloads cross a version boundary
between two containers that may not be the same build, so an unexpected field
must be ignorable and a missing one must have a defined default.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Callable

from backend.contracts import DeviceClass, GpuDevice, GpuProcess, NodeProfile, NodeState

from .net import valid_host
from .probe import slugify_hostname
from .telemetry import TelemetrySample, gpu_allocatable_bytes


def profile_to_dict(profile: NodeProfile) -> dict:
    data = asdict(profile)
    data["device_class"] = profile.device_class.value
    # A list, as JSON will make it anyway; asdict leaves the tuple a tuple.
    data["gpus"] = [asdict(g) for g in profile.gpus]
    return data


#: A node id is a hostname slug (probe.slugify_hostname) and a DNS label's
#: length. It is a path segment (DELETE /api/nodes/{node_id}), a log field and
#: a mDNS service name, so a peer cannot be allowed to choose anything else.
NODE_ID_MAX_LEN = 63


def profile_from_dict(data: dict) -> NodeProfile:
    """Rebuild a profile from a peer. Unknown keys are dropped, not fatal.

    Raises ValueError for an address that is not a host, and for a node id
    that is not already in the form ``slugify_hostname`` produces -- a slash
    makes a candidate nobody can dismiss, a newline forges a log line, and
    ten kilobytes of id fill the candidate list with one entry each.
    """
    try:
        device_class = DeviceClass(str(data.get("device_class", "unknown")).lower())
    except ValueError:
        device_class = DeviceClass.UNKNOWN
    address = str(data.get("address", ""))
    if address and not valid_host(address):
        raise ValueError(f"invalid node address {address!r}")
    node_id = str(data["node_id"])
    if len(node_id) > NODE_ID_MAX_LEN or node_id != slugify_hostname(node_id):
        raise ValueError("invalid node_id")
    return NodeProfile(
        node_id=node_id,
        hostname=str(data.get("hostname", "")),
        address=address,
        device_class=device_class,
        gpu_name=str(data.get("gpu_name", "")),
        gpu_count=int(data.get("gpu_count", 0)),
        total_memory=int(data.get("total_memory", 0)),
        addressable_memory=int(data.get("addressable_memory", 0)),
        memory_bandwidth_gbps=float(data.get("memory_bandwidth_gbps", 0.0)),
        compute_capability=str(data.get("compute_capability", "")),
        driver_version=str(data.get("driver_version", "")),
        # Absent from an agent older than the field: unknown, not a guess. Only
        # the two names an image platform can be; anything else from a peer is
        # unknown too, because it ends up choosing which image a launch runs.
        arch=a if (a := str(data.get("arch", "") or "")) in ("amd64", "arm64") else "",
        gpus=gpus_from_list(data.get("gpus")),
    )


#: More GPUs than any one machine has. A peer's list is cut there, because each
#: entry becomes a tile on screen and a launch option.
MAX_GPUS = 64


def gpus_from_list(raw: object) -> tuple[GpuDevice, ...]:
    """A peer's per-GPU list, or ``()`` when it sent none or sent nonsense.

    ``()`` is what an agent older than the field produces, and it means "this
    node did not describe its cards" -- the aggregate fields still stand. A
    malformed entry empties the whole list rather than leaving a gap, because
    a GPU index that silently went missing would renumber every card after it.
    """
    if not isinstance(raw, (list, tuple)):
        return ()
    gpus: list[GpuDevice] = []
    try:
        for entry in raw[:MAX_GPUS]:
            gpus.append(
                GpuDevice(
                    index=int(entry["index"]),
                    uuid=str(entry.get("uuid", ""))[:128],
                    name=str(entry.get("name", ""))[:128],
                    total_memory=max(0, int(entry.get("total_memory", 0))),
                    addressable_memory=max(0, int(entry.get("addressable_memory", 0))),
                    memory_bandwidth_gbps=max(0.0, float(entry.get("memory_bandwidth_gbps", 0.0))),
                )
            )
    except (TypeError, ValueError, KeyError, AttributeError):
        return ()
    if len({g.index for g in gpus}) != len(gpus):
        return ()
    # An index addresses the per-card used list; a negative one would read
    # another card's figure from the end of it.
    if any(not 0 <= g.index < MAX_GPUS for g in gpus):
        return ()
    return tuple(gpus)


def power_reading(state: NodeState) -> float | None:
    """GPU power draw, or unknown on a machine that has no GPU to draw it.

    A machine the probe found no GPU on reports host facts (memory from
    /proc/meminfo, temperature from /sys/class/thermal, utilisation from
    /proc/stat) and has no GPU power draw to read at all. Emitting 0 W there
    would read as a measurement of an idle GPU rather than as the absence of
    one, so it goes out as unknown.

    Shared rather than inlined because it was inlined here and nowhere else:
    the 1 Hz metrics frame and the topology payload each sent `power_watts`
    straight through, so one node answered `null` on /api/nodes and `0 W` on
    /api/metrics/stream -- and the UI prefers the frame while it is fresh, so
    the roster showed the reading this rule exists to suppress.
    """
    return None if state.profile.gpu_count == 0 else state.power_watts


def temp_reading(state: NodeState) -> float | None:
    """Board temperature, unknown only when nothing exposed a thermal zone.

    Deliberately weaker than the power rule: a GPU-less board usually does have
    /sys/class/thermal, and a running machine does not sit at exactly 0.0 C, so
    a real host reading survives as itself.
    """
    if state.profile.gpu_count == 0 and not state.temperature_c:
        return None
    return state.temperature_c


def memory_used_pct(state: NodeState) -> float:
    # Deliberately not gateway.serialize.memory_used_pct, which divides by
    # physical memory to match the architecture doc's topology payload. This
    # one is the planning view and the two answer different questions on a
    # GB10, where addressable is a slice of physical. If you are unifying
    # duplicated code, this pair is not it -- change one only by deciding which
    # question the endpoint is asking.
    #
    # Addressable first: on a GPU node that is the pool anything can be planned
    # into. A machine with no GPU has none, and falls back to the live host
    # total from its own sample -- otherwise its memory readout is a permanent
    # 0 that looks like an idle machine rather than an unmeasured one.
    denominator = state.profile.addressable_memory or state.memory_total
    if denominator <= 0:
        return 0.0
    pct = 100.0 * state.memory_used / denominator
    return round(min(pct, 100.0), 1)  # GB10: pool total can exceed addressable, so cap the reported figure at 100


def state_to_dict(state: NodeState) -> dict:
    return {
        "node_id": state.profile.node_id,
        "profile": profile_to_dict(state.profile),
        "healthy": state.healthy,
        "last_seen": state.last_seen,
        # None, not 0.0: "never sampled" and "sampled at the epoch" are
        # different answers and only one of them is real.
        "sample_ts": state.sample_ts or None,
        "memory_used": state.memory_used,
        "memory_total": state.memory_total,
        "memory_used_pct": memory_used_pct(state),
        # Null, not a rounded zero, on a machine with no GPU to draw power --
        # the rule power_reading above exists for. This dict emitted a number
        # unconditionally while the gateway's node row emitted null, for the
        # same node from the same sample.
        "power_w": power_reading(state),
        "temp_c": temp_reading(state),
        "util_pct": round(state.utilization_pct, 1),
        # Whether this is the coordinator's own machine. Always false on the
        # agent surface -- a worker serving its own state is not serving the
        # coordinator's host -- and set only by Registry.enroll_local.
        "is_coordinator_host": state.is_local,
        # Which build this node is running. "" means it has not said, which is
        # what an agent older than the field looks like -- and is exactly the
        # case that most needs saying, so it is never defaulted to something
        # that reads like an answer.
        "build": state.build or None,
    }


def telemetry_to_dict(node_id: str, sample: TelemetrySample | None) -> dict:
    if sample is None:
        return {"node_id": node_id, "ts": None, "available": False}
    payload = sample.as_dict()
    payload["node_id"] = node_id
    payload["available"] = True
    # A fact about the node rather than a reading of one second of it, so it
    # rides the live payload the coordinator budgets with and stays out of
    # `as_dict`, which is also the history sample every chart reads.
    payload["oom_floor_bytes"] = sample.oom_floor_bytes
    payload["host_memory_shared"] = sample.host_memory_shared
    # Same reason: each card's used memory is what the coordinator budgets a
    # rank with, and no chart reads it, so the history sample stays as it was.
    payload["memory_used_per_gpu"] = list(sample.memory_used_per_gpu)
    return payload


def processes_to_dict(
    node_id: str,
    processes: list[GpuProcess] | None,
    workload_ids: dict[int, str] | None = None,
) -> dict:
    """The resident-process payload, with its own reason for being empty.

    ``available: false`` and ``processes: []`` are different answers and the UI
    renders them differently. An unreadable nvidia-smi is not an idle GPU, and a
    container without ``--pid=host`` sees no compute apps at all -- telling an
    operator "nothing is resident" in either case is how they conclude the
    memory is free when it is not.

    ``workload_ids`` is pid -> the ``io.derate.workload`` label of the
    container holding it (``containers.workload_ids_for``); every row carries
    ``workload_id``, None for a process derate did not launch, so the
    coordinator can attribute by label before it falls back to the command.
    """
    if processes is None:
        return {
            "node_id": node_id,
            "processes": [],
            "available": False,
            "reason": (
                "nvidia-smi did not answer on this node, so what is holding GPU "
                "memory could not be read."
            ),
        }
    if not processes:
        return {
            "node_id": node_id,
            "processes": [],
            "available": True,
            "reason": (
                "No compute contexts are resident. If a model is running here, "
                "the container is missing --pid=host and cannot see it."
            ),
        }
    return {
        "node_id": node_id,
        "processes": [
            dict(p.as_dict(), workload_id=(workload_ids or {}).get(p.pid))
            for p in processes
        ],
        "available": True,
        "reason": None,
    }


def containers_to_dict(node_id: str, containers: list[dict] | None) -> dict:
    """The container-membership payload, with its own reason for being empty.

    Same ``available``/empty-list distinction as :func:`processes_to_dict`,
    for the same reason: nvidia-smi or docker not answering at all is not the
    same fact as this node running nothing containerized, and the two must
    not read the same way to a caller deciding whether anything here is
    adoptable.
    """
    if containers is None:
        return {
            "node_id": node_id,
            "containers": [],
            "available": False,
            "reason": (
                "nvidia-smi or docker did not answer on this node, so which "
                "processes belong to which container could not be read."
            ),
        }
    return {
        "node_id": node_id,
        "containers": containers,
        "available": True,
        "reason": None,
    }


def storage_to_dict(payload: dict | None, node_id: str) -> dict:
    """The storage payload, with its own reason for being empty.

    Same shape and same rule as ``processes_to_dict`` above: ``available:
    false`` is a different answer from an empty estate, and a storage screen
    that renders "0 bytes free" for a node it could not reach is how somebody
    concludes a disk is full when it is fine.
    """
    if payload is None:
        return {
            "node_id": node_id,
            "filesystems": [],
            "estate": [],
            "unreadable": [],
            "available": False,
            "reason": (
                "The data root could not be read on this node, so its disk "
                "usage is unknown."
            ),
        }
    out = dict(payload)
    out["node_id"] = node_id
    out["available"] = True
    out["reason"] = None
    return out


def _opt_int(value: Any) -> int | None:
    """int(), with absence preserved. A missing reading is not a zero one."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _int_tuple(value: Any) -> tuple[int, ...]:
    """A peer's per-GPU list of ints, or () -- never a partial list.

    A dropped entry would shift every later card onto the wrong index."""
    if not isinstance(value, list) or len(value) > 64:
        return ()
    try:
        return tuple(max(0, int(v)) for v in value)
    except (TypeError, ValueError):
        return ()


def _opt_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def telemetry_from_dict(payload: dict, *, clock: Callable[[], float]) -> TelemetrySample:
    """Rebuild a peer's sample without inventing readings an older agent lacks."""
    return TelemetrySample(
        ts=float(payload.get("ts") or clock()),
        memory_used=int(payload.get("memory_used", 0)),
        memory_total=int(payload.get("memory_total", 0)),
        power_watts=float(payload.get("power_w", 0.0)),
        temperature_c=float(payload.get("temp_c", 0.0)),
        utilization_pct=float(payload.get("util_pct", 0.0)),
        gpu_memory_used=int(payload.get("gpu_memory_used", 0)),
        gpu_process_count=int(payload.get("gpu_process_count", 0)),
        host_memory_total=int(payload.get("host_memory_total", 0)),
        host_memory_available=int(payload.get("host_memory_available", 0)),
        swap_used=int(payload.get("swap_used", 0)),
        # None-preserving, deliberately unlike the eleven above. This is
        # the one place the old-agent case is decided: an agent that
        # predates these fields sends none of them, and a `, 0` default
        # here would fabricate "checked, and this GPU is not throttled"
        # for a node that never looked.
        clock_throttle_bits=_opt_int(payload.get("clock_throttle_bits")),
        sm_clock_mhz=_opt_int(payload.get("sm_clock_mhz")),
        sm_clock_max_mhz=_opt_int(payload.get("sm_clock_max_mhz")),
        swap_in_bps=_opt_float(payload.get("swap_in_bps")),
        swap_out_bps=_opt_float(payload.get("swap_out_bps")),
        major_faults_per_s=_opt_float(payload.get("major_faults_per_s")),
        memory_pressure_pct=_opt_float(payload.get("memory_pressure_pct")),
        memory_used_per_gpu=_int_tuple(payload.get("memory_used_per_gpu")),
        oom_floor_bytes=_opt_int(payload.get("oom_floor_bytes")),
        host_memory_shared=int(payload.get("host_memory_shared", 0)),
    )


def gpu_rows(profile: NodeProfile, sample: TelemetrySample | None) -> list[dict]:
    """One row per GPU for the screen: what the card has, and on a discrete
    card what is in use on it and what a rank could still get.

    ``used`` and ``allocatable`` are None where there is no per-card
    reading -- GB10 is one pool, reported at node level, and an older
    agent did not describe its cards -- never a share of the node figure.
    """
    each = gpu_allocatable_bytes(profile, sample)
    per_used = sample.memory_used_per_gpu if sample else ()
    return [
        {
            "index": g.index,
            "name": g.name,
            "total": g.total_memory,
            "addressable": g.addressable_memory,
            "memory_bandwidth_gbps": g.memory_bandwidth_gbps,
            "used": per_used[g.index] if g.index < len(per_used) else None,
            "allocatable": each.get(g.index) if each is not None else None,
        }
        for g in profile.gpus
    ]
