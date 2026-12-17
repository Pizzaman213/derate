"""The gate for an engine that loads only files somebody launched on it here.

Such an engine (`EngineSpec.proved`, ds4 today) publishes no memory figure that
can be trusted: ds4 plans 81 GiB for a file that takes 97. So there is no
formula. The charge is the most that file was seen to take from the machine, in
the smallest run that covers the request, and a request no run covers is
refused rather than extrapolated. A function turned on for a launch
(`engines/functions.py`) adds the most it was measured to add, which arrives as
the request's `extra_replicated_bytes`.
"""

from __future__ import annotations

import dataclasses

from backend.contracts import FitRequest, FitResult, MemoryBreakdown, ModelShape, NodeProfile, Verdict
from backend.core.humanize import binary_bytes
from backend.models.Drate_infrince.engines import ENGINES, EngineSpec, proved_by
from backend.models.Drate_infrince.engines.spec import ProvedModel


def proved_engine(runtime: str) -> EngineSpec | None:
    """The engine *runtime* names when it is one of these."""
    spec = ENGINES.get(runtime)
    return spec if spec is not None and spec.proved is not None else None


def largest_context(engine: EngineSpec, shape: ModelShape, sessions: int, usable: int, extra: int = 0) -> int:
    """The longest proved context *usable* holds for *sessions*, with *extra*
    for the functions turned on; 0 for none."""
    usable -= extra
    model = engine.proved_model(shape.model_id)
    return max((r.context for r in model.runs if r.sessions >= sessions and r.peak_bytes <= usable), default=0) if model else 0


def largest_sessions(engine: EngineSpec, shape: ModelShape, context: int, usable: int, extra: int = 0) -> int:
    usable -= extra
    model = engine.proved_model(shape.model_id)
    return max((r.sessions for r in model.runs if r.context >= context and r.peak_bytes <= usable), default=0) if model else 0


def window(runtime: str, shape: ModelShape, native: int | None, sessions: int) -> int | None:
    """The longest context worth asking about when nobody named one: the
    model's own window, or the longest measured with that many users at once
    (with fewer, where nobody measured that many) where that is shorter."""
    engine = proved_engine(runtime)
    model = engine.proved_model(shape.model_id) if engine else None
    runs = model.runs if model else ()
    longest = max((r.context for r in runs if r.sessions >= sessions), default=max((r.context for r in runs), default=None))
    return min((w for w in (native, longest) if w), default=None)


def serving(runtime: str, model_id: str) -> str:
    """*runtime*, or the engine with this file on its proved list where that is
    the one the planner would pick: a row priced for another engine says what a
    launch nobody would make takes. Host memory has no such engine."""
    if ENGINES[runtime].memory_pool == "host":
        return runtime
    engine = proved_by(model_id)
    return engine.name if engine else runtime


def _proved_up_to(model: ProvedModel) -> str:
    """'131072 tokens for 1 user and 65536 for 2'."""
    longest = {n: max(r.context for r in model.runs if r.sessions >= n) for n in sorted({r.sessions for r in model.runs})}
    said = [f"{context} tokens for {n} user{'s' if n != 1 else ''}" for n, context in longest.items()]
    return " and ".join(said)


def _refusal(
    name: str, model: ProvedModel | None, context: int, sessions: int, ranks: int, node: NodeProfile, usable: int,
    now: str,
) -> tuple[str, int, str] | None:
    """(what is wrong and what to change, the bytes it is about, the term);
    None when it fits. Every fix named is one the gate then accepts."""
    if model is None:
        return (f"this file was never measured on {name}, so nothing says what it takes. Choose another engine, "
                f"or a file {name} loads.", 0, "weights")
    least = min(model.runs, key=lambda r: r.peak_bytes)
    if ranks > 1:
        return (f"{name} was measured with this file on one GPU, and this plan splits it over {ranks}. Choose one "
                "machine and no split, or another engine.", least.peak_bytes, "weights")
    if node.gpu_name != model.gpu_name:
        return (f"{name} was measured with this file on {model.gpu_name} only, and {node.node_id} has "
                f"{node.gpu_name or 'no GPU derate can read'}. Choose a machine with the first, or another engine.",
                least.peak_bytes, "weights")

    peak = model.charge(context, sessions)
    took = f"{name} took {{}} at its highest with this file, measured on {model.measured_on}"
    gives = f"{node.node_id} can give it {binary_bytes(usable)} {now}."
    # Rounded up: freeing the figure said has to be enough.
    short = lambda need: binary_bytes(-(-(need - usable) * 10 // 2**30) * 2**30 / 10)  # noqa: E731
    if least.peak_bytes > usable:
        # Nothing here fits, so a smaller request alone would be bad advice.
        less = [f"the context to {least.context}"] if context > least.context else []
        less += [f"the users to {least.sessions}"] if sessions > least.sessions else []
        smaller = f"lower {' and '.join(less)}"
        asked = peak or least.peak_bytes
        if peak is None:
            fix = f"Free {short(asked)} on {node.node_id} and {smaller}"
        elif peak > least.peak_bytes:
            fix = f"Free {short(peak)} on {node.node_id}, or free {short(least.peak_bytes)} and {smaller}"
        else:
            fix = f"Free {short(peak)} on {node.node_id}"
        return f"{took.format(binary_bytes(asked))}. {gives} {fix}, or choose a smaller model.", asked, "weights"

    fits = [r for r in model.runs if r.peak_bytes <= usable]
    longest = max((r.context for r in fits if r.sessions >= sessions), default=0)
    fewer = max((r.sessions for r in fits if r.context >= context), default=0)
    fixes = [f"lower the context to {longest}"] if longest else []
    fixes += [f"lower the users to {fewer}"] if fewer else []
    if not fixes:
        best = max(fits, key=lambda r: (r.context, r.sessions))
        fixes = [f"lower the context to {best.context} and the users to {best.sessions}"]
    if peak is None:
        reason = (f"{name} was measured with this file at up to {_proved_up_to(model)}, and nobody has measured "
                  f"{context} tokens for {sessions}.")
        charge, term = model.charge(0, sessions) or least.peak_bytes, "context"
    elif peak > usable:
        fixes.append(f"free {short(peak)} on {node.node_id}")
        reason, charge, term = f"{took.format(binary_bytes(peak))}. {gives}", peak, "kv_cache"
    else:
        return None
    fix = ", or ".join(fixes)
    return f"{reason} {fix[0].upper()}{fix[1:]}.", charge, term


def check(
    engine: EngineSpec, req: FitRequest, node: NodeProfile, usable: int, basis: str, warnings: list[str],
) -> FitResult:
    name, model, extra = engine.name, engine.proved_model(req.shape.model_id), req.extra_replicated_bytes
    if model and extra:
        model = dataclasses.replace(
            model, runs=tuple(dataclasses.replace(r, peak_bytes=r.peak_bytes + extra) for r in model.runs))
    context, sessions = req.context_length, req.max_concurrent_seqs
    now = "right now" if basis == "live" else "at the most"
    refused = _refusal(name, model, context, sessions, req.plan.world_size, node, usable, now)
    peak = refused[1] if refused else model.charge(context, sessions)
    warnings = list(warnings)
    if refused is None:
        held = "the part of the file kept in memory" if model.disk_bytes else "the file's size"
        warnings.append(f"only the whole was measured: {held} is shown as weights, and everything else {name} took, "
                        "its cache included, as overhead")
        if model.disk_bytes:
            warnings.append(f"{binary_bytes(model.disk_bytes)} of this file is read from disk while it answers, "
                            f"so it has to be on {node.node_id}'s own drive")
        if sessions > 1 and model.others_tps:
            warnings.append("while one user's long prompt is being read, the others' answers slow to about "
                            f"{model.others_tps:g} tok/s, measured with every function off")
    added = f", {binary_bytes(extra)} of it for the functions turned on" if extra else ""
    if refused and extra and model.charge(context, sessions) and peak - extra <= usable < peak:
        refused = (f"{refused[0]} Turning off a function frees up to {binary_bytes(extra)}.", *refused[1:])
    files = min(peak, model.file_bytes - model.disk_bytes) if model else 0
    known = model is not None and node.gpu_name == model.gpu_name
    tps = model.decode_tps if known else None
    return FitResult(
        verdict=Verdict.WONT_FIT if refused else Verdict.FITS,
        breakdown=MemoryBreakdown(
            weights=files, kv_cache=0, activations=0, framework_overhead=peak - files, comm_buffers=0, replicated=0),
        usable_per_node=usable, headroom=usable - peak,
        reason=f"Won't fit: {refused[0]}" if refused else (
            f"Fits: {name} took {binary_bytes(peak)} at its highest with this file{added}, measured on {model.measured_on}, "
            f"and {node.node_id} can give it {binary_bytes(usable)} {now}, {binary_bytes(usable - peak)} more. Measured "
            f"decode about {tps:g} tok/s with every function off. Proved up to {_proved_up_to(model)}."),
        limiting_term=refused[2] if refused else "none",
        max_context_that_fits=(largest_context(engine, req.shape, sessions, usable, extra) if known else 0) or None,
        warnings=warnings, budget_basis=basis,
        predicted_decode_tps=tps, predicted_decode_tps_empty=tps,
        decode_basis=(f"Measured: about {tps:g} tok/s on one {model.gpu_name}, one user at a time, "
                      f"every function off, {model.measured_on}.") if known else "",
        decode_measured=known,
    )
