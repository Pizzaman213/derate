"""Deployment event stream.

The gateway consumes this: memory_critical is what tells it to stop
admitting to a deployment, and memory_cleared is what lets it start again.
The UI renders state_changed and launch_refused.

Producers are background threads; consumers are asyncio tasks. emit() is
therefore thread-safe and never blocks the producer: a subscriber that stops
draining its queue gets its oldest events dropped rather than stalling the
health watch.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)

# Event type names. The gateway codes against these constants, not string literals.
STATE_CHANGED = "state_changed"
LAUNCH_REFUSED = "launch_refused"
LAUNCH_FAILED = "launch_failed"
MEMORY_WARNING = "memory_warning"
MEMORY_CRITICAL = "memory_critical"
MEMORY_CLEARED = "memory_cleared"
NODE_UNHEALTHY = "node_unhealthy"
BACKEND_LOST = "backend_lost"
FIT_MISS = "fit_miss"
STOP_ESCALATED = "stop_escalated"
RECONCILED = "reconciled"
#: A container derate never recorded a launch for, adopted into the same
#: state machine as anything reconcile() rehydrates. See
#: DeploymentManager.adopt and deploy/autoadopt.py.
ADOPTED = "adopted"
#: The image reference a launch ran, resolved to its local image id once the
#: launch pulled it. The gateway writes it into the audit chain (SC-05a): the
#: deployment record that also carries it is purged after hours.
IMAGE_RESOLVED = "image_resolved"

#: The ``reason`` on the one FAILED ``STATE_CHANGED`` that is an operator's
#: own request -- tearing a LAUNCHING deployment down, which the FSM has no
#: LAUNCHING -> STOPPING edge for. ``manager.stop`` tags the record before it
#: asks the launcher to stop, so whichever path notices the death first (the
#: fatal marker in the SIGTERM traceback, the liveness read, the stop itself)
#: emits this reason; ``gateway/restart.py`` reads the same constant and does
#: not relaunch it. Every other FAILED reason is a genuine crash.
OPERATOR_STOP_REASON = "stopped during launch"
#: The ``last_error`` that goes with it.
STOP_DURING_LAUNCH_ERROR = (
    "stop requested while the backend was still loading; the launch was torn down"
)

#: Memory fraction at which we warn and mark DEGRADED.
MEMORY_WARN_FRACTION = 0.90
#: Memory fraction at which the gateway must stop admitting. We never kill;
#: shedding load is recoverable, killing a loaded 120B model is not.
MEMORY_CRITICAL_FRACTION = 0.95
#: The same two on a discrete card, which derate now plans to 98%
#: (`contracts.DISCRETE_GUARDRAIL`): at 0.90/0.95 every model sized to the
#: card would sit past the line and the gateway would refuse it traffic.
DISCRETE_MEMORY_WARN_FRACTION = 0.99
DISCRETE_MEMORY_CRITICAL_FRACTION = 0.995


def memory_fractions(profile) -> tuple[float, float]:
    """(warn, critical) for *profile*: the discrete pair on a card with its own
    VRAM, the general pair everywhere else."""
    device_class = getattr(profile, "device_class", None)
    if getattr(device_class, "value", device_class) == "discrete":
        return DISCRETE_MEMORY_WARN_FRACTION, DISCRETE_MEMORY_CRITICAL_FRACTION
    return MEMORY_WARN_FRACTION, MEMORY_CRITICAL_FRACTION


def memory_fraction(state) -> float:
    """How full *state*'s GPU memory is, for the warn/critical watches.

    The denominator is the GPU-reachable ceiling (`addressable_memory`, M-13)
    everywhere except a discrete card, where it is the card's own reported
    total. There `memory_used` and `memory_total` are one nvidia-smi reading,
    `used` including the driver's own reservation, while `addressable_memory`
    is that total less `DISCRETE_MEMORY_RESERVE_SHARE` -- so dividing the one
    by the other read 99.3% on an RTX 5090 that was 98.3% full, tripping the
    warning on a vLLM sized to the card and sitting 53 MiB under the line
    where the gateway stops admitting. Running out is the physical card's
    end, so that is what the fraction is of.
    """
    profile = state.profile
    device_class = getattr(profile, "device_class", None)
    if getattr(device_class, "value", device_class) == "discrete" and (state.memory_total or 0) > 0:
        return state.memory_used / state.memory_total
    return state.memory_used / (profile.addressable_memory or 1)

_HISTORY = 256
_QUEUE_MAX = 512


class EventBus:
    """Fan-out of deployment events to any number of async subscribers."""

    def __init__(self, history: int = _HISTORY) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self._history: deque[dict[str, Any]] = deque(maxlen=history)
        self._taps: list[Any] = []

    def add_tap(self, fn: Any) -> None:
        """Call *fn* synchronously inside emit(), for every event.

        A subscriber is the right shape for a UI, which can miss an event and
        redraw. It is the wrong shape for a durable record: the queue drops its
        oldest under burst, and the burst is exactly when the events matter.
        A tap runs on the producer's thread and cannot be outrun.

        The contract is therefore strict: a tap must be non-blocking. The one
        that exists appends to a bounded deque. A tap that raises is logged and
        ignored, because recording an event must never break delivering it.
        """
        with self._lock:
            self._taps.append(fn)

    # -- producer side, called from any thread ---------------------------

    def emit(self, type: str, **fields: Any) -> dict[str, Any]:
        event: dict[str, Any] = {"type": type, "ts": time.time()}
        event.update(fields)
        with self._lock:
            self._history.append(event)
            targets = list(self._subscribers)
            taps = list(self._taps)
        for tap in taps:
            try:
                tap(event)
            except Exception:
                logger.debug("event tap failed", exc_info=True)
        for loop, queue in targets:
            try:
                loop.call_soon_threadsafe(self._offer, queue, event)
            except RuntimeError:
                # Subscriber's loop is closed; it will be reaped on unsubscribe.
                logger.debug("dropping event for a closed loop", exc_info=True)
        return event

    @staticmethod
    def _offer(queue: asyncio.Queue, event: dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()  # drop oldest, keep the stream live
            except asyncio.QueueEmpty:
                pass
        queue.put_nowait(event)

    # -- consumer side ---------------------------------------------------

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        """Yield events from now on. Cancel the consuming task to unsubscribe."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=_QUEUE_MAX)
        entry = (loop, queue)
        with self._lock:
            self._subscribers.append(entry)
        try:
            while True:
                yield await queue.get()
        finally:
            with self._lock:
                if entry in self._subscribers:
                    self._subscribers.remove(entry)

    def recent(self, limit: int = _HISTORY) -> list[dict[str, Any]]:
        """The last *limit* events. For a UI that connects after the fact."""
        with self._lock:
            return list(self._history)[-limit:]

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)
