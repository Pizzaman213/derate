"""Runtime configuration and the operational constants the registry runs on.

The nine values in architecture section 4.1 are frozen and imported from
``contracts``. The timing constants below are *operational*: the day-0 contracts
file carries them as additive values, and this module prefers that copy when it
is present. The fallbacks are this module's own literals, so the
registry keeps working if the additive block is reorganised. Nothing here
redefines a frozen contract.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from backend.core.paths import data_dir, default_data_dir

try:  # the additive day-0 block, when it exists
    from backend.contracts import constants as _k
except Exception:  # pragma: no cover - contracts must import in a real tree
    _k = None  # type: ignore[assignment]


def _const(name: str, default: Any) -> Any:
    return getattr(_k, name, default) if _k is not None else default


# Discovery
MDNS_SERVICE_TYPE = _const("MDNS_SERVICE_TYPE", "_derate._tcp.local.")
MDNS_BROWSE_SECONDS = _const("MDNS_BROWSE_SECONDS", 3.0)

# Health: 5 s cadence, 2 s timeout, 3 consecutive misses. Worst case an
# unreachable node is marked unhealthy at ~12 s, inside the 15 s acceptance.
HEARTBEAT_INTERVAL_S = _const("HEARTBEAT_INTERVAL_S", 5.0)
HEARTBEAT_TIMEOUT_S = _const("HEARTBEAT_TIMEOUT_S", 2.0)
HEARTBEAT_MISSES_UNHEALTHY = _const("HEARTBEAT_MISSES_UNHEALTHY", 3)

# Re-announcement: how a node keeps itself correctly registered.
#
# The coordinator polls every member every HEARTBEAT_INTERVAL_S, so silence is
# information: a member nobody has asked about in several intervals is a member
# whose coordinator has lost it -- restarted with an empty roster, replaced by
# another machine, or dialling an address this node no longer answers on. The
# window is one interval wider than the one the coordinator uses to mark a node
# unhealthy, so a node that is merely being marked down does not also start
# announcing itself in the same breath.
#
# There is deliberately no unconditional periodic re-announcement. The two real
# triggers -- our own address or hardware changed, and nobody is asking -- cover
# every case, and a timer on top of them would be constant traffic to say
# nothing. A healthy cluster runs this loop at zero network cost.
REANNOUNCE_TICK_S = _const("REANNOUNCE_TICK_S", 5.0)
REANNOUNCE_UNPOLLED_S = _const(
    "REANNOUNCE_UNPOLLED_S",
    HEARTBEAT_INTERVAL_S * (HEARTBEAT_MISSES_UNHEALTHY + 1),
)
# Floor between attempts, and the ceiling it backs off to while there is no
# coordinator to hear us. The trigger stays true for as long as we are
# forgotten, so without a floor this would be a hot loop against a dead address.
REANNOUNCE_RETRY_S = _const("REANNOUNCE_RETRY_S", 15.0)
REANNOUNCE_MAX_RETRY_S = _const("REANNOUNCE_MAX_RETRY_S", 120.0)

# Telemetry: 1 Hz, 300 samples, so the UI gets 60 s of graph from a 300 s ring.
TELEMETRY_INTERVAL_S = _const("TELEMETRY_INTERVAL_S", 1.0)
# Consecutive 1 Hz misses before a probe is called degraded, and the same
# count before a throttle is called real. Mirrors HEARTBEAT_MISSES_UNHEALTHY
# deliberately: the asymmetry (three in, one out) is what stops a flapping
# signal writing two rows a second into the events table, which is the one raw
# table retention never evicts.
PROBE_MISSES_DEGRADED = _const("PROBE_MISSES_DEGRADED", 3)
TELEMETRY_RING_SAMPLES = _const("TELEMETRY_RING_SAMPLES", 300)

def _share_from_env(key: str, default: float) -> float:
    """A percentage from the environment (``"1"`` or ``"2.5"``) as a fraction.

    Out of range or unparseable keeps the default: a reserve is a safety
    margin, and a typo must not silently turn it off or eat the whole device.
    """
    raw = (os.environ.get(key) or "").strip().rstrip("%")
    if not raw:
        return default
    try:
        pct = float(raw)
    except ValueError:
        return default
    if not 0 <= pct < 100:
        return default
    return pct / 100.0


# Display and driver context on a discrete card, as a SHARE of the card. Not
# charged on GB10, where the addressable constant already accounts for what the
# GPU can actually reach.
#
# It was a flat 1 GiB, which is ~4% of a 24 GB card and 12% of an 8 GB one --
# the smaller the card, the more of it the reserve took. A share scales with the
# card. The 90% guardrail and the per-model FRAMEWORK_OVERHEAD still apply on
# top of this, so a small share does not mean a card filled to the brim.
# DERATE_GPU_RESERVE_PCT is read by the node agent, which is where the probe runs.
DISCRETE_MEMORY_RESERVE_SHARE = _share_from_env(
    "DERATE_GPU_RESERVE_PCT", _const("DISCRETE_MEMORY_RESERVE_SHARE", 0.01)
)


def discrete_reserve_bytes(total: int) -> int:
    """What a discrete card of ``total`` bytes keeps back from the planner."""
    return int(max(0, total) * float(DISCRETE_MEMORY_RESERVE_SHARE))


# Unified memory: the floor we refuse to spend on a GB10, as a SHARE of the pool.
#
# On a Spark the GPU allocates out of the same pool as the operating system, so
# a model that fills the pool does not fail to allocate, it pushes the OS into
# swap and takes the inference process down with it. MemAvailable is the
# kernel's own estimate of what can be handed out without swapping; this is the
# margin we keep on top of it, for the page cache and whatever else starts
# between the fit check and the load.
#
# It was a flat 8 GiB -- ~6% of a Spark and the whole of a small unified box.
# It is now a share of MemTotal (1% by default, DERATE_HOST_RESERVE_PCT), and
# it is NOT the only margin: `host_reserve_for` below still raises it to this
# node's own OOM-kill line plus MIN_HEADROOM whenever that is larger, which on
# a Spark running earlyoom it is.
HOST_MEMORY_RESERVE_SHARE = _share_from_env(
    "DERATE_HOST_RESERVE_PCT", _const("HOST_MEMORY_RESERVE_SHARE", 0.01)
)
# The fallback for a sample that does not say how big the pool is (an older
# agent, an unreadable /proc/meminfo): with no total there is nothing to take a
# share of, and an unknown pool keeps the old, conservative flat figure.
HOST_MEMORY_RESERVE = _const("HOST_MEMORY_RESERVE", 8 * 1024**3)


def host_reserve_bytes(host_total: int, override: int | None = None) -> int:
    """The GB10 reserve before the OOM-line rule: an operator's absolute
    override (DERATE_HOST_RESERVE_MIB) when set, else a share of the pool, else
    the flat fallback when the pool size is unknown."""
    if override is not None:
        return int(override)
    if host_total and host_total > 0:
        return int(host_total * float(HOST_MEMORY_RESERVE_SHARE))
    return int(HOST_MEMORY_RESERVE)

# The margin a launch keeps above THIS node's OOM-kill line
# (`oomfloor.py`), when that line is high enough that the reserve above would
# leave less: on spark-26af earlyoom fires at 6.03 GiB, so an 8 GiB reserve
# was 1.97 GiB of real margin, and launches planned to 0.1-0.3 GiB of
# headroom died on it. 4 GiB is about two and a half times the swing an idle
# Spark's MemAvailable shows between two samples a few seconds apart.
MIN_HEADROOM = _const("MIN_HEADROOM", 4 * 1024**3)


def host_reserve_for(host_reserve: int, oom_floor: int | None) -> int:
    """What a GB10 budget keeps back: the reserve, or the node's own kill line
    plus ``MIN_HEADROOM``, whichever is larger. No floor reported (an older
    agent, an unreadable /proc) keeps the reserve as it was."""
    if oom_floor is None:
        return host_reserve
    return max(host_reserve, int(oom_floor) + int(MIN_HEADROOM))

# The same margin, for a machine one or two orders of magnitude smaller.
#
# 8 GiB is ~6% of a Spark's pool and 100% of a Raspberry Pi 4's. Applying the
# GB10 figure to a CPU node does not make it conservative, it makes every
# model refuse: `allocatable_bytes` subtracts this from MemAvailable, and on
# an 8 GB board with a desktop running there is not 8 GiB of MemAvailable to
# subtract from. So the constant has to be sized for the hardware it guards.
#
# Deliberately a fraction with a floor rather than a flat number, because the
# machines this covers span 4 GB to 64 GB and neither end is served by the
# other's constant. The floor is what an idle Linux box plus derate's own node
# agent needs to stay responsive while a model loads; the fraction is what
# keeps the same rule sensible on a large box.
#
# NOTHING HAS MEASURED THIS. It is stated as a starting point rather than
# dressed up as a finding: no CPU launch has been watched to OOM here, and the
# number that matters -- how much a llama.cpp load transiently needs above its
# own weights -- is an experiment nobody has run. It errs high on purpose, for
# the reason `allocatable_bytes` already gives about the GB10 case: swapping a
# model is not slow, it is fatal.
CPU_HOST_MEMORY_RESERVE_FLOOR = _const("CPU_HOST_MEMORY_RESERVE_FLOOR", 1024**3)
CPU_HOST_MEMORY_RESERVE_SHARE = _const("CPU_HOST_MEMORY_RESERVE_SHARE", 0.10)


def cpu_host_reserve(available_bytes: int) -> int:
    """How much of a CPU node's RAM to leave alone, given what it says is free.

    Reads off MemAvailable rather than MemTotal because that is what the caller
    has and what the kernel is actually promising; the share is therefore of
    the spendable pool, not of the machine.
    """
    return max(
        int(CPU_HOST_MEMORY_RESERVE_FLOOR),
        int(max(0, available_bytes) * float(CPU_HOST_MEMORY_RESERVE_SHARE)),
    )

# How often a node re-reads its own hardware, and how often the coordinator
# re-reads a member's profile. Both deliberately slow: hardware changes across
# a driver install or a reboot, not between heartbeats, and the probe shells
# out to nvidia-smi. 60s is fast enough that an operator who just ran the
# installer sees the roster correct itself while still watching it.
#
# These exist because a profile used to be captured once, at join, and never
# again -- so a node that was upgraded, or had a driver installed, kept
# reporting whatever it happened to be when it first knocked.
PROFILE_REPROBE_INTERVAL_S = _const("PROFILE_REPROBE_INTERVAL_S", 60.0)
PROFILE_REFRESH_INTERVAL_S = _const("PROFILE_REFRESH_INTERVAL_S", 60.0)

DEFAULT_AGENT_PORT = 8081
DEFAULT_COORDINATOR_PORT = 8080

ROLE_AUTO = "auto"
ROLE_COORDINATOR = "coordinator"
ROLE_WORKER = "worker"
VALID_ROLES = (ROLE_AUTO, ROLE_COORDINATOR, ROLE_WORKER)


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class RegistryConfig:
    """Everything the registry reads from the environment, resolved once."""

    role: str = ROLE_AUTO
    token: str | None = None
    # This member's own agent token, handed over by the coordinator in an
    # acked join answer and kept in cluster.json (identity.save_agent_credential).
    # Presented first on every join; ``token`` -- the environment's
    # DERATE_TOKEN, an enrollment token for re-homing or a pre-upgrade
    # cluster token for the one-time migration -- is the fallback. Which of
    # those the coordinator takes is its call, never this side's.
    agent_token: str | None = None
    join_address: str | None = None
    agent_port: int = DEFAULT_AGENT_PORT
    coordinator_port: int = DEFAULT_COORDINATOR_PORT
    data_dir: Path = field(default_factory=default_data_dir)
    node_id: str | None = None
    cluster_id: str | None = None
    allow_bridge: bool = False
    # An absolute GB10 reserve in bytes, or None for the share of the pool
    # (HOST_MEMORY_RESERVE_SHARE). Set only by DERATE_HOST_RESERVE_MIB.
    host_memory_reserve: int | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "RegistryConfig":
        env = os.environ if env is None else env
        role = (env.get("DERATE_ROLE") or ROLE_AUTO).strip().lower()
        if role not in VALID_ROLES:
            raise ValueError(
                f"DERATE_ROLE={role!r} is not one of {', '.join(VALID_ROLES)}"
            )
        return cls(
            role=role,
            token=env.get("DERATE_TOKEN") or None,
            join_address=env.get("DERATE_JOIN") or None,
            agent_port=_int(env, "DERATE_AGENT_PORT", DEFAULT_AGENT_PORT),
            coordinator_port=_int(
                env, "DERATE_PORT", DEFAULT_COORDINATOR_PORT
            ),
            data_dir=data_dir(env),
            node_id=env.get("DERATE_NODE_ID") or None,
            cluster_id=env.get("DERATE_CLUSTER_ID") or None,
            allow_bridge=(env.get("DERATE_ALLOW_BRIDGE") or "").lower()
            in ("1", "true", "yes"),
            host_memory_reserve=_mib_or_none(env, "DERATE_HOST_RESERVE_MIB"),
        )


def _mib_or_none(env: Mapping[str, str], key: str) -> int | None:
    """``key`` in MiB as bytes, or None when unset or not a whole number."""
    raw = (env.get(key) or "").strip()
    if not raw:
        return None
    try:
        return max(0, int(raw)) * 1024**2
    except ValueError:
        return None
