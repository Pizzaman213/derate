"""What size a model is served at: conversation length by requests at once.

``capacity.py`` has the two searches (`concurrency_for`, `context_for`). This is
the order they run in and what they are told, so the size derate chooses and the
sizes it offers beside it come from one rule, one budget and one set of charges.
"""

from __future__ import annotations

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

#: What the screen offers, as (name, the context concurrency is worked out at,
#: the requests at once where the choice fixes them).
CHOICES = (
    ("more", MIN_USEFUL_CONTEXT, None),
    ("balanced", TARGET_CONTEXT, None),
    ("longest", TARGET_CONTEXT, 1),
)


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

    def window(self, concurrency: int) -> int | None:
        return proved.window(self.runtime, self.shape, self.native_window, concurrency)

    def pick(self, context: int | None = None, concurrency: int | None = None,
             first: int = TARGET_CONTEXT) -> Size:
        """*context* and *concurrency* as named, and whichever was not, chosen.

        With neither named: as many requests as fit at *first* tokens, then the
        longest context that many leave room for. Where *first* does not fit
        once, that is one request at the longest context that does.
        """
        first = min(first, self.window(1) or FALLBACK_CONTEXT)
        charges = self.charges_on(context or first)
        if concurrency is None:
            concurrency = self.engine_concurrency or concurrency_for(
                self.fit, self.shape, self.plan, self.nodes, kv_dtype=self.kv_dtype,
                ceiling=MAX_DERIVED_CONCURRENCY, allocatable=self.held_back or None,
                # At the named context when there is one: *first* is for when
                # both are being chosen.
                context=context or first, charges=charges.kwargs())
        if context is None:
            context, charges = self._longest(concurrency, charges)
        return self.with_functions(Size(context, concurrency, charges))

    def _longest(self, concurrency: int, charges: GateCharges) -> tuple[int, GateCharges]:
        """The longest context *concurrency* requests leave room for, and what
        the gate charges there."""

        def longest() -> int:
            return context_for(
                self.fit, self.shape, self.plan, self.nodes, max_seqs=concurrency,
                kv_dtype=self.kv_dtype, allocatable=self.budgets or None, held_back=self.held_back or None,
                native_window=self.window(concurrency), charges=charges.kwargs())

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
        live = {"allocatable": self.budgets} if self.budgets and accepts_kwarg(self.fit.check, "allocatable") else {}
        found: dict[tuple[int, int], dict[str, Any]] = {}
        for name, first, concurrency in CHOICES:
            size = self.pick(concurrency=concurrency, first=first)
            if (same := found.get((size.context, size.concurrency))) is not None:
                same["names"].append(name)
                continue
            judged = self.fit.check(self.request(size), self.nodes, **live)
            if judged is None or judged.verdict is Verdict.WONT_FIT:
                continue
            found[size.context, size.concurrency] = {
                "names": [name],
                "context": size.context,
                "concurrency": size.concurrency,
                "total_bytes": judged.breakdown.total,
            }
        return list(found.values())

    def why(self, context: int | None, concurrency: int | None, size: Size, judged: FitResult | None) -> str:
        """Whose size this is and why, in one sentence. *context* and
        *concurrency* are what the request named."""
        if context and concurrency:
            return "Both numbers are yours."
        fits = judged is None or judged.verdict is not Verdict.WONT_FIT
        spared = self._leaves_the_spare(size)
        spare = " with 1 GiB left spare" if spared else ""
        if context:
            if self.engine_concurrency:
                return (f"The length is yours. Requests at once: {size.concurrency}, "
                        "this engine's own number.")
            if not fits:
                return "The length is yours, and not even one request of it fits here now."
            if size.concurrency >= MAX_DERIVED_CONCURRENCY:
                return (f"The length is yours. Requests at once: {size.concurrency}, "
                        "the most derate picks by itself.")
            if spared is False:
                return (f"The length is yours. Requests at once: {size.concurrency}, "
                        "which leaves less than 1 GiB spare.")
            return f"The length is yours. Requests at once: as many as fit at that length{spare}."
        if not fits and not self.budgets:
            return (f"Nothing has measured the free memory here, so it is judged at {size.context:,} tokens "
                    f"and {_requests(size.concurrency)} at once.")
        if not fits:
            return (f"Nothing this long or shorter fits here now, so it is judged at {size.context:,} tokens "
                    f"and {_requests(size.concurrency)} at once.")
        window = self.window(size.concurrency)
        full = bool(window) and size.context >= window
        most = "this engine was measured at" if proved.proved_engine(self.runtime) else "this model can take"
        longest = f"all {size.context:,} tokens {most}" if full else "the longest that fits"
        spare = "" if full else spare
        if concurrency:
            return (f"Requests at once is yours. Length: {longest}"
                    f"{',' if full else ''} {_requests(concurrency)} at once{spare}.")
        if self.engine_concurrency:
            return (f"Chosen for you: this engine serves {_requests(size.concurrency)} at once, "
                    f"so the length is {longest}{spare}.")
        if spared is False:
            return (f"Chosen for you: {_requests(size.concurrency)} at once, and the length is {longest}. "
                    "It leaves less than 1 GiB spare.")
        spare = " with 1 GiB left spare" if spared else ""
        many = (f"as many requests as fit{spare}" if size.concurrency < MAX_DERIVED_CONCURRENCY
                else f"{size.concurrency} requests, the most derate picks by itself")
        if not window:
            return (f"Chosen for you: this model does not say how long a context it takes, so {size.context:,} "
                    f"tokens, then {many}.")
        if size.context >= TARGET_CONTEXT:
            rest = ", then longer conversations with the memory left" if size.context > TARGET_CONTEXT else ""
            return f"Chosen for you: 64k tokens first, then {many}{rest}."
        if size.context >= window:
            return f"Chosen for you: all {window:,} tokens this model can take first, then {many}."
        return (f"Chosen for you: {'64k' if window >= TARGET_CONTEXT else f'{window:,}'} tokens "
                f"do not fit in the memory here{spare}, so this is the longest that does, "
                f"{_requests(size.concurrency)} at a time.")

    def _leaves_the_spare(self, size: Size) -> bool | None:
        """Whether *size* fits with the spare held back; None where none is."""
        if self.held_back == dict(self.budgets) or not accepts_kwarg(self.fit.check, "allocatable"):
            return None
        judged = self.fit.check(self.request(size), self.nodes, allocatable=self.held_back)
        return judged is None or judged.verdict is not Verdict.WONT_FIT


def _requests(n: int) -> str:
    return "1 request" if n == 1 else f"{n} requests"
