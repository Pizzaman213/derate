"""What size a model is served at: conversation length by requests at once.

``capacity.py`` has the two searches (`concurrency_for`, `context_for`). This is
the order they run in and what they are told, so the size derate chooses and the
sizes it offers beside it come from one rule, one budget and one set of charges.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from backend.contracts import DeviceClass, FitRequest, FitResult, ModelShape, NodeProfile, ParallelismPlan, Verdict
from backend.core.sigprobe import accepts_kwarg

from . import proved
from .capacity import (
    FALLBACK_CONTEXT,
    MAX_DERIVED_CONCURRENCY,
    MIN_USEFUL_CONTEXT,
    TARGET_CONTEXT,
    concurrency_for,
    context_for,
)
from .charges import GateCharges

#: Held back from what is free when derate picks the size itself, on a machine
#: whose GPU shares its memory with everything else running there.
#:
#: A judgment, not a measurement: a size that used every free byte was refused
#: a minute later, 0.5 GiB over, because another program had taken that much.
#: Only the choice of size is held back. The gate still judges against all of it.
SPARE_BYTES = 2**30

#: How much of the memory left after one request derate fills with more of them
#: by itself.
#:
#: A judgment: filling all of it gave a 0.6B embedding model 10 requests and
#: 42 of 45.7 GiB, and left no room for a second model. Counted after the first
#: request, so a large model is not cut to one with a quarter of the machine idle.
DEFAULT_SHARE = 0.5

#: What the screen offers, as `Sizer.pick`'s arguments. Balanced is the default;
#: the other two may use everything that is free, because somebody picked them.
CHOICES: dict[str, dict[str, Any]] = {
    "more": {"first": MIN_USEFUL_CONTEXT, "fill": True},
    "balanced": {},
    "longest": {"concurrency": 1, "cap": None},
}


@dataclass(frozen=True)
class Size:
    context: int
    concurrency: int
    charges: GateCharges
    #: The engine options those charges were worked out with.
    options: Any = None


@dataclass(frozen=True)
class Sizer:
    """One placed plan and everything a size on it is worked out from."""

    fit: Any
    shape: ModelShape
    plan: ParallelismPlan
    nodes: list[NodeProfile]
    kv_dtype: str
    runtime: str
    budgets: Mapping[str, int]
    native_window: int | None
    #: What the gate charges at one context (a measured launch is per context).
    charges_on: Callable[[int], GateCharges]
    #: The requests at once the engine serves unless told, where it has such a number.
    engine_concurrency: int | None = None
    #: What the engine's own functions add to a size once it is known.
    with_functions: Callable[[Size], Size] = field(default=lambda size: size)

    @cached_property
    def held_back(self) -> dict[str, int]:
        """The budgets less the spare, where the memory is shared. An engine
        that runs only at measured sizes keeps none back: its next size down is
        a sixteenth of the length (ds4: 131,072 to 8,192), not a trim."""
        if proved.proved_engine(self.runtime):
            return dict(self.budgets)
        shared = {n.node_id for n in self.nodes
                  if n.device_class.unified_memory or n.device_class is DeviceClass.CPU}
        return {node: max(1, free - SPARE_BYTES) if node in shared else free
                for node, free in self.budgets.items()}

    def _judge(self, size: Size, budgets: Mapping[str, int]) -> FitResult | None:
        """The gate's answer for *size* on *budgets*, or on the static ceiling
        where nothing was measured or the port takes no budget."""
        live = {"allocatable": budgets} if budgets and accepts_kwarg(self.fit.check, "allocatable") else {}
        return self.fit.check(self.request(size), self.nodes, **live)

    def _shared(self, context: int, charges: GateCharges, most: int) -> int:
        """The requests at once, up to *most*, that leave free at least
        `1 - DEFAULT_SHARE` of what one leaves. Read off the gate's own headroom,
        so it is the machine and the moment the verdict is about."""
        def left(n: int) -> int | None:
            judged = self._judge(Size(context, n, charges), self.budgets)
            return None if judged is None or judged.verdict is Verdict.WONT_FIT else judged.headroom

        if most < 2 or (first := left(1)) is None:
            return most
        keep = first * (1 - DEFAULT_SHARE)
        return bisect_left(range(2, most + 1), True, key=lambda n: (free := left(n)) is None or free < keep) + 1

    def window(self, concurrency: int) -> int | None:
        return proved.window(self.runtime, self.shape, self.native_window, concurrency)

    def pick(self, context: int | None = None, concurrency: int | None = None, *,
             first: int = TARGET_CONTEXT, fill: bool = False, cap: int | None = TARGET_CONTEXT) -> Size:
        """*context* and *concurrency* as named, and whichever was not, chosen.

        With neither named: the requests `_shared` allows at *first* tokens, or
        as many as fit with *fill*. Where
        *first* does not fit once, one request at the longest context that does.
        A length nobody named stops at *cap*.
        """
        first = min(first, self.window(1) or FALLBACK_CONTEXT)
        charges = self.charges_on(context or first)
        if concurrency is None:
            # At the named context when there is one: *first* is for when both
            # are being chosen.
            at = context or first
            concurrency = self.engine_concurrency or concurrency_for(
                self.fit, self.shape, self.plan, self.nodes, kv_dtype=self.kv_dtype,
                ceiling=MAX_DERIVED_CONCURRENCY, allocatable=self.held_back or None,
                context=at, charges=charges.kwargs())
            if not (fill or self.engine_concurrency):
                concurrency = self._shared(at, charges, concurrency)
        if context is None:
            context, charges = self._longest(concurrency, charges, cap)
        return self.with_functions(Size(context, concurrency, charges))

    def _longest(self, concurrency: int, charges: GateCharges, cap: int | None) -> tuple[int, GateCharges]:
        """The longest context up to *cap* that *concurrency* requests leave
        room for, and what the gate charges there. An engine that runs only at
        measured sizes has no size at the cap, so it is not held to one."""
        window = self.window(concurrency)
        if window and cap and not proved.proved_engine(self.runtime):
            window = min(window, cap)

        def longest() -> int:
            return context_for(
                self.fit, self.shape, self.plan, self.nodes, max_seqs=concurrency,
                kv_dtype=self.kv_dtype, allocatable=self.budgets or None, held_back=self.held_back or None,
                native_window=window, charges=charges.kwargs())

        context = longest()
        known = self.charges_on(context)
        if known != charges:  # a launch like this one was measured: choose again knowing it
            charges = known
            context = longest()
        # And once more for a record nearer the new choice. Only ever shorter,
        # so two records cannot send it back and forth.
        while (known := self.charges_on(context)) != charges:
            charges = known
            context = min(context, longest())
        return context, charges

    def request(self, size: Size) -> FitRequest:
        return FitRequest(
            shape=self.shape, context_length=size.context, max_concurrent_seqs=size.concurrency,
            kv_dtype=self.kv_dtype, plan=self.plan, native_window=self.native_window,
            **size.charges.kwargs())

    def choices(self) -> list[dict[str, Any]]:
        """The sizes the screen offers on this plan, each judged by the gate on
        the budget that governs. Two that come out the same are one entry with
        both names; one the gate refuses is left out."""
        found: dict[tuple[int, int], dict[str, Any]] = {}
        for name, asked in CHOICES.items():
            size = self.pick(**asked)
            if (same := found.get((size.context, size.concurrency))) is not None:
                same["names"].append(name)
                continue
            judged = self._judge(size, self.budgets)
            if judged is None or judged.verdict is Verdict.WONT_FIT:
                continue
            found[size.context, size.concurrency] = {
                "names": [name],
                "context": size.context,
                "concurrency": size.concurrency,
                "total_bytes": judged.breakdown.total,
                "usable_bytes": judged.usable_per_node,
            }
        return list(found.values())

    def why(self, context: int | None, concurrency: int | None, size: Size, judged: FitResult | None) -> str:
        """Whose size this is and why, in one sentence. *context* and
        *concurrency* are what the request named."""
        if context and concurrency:
            return "Both numbers are yours."
        fits = judged is None or judged.verdict is not Verdict.WONT_FIT
        spared = self._leaves_the_spare(size)
        if size.concurrency >= MAX_DERIVED_CONCURRENCY:
            many = f"{size.concurrency} requests, the most derate picks by itself"
        elif size.concurrency == 1:
            many = "1 request: a second would use memory derate keeps free"
        else:
            many = "more requests, in up to half of the memory left after the first"
        if context:
            if self.engine_concurrency:
                return (f"The length is yours. Requests at once: {size.concurrency}, "
                        "this engine's own number.")
            if not fits:
                return "The length is yours, and not even one request of it fits here now."
            return f"The length is yours, then {many}."
        if not fits and not self.budgets:
            return (f"Nothing has measured the free memory here, so it is judged at {size.context:,} tokens "
                    f"and {_requests(size.concurrency)} at once.")
        if not fits:
            return (f"Nothing this long or shorter fits here now, so it is judged at {size.context:,} tokens "
                    f"and {_requests(size.concurrency)} at once.")
        window = self.window(size.concurrency)
        spare = " with 1 GiB left spare" if spared else ""
        if window and size.context >= window:
            most = "this engine was measured at" if proved.proved_engine(self.runtime) else "this model can take"
            length = f"all {size.context:,} tokens {most}"
        elif size.context >= TARGET_CONTEXT and not proved.proved_engine(self.runtime):
            length = "64k tokens, the most derate picks by itself"
        elif not window and size.context >= FALLBACK_CONTEXT:
            length = f"{size.context:,} tokens, because this model does not say how long a context it takes"
        else:
            length = f"the longest that fits{spare}"
        if concurrency:
            return f"Requests at once is yours. Length: {length}."
        if self.engine_concurrency:
            return f"Chosen for you: this engine serves {_requests(size.concurrency)} at once. Length: {length}."
        if not window and size.context >= FALLBACK_CONTEXT:
            return (f"Chosen for you: this model does not say how long a context it takes, so {size.context:,} "
                    f"tokens, then {many}.")
        if window and size.context >= window:
            return f"Chosen for you: all {window:,} tokens this model can take first, then {many}."
        if size.context >= TARGET_CONTEXT:
            return f"Chosen for you: 64k tokens first, then {many}."
        if spared is False:
            return (f"Chosen for you: {_requests(size.concurrency)} at once, and the length is {length}. "
                    "It leaves less than 1 GiB spare.")
        goal = min(window or FALLBACK_CONTEXT, TARGET_CONTEXT)
        return (f"Chosen for you: {'64k' if goal == TARGET_CONTEXT else f'{goal:,}'} tokens "
                f"do not fit in the memory here{spare}, so this is the longest that does, "
                f"{_requests(size.concurrency)} at a time.")

    def _leaves_the_spare(self, size: Size) -> bool | None:
        """Whether *size* fits with the spare held back; None where none is."""
        if self.held_back == dict(self.budgets) or not accepts_kwarg(self.fit.check, "allocatable"):
            return None
        judged = self._judge(size, self.held_back)
        return judged is None or judged.verdict is not Verdict.WONT_FIT


def _requests(n: int) -> str:
    return "1 request" if n == 1 else f"{n} requests"
