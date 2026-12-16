"""`place()`: the one planning function. See README.md for the five rules.

It tries shapes smallest first (`shape.candidates`) and asks the fit gate
about each; the first that fits is the plan. Nothing is ranked by a cost
model: size comes from fit, and the split is the default unless the operator
set degrees. When nothing fits, the widest shape is returned so the gate's
own refusal can say what to change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from backend.contracts import (
    FitRequest,
    FitResult,
    ModelShape,
    NodeProfile,
    ParallelismKind,
    ParallelismPlan,
    Verdict,
)
from backend.core.humanize import binary_bytes
from backend.models.Drate_infrince.engines import spec_for
from backend.models.fit.charges import GateCharges

from .shape import IllegalDegrees, Shape, candidates, check_degrees
from .slots import mixed_arch, order, per_machine


@dataclass(frozen=True)
class Ask:
    """Everything a placement depends on. ``degrees`` and ``pinned`` are the
    operator's constraints; unset, `place` chooses."""

    shape: ModelShape
    nodes: list[NodeProfile]  # machines the engine can run on
    runtime: str
    kv_dtype: str
    context: int  # the context the size is judged at
    concurrency: int
    charges: GateCharges = GateCharges()
    #: What the gate will charge for one plan at one context, where that depends
    #: on either (a launch like it was measured, its machines differ).
    charges_on: Callable[[ParallelismPlan, int], GateCharges] | None = None
    native_window: int | None = None
    pinned: bool = False  # the operator named these machines: use them all, in order
    degrees: Mapping[str, int] | None = None  # tensor/pipeline/expert/data_parallel
    gpu_ids: tuple[int, ...] | None = None
    allocatable: Mapping[str, int] | None = None  # node_id -> live bytes for one rank


@dataclass(frozen=True)
class Placement:
    plan: ParallelismPlan
    notes: list[str] = field(default_factory=list)  # machines left out, and why


class Refused(ValueError):
    """A placement that cannot be made, with the request field to change."""

    def __init__(self, message: str, code: str, param: str | None = None, extra: dict | None = None):
        super().__init__(message)
        self.message, self.code, self.param, self.extra = message, code, param, extra or {}


def place(ask: Ask, fit: Any) -> Placement:
    if not ask.nodes:
        raise Refused(f"No machine here can run {ask.runtime}.", "no_capacity", "node_ids")
    if ask.pinned and (why := mixed_arch(ask.nodes)):
        raise Refused(why, "mixed_architecture", "node_ids")
    machines, notes = order(
        ask.nodes, pinned=ask.pinned, gpu_ids=ask.gpu_ids, allocatable=ask.allocatable,
        last=lambda n: _host_refuses(fit, ask, n))
    slots = [per_machine(n, ask.gpu_ids) for n in machines]

    if ask.degrees is not None:
        shapes = [_operator_shape(ask, machines, slots)]
    else:
        shapes = candidates(
            ask.shape, slots, shards=spec_for(ask.runtime).shards,
            machines=len(machines) if ask.pinned else None,
        )
    if not shapes:
        raise Refused(
            f"No legal split of {ask.shape.model_id} uses all {len(machines)} machines named. "
            "Name fewer machines, or set the degrees yourself.",
            "placement_underfilled", "node_ids",
        )

    tried: list[str] = []
    for s in shapes:
        plan = _plan(s, machines, ask, tried)
        result = _ask_gate(fit, ask, plan, machines)
        if result is None or result.verdict is not Verdict.WONT_FIT:
            return Placement(plan, notes)
        tried.append(f"{s.label()} on {_where(s, machines)}: does not fit")
    widest = shapes[-1]
    tried.pop()
    plan = _plan(widest, machines, ask, tried, fits=False, unmeasured=result.limiting_term == "context")
    return Placement(plan, notes)


def _operator_shape(ask: Ask, machines: list[NodeProfile], slots: list[int]) -> Shape:
    d = ask.degrees or {}
    tp, pp = d.get("tensor_parallel", 1), d.get("pipeline_parallel", 1)
    ep, dp = d.get("expert_parallel", 1), d.get("data_parallel", 1)
    refusals = check_degrees(ask.shape, tp, pp, ep, dp)
    if refusals:
        raise IllegalDegrees(refusals)
    world = tp * pp * dp
    counts = [len(machines)] if ask.pinned else range(1, len(machines) + 1)
    for m in counts:
        if world % m == 0 and world // m <= min(slots[:m]):
            return Shape(tp, pp, m, ep, dp)
    if ask.pinned and world < len(machines):
        idle = [n.node_id for n in machines[world:]]
        raise Refused(
            f"node_ids names {len(machines)} machines but TP {tp} × PP {pp} × DP {dp} = {world} "
            f"{'rank' if world == 1 else 'ranks'}, so {', '.join(idle)} would carry no rank. "
            "Deselect it, or raise a degree so every named machine is used.",
            "placement_underfilled", "node_ids", {"unused_node_ids": idle},
        )
    # More ranks than these machines hold evenly: the fit gate says how many
    # more GPUs it needs, in its own words.
    return Shape(tp, pp, len(machines), ep, dp)


def _host_refuses(fit: Any, ask: Ask, node: NodeProfile) -> bool:
    """Whether *node*'s own memory cannot take one rank's offload, so that a
    plan should look at the other machines first. The gate's own answer."""
    if not (ask.charges.offload_weight_bytes or ask.charges.offload_kv_bytes):
        return False
    result = _ask_gate(fit, ask, _plan(Shape(1, 1, 1), [node], ask, []), [node])
    return result is not None and result.limiting_term == "host_memory"


def _ask_gate(fit: Any, ask: Ask, plan: ParallelismPlan, machines: list[NodeProfile]) -> FitResult | None:
    """The gate's verdict on *plan*; None when there is none to act on."""
    check = getattr(fit, "check", None)
    if not callable(check):
        return None  # no gate wired: the launch path refuses on its own
    # Sized at no more than the trained window: past it the gate refuses
    # whatever the memory, so every shape would "not fit" and the plan would
    # say nothing holds the model. That refusal is the gate's, with its fix.
    window = ask.native_window if ask.native_window and ask.native_window > 0 else ask.context
    context = min(ask.context, window)
    charges = ask.charges_on(plan, context) if ask.charges_on else ask.charges
    req = FitRequest(
        shape=ask.shape, context_length=context, max_concurrent_seqs=ask.concurrency,
        kv_dtype=ask.kv_dtype, plan=plan, native_window=ask.native_window, **charges.kwargs(),
    )
    used = [n for n in machines if n.node_id in plan.node_ids]
    kw = {"allocatable": ask.allocatable} if ask.allocatable else {}
    return check(req, used, **kw)


def _kind(s: Shape) -> ParallelismKind:
    if s.machines == 1:
        return ParallelismKind.SINGLE_NODE
    if s.ep > 1:
        return ParallelismKind.EXPERT
    if s.tp > 1 and s.pp > 1:
        return ParallelismKind.HYBRID
    return ParallelismKind.TENSOR if s.tp > 1 else ParallelismKind.PIPELINE


def _where(s: Shape, machines: list[NodeProfile]) -> str:
    ids = [n.node_id for n in machines[: s.machines]]
    return ids[0] if len(ids) == 1 else f"{len(ids)} machines ({', '.join(ids)})"


def _plan(s: Shape, machines: list[NodeProfile], ask: Ask, tried: list[str], *, fits: bool = True,
          unmeasured: bool = False) -> ParallelismPlan:
    where = _where(s, machines)
    gpus = f"{s.gpus} GPU{'s' if s.gpus != 1 else ''}"
    if unmeasured:
        reason = (f"{s.label()} on {where}. Nobody has measured this model at the context and users asked for; "
                  "the fit check says what to change.")
    elif not fits and ask.degrees is not None:
        reason = (f"{s.label()} on {where}: the degrees you set, which these machines cannot hold "
                  "right now; the fit check says what to change.")
    elif not fits:
        reason = (f"Nothing on these machines holds this model right now; {s.label()} on {where} is the "
                  "widest split, and the fit check says what to change.")
    elif ask.degrees is not None:
        reason = f"{s.label()} on {where}: the degrees you set."
    elif ask.pinned:
        each = s.gpus // s.machines
        reason = (f"{s.label()} on {where}, the machines you chose: "
                  f"{each} GPU{'s' if each != 1 else ''} on each, the fewest that hold this model.")
    elif s.machines == 1:
        reason = f"{s.label()} on {where}: the fewest GPUs ({gpus}) that hold this model."
    else:
        reason = (f"{s.label()} on {where}: the fewest GPUs ({gpus}) that hold this model, "
                  "tensor parallel inside each machine and pipeline across them (the default split).")
    measured = spec_for(ask.runtime).proved_model(ask.shape.model_id)
    if fits and measured is not None and measured.disk_bytes:
        reason += (f" {binary_bytes(measured.disk_bytes)} of it stays on that machine's disk and is read "
                   "while it answers, which is slower than memory.")
    return ParallelismPlan(
        kind=_kind(s),
        tensor_parallel=s.tp,
        pipeline_parallel=s.pp,
        expert_parallel=s.ep,
        data_parallel=s.dp,
        node_ids=[n.node_id for n in machines[: s.machines]],
        reason=reason,
        measured_link_gbps=0.0,  # the caller reports the wire the plan crosses
        rejected=list(tried),
        gpu_ids=ask.gpu_ids,
    )
