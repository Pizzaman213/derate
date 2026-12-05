"""Which engine serves a model when the request names none.

Until this existed the answer was ``payload.get("runtime") or "vllm"`` on the
server and a second guess in the browser (``runtimeFor``): a speech model went
to vllm on any client but the UI, a GGUF to an engine that calls its GGUF
path experimental, and a measured benchmark that showed another engine faster
was never read. One function now decides, for the plan and the launch alike.

The order is: what the checkpoint can run on at all (speech -> the tts
server; GGUF -> llama.cpp; no GPU memory anywhere -> llama.cpp), then what the
request needs (speculative decoding is vllm's alone), then a measurement --
a finished benchmark of this model on this GPU under each engine, at the
nearest user count -- and only without one, the rule that vllm is the engine
every tuning in derate supports. A candidate the resolver refuses is passed
over with its own refusal sentence.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping

from backend.contracts.modality import Modality
from backend.contracts.quant import quant_info

from .choice import MEASURED, RULE, Choice

log = logging.getLogger(__name__)

#: A measurement must beat the rule's pick by this much to overturn it: two
#: runs of one benchmark differ by a few percent, and switching engines on
#: noise would make the default flap between launches.
MEASURED_MARGIN = 1.05

_GPU_ENGINES = ("vllm", "sglang")


def has_gpu_memory(nodes) -> bool:
    """Whether any machine reports GPU memory. One is enough on a mixed
    cluster; and no roster at all is a registry that has not answered, NOT a
    cluster with no GPU -- reading it as one would send every model to the CPU
    engine for as long as the registry is down."""
    return not nodes or any((getattr(n, "addressable_memory", 0) or 0) > 0 for n in nodes)


def candidates(
    modality: str, dtype: str | None, has_gpu: bool, model_id: str = ""
) -> tuple[tuple[str, ...], str]:
    """``(engines in preference order, why that order)`` before any check.

    A GGUF is recognised by its file as well as its dtype: a GGUF's dtype is
    often a plain ``fp16``/``bf16``, and judged by that alone an fp16 GGUF
    went to vllm."""
    if modality == Modality.SPEECH.value:
        return ("tts",), "a speech checkpoint, and derate's tts server is the engine that loads one"
    if quant_info(dtype).family == "gguf" or model_id.lower().endswith(".gguf"):
        return ("llamacpp", "vllm"), "a GGUF file, which llama.cpp reads natively (vllm's GGUF path is experimental)"
    if not has_gpu:
        return ("llamacpp",), "no machine here reports GPU memory, so the CPU engine"
    return _GPU_ENGINES, (
        "vllm supports every setting derate tunes (speculative decoding, fp8 KV "
        "cache, graph capture) and nothing here has measured another engine faster on this model"
    )


def bench_tps(records: Iterable, model_id: str, gpu_name: str | None, users: int) -> dict[str, float]:
    """Per engine, the best per-user decode rate a finished benchmark of
    *model_id* measured on *gpu_name*, at the user count nearest *users*.

    A run on other hardware, or one that did not finish, says nothing here."""
    best: dict[str, tuple[int, float]] = {}
    for rec in records:
        if rec.model_id != model_id or rec.state != "done" or not rec.runtime:
            continue
        if gpu_name and rec.gpu_name and rec.gpu_name != gpu_name:
            continue
        for point in rec.points or ():
            tps = point.get("tps_each_mean")
            if not isinstance(tps, (int, float)) or tps <= 0:
                continue
            distance = abs(int(point.get("users") or 0) - users)
            held = best.get(rec.runtime)
            if held is None or distance < held[0] or (distance == held[0] and tps > held[1]):
                best[rec.runtime] = (distance, float(tps))
    return {rt: tps for rt, (_, tps) in best.items()}


def choose_engine(
    *,
    modality: str,
    dtype: str | None,
    model_id: str = "",
    has_gpu: bool,
    supported: Callable[[str], tuple[bool, str | None]],
    needs_speculative: bool = False,
    measured: Mapping[str, float] | None = None,
) -> Choice:
    """The engine for a request that named none. Always answers: when every
    candidate is refused, the first is returned with its refusal as the
    reason, so the plan reports the refusal it always has."""
    order, why = candidates(modality, dtype, has_gpu, model_id)
    passed: list[tuple[str, str]] = []
    able: list[str] = []
    for engine in order:
        ok, refusal = supported(engine)
        if not ok:
            passed.append((engine, refusal or f"{engine} cannot load this model"))
        elif needs_speculative and engine != "vllm":
            passed.append((engine, f"{engine} has no speculative decoding, which this request asks for"))
        else:
            able.append(engine)
    if not able:
        first = order[0]
        return Choice("runtime", first, dict(passed).get(first, why), RULE, tuple(passed))

    pick, evidence = able[0], RULE
    if pick == order[0]:
        reason = f"{pick}: {why}"
    else:
        # The preferred engine was refused: say so in its own words, rather
        # than give the fallback the preferred engine's reason.
        reason = f"{pick}: {order[0]} was the first choice ({why}), but {dict(passed)[order[0]]}"
    rates = {e: measured[e] for e in able if measured and e in measured}
    if rates:
        fastest = max(rates, key=lambda e: rates[e])
        held = rates.get(pick)
        if held is None or rates[fastest] >= held * MEASURED_MARGIN:
            pick, evidence = fastest, MEASURED
            others = ", ".join(f"{e} {rates[e]:.1f}" for e in rates if e != fastest)
            reason = (
                f"{fastest}: benchmarked fastest for this model on this GPU, "
                f"{rates[fastest]:.1f} tok/s per user" + (f" against {others}" if others else "")
            )
        elif held is not None:
            evidence = MEASURED
            reason = f"{pick}: benchmarked at {held:.1f} tok/s per user here, and no engine measured faster"
    for engine in able:
        if engine != pick:
            passed.append((engine, f"{engine} can load it; {pick} was preferred"))
    return Choice("runtime", pick, reason, evidence, tuple(passed))


def choose_engine_for(shape, modality, nodes: list, supported_by, needs_speculative: bool) -> Choice:
    """:func:`choose_engine` with this cluster's facts read for it: whether
    any node has GPU memory, the resolver's verdict per engine
    (``supported_by(shape, engine)``, or every engine when there is none), and
    finished benchmarks of this model on this GPU. Blocking -- the resolver and
    the benchmark directory both touch disk -- so the plan path runs it on a
    worker thread."""
    from backend.models.bench.measurements import load_bench_all

    def supported(engine: str):
        return supported_by(shape, engine) if callable(supported_by) else (True, None)

    gpu_name = next((n.gpu_name for n in nodes if getattr(n, "gpu_name", None)), None)
    try:
        measured = bench_tps(load_bench_all(), shape.model_id, gpu_name, users=1)
    except Exception:
        log.debug("benchmark records unreadable while choosing an engine", exc_info=True)
        measured = {}
    return choose_engine(
        modality=getattr(modality, "value", modality),
        dtype=shape.dtype,
        model_id=shape.model_id,
        has_gpu=has_gpu_memory(nodes),
        supported=supported,
        needs_speculative=needs_speculative,
        measured=measured,
    )
