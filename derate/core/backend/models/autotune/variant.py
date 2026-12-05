"""Which quantization of a model to serve, for a stated goal.

The ladder (`/api/models/variants`) used to recommend one thing: the largest
variant that fits and can be served -- the most quality the machines hold.
That is the right answer for one goal. For throughput it is often the wrong
one: a 16-bit checkpoint that fits with room for two users decodes for fewer
people, slower, than its 8-bit sibling with room for twelve. For latency the
answer is the fastest single stream.

``choose_variant`` takes the goal and the ladder's rows -- already priced by
the fit gate, each with ``predicted_decode_tps`` and ``max_seqs`` -- and
answers with a :class:`Choice` saying which and why. Two rules keep it honest:

- **A quality floor.** Nothing below ``QUALITY_FLOOR_BPW`` bits per weight is
  chosen for speed: below 4 bits the speed is bought with answers that are
  measurably worse, and a goal of "throughput" is not a request for that.
- **Quality breaks near-ties.** Among rows within ``NEAR`` of the fastest, the
  highest-quality one wins: a 5% faster estimate is inside the error of the
  prediction, and the quality loss is not.

A finished benchmark of a variant on this GPU replaces its prediction, and the
reason says which of the two the pick rests on.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping

from backend.models.fit.capacity import MAX_DERIVED_CONCURRENCY

from .choice import MEASURED, RULE, Choice

log = logging.getLogger(__name__)

GOALS = ("quality", "throughput", "latency")
QUALITY_FLOOR_BPW = 4.0
NEAR = 0.9
#: Past this many concurrent sequences decode is compute bound, and the gate
#: derives no concurrency above it either (`fit/capacity.py`).
THROUGHPUT_SEATS_CAP = MAX_DERIVED_CONCURRENCY


def launch_id(row: Mapping) -> str:
    """The model id a launch of this row names (`ollamaTarget.ts::launchId`)."""
    gguf = row.get("gguf_file")
    return f"hf://{row['repo_id']}/{gguf}" if gguf else row["repo_id"]


def bench_scores(records: Iterable, goal: str, gpu_name: str | None) -> dict[str, float]:
    """Per launched model id, what a finished benchmark on *gpu_name* measured
    for *goal*: the single-user decode rate for latency, the best total
    tokens per second across user counts for throughput."""
    out: dict[str, float] = {}
    for rec in records:
        if rec.state != "done" or (gpu_name and rec.gpu_name and rec.gpu_name != gpu_name):
            continue
        points = [p for p in rec.points or () if isinstance(p, dict)]
        if goal == "latency":
            values = [p.get("tps_each_mean") for p in points if p.get("users") == 1]
        else:
            values = [p.get("tps_total") for p in points]
        values = [float(v) for v in values if isinstance(v, (int, float)) and v > 0]
        if values:
            key = rec.model_id
            out[key] = max(out.get(key, 0.0), max(values))
            # A GGUF launch is recorded without its scheme; the ladder spells it with.
            if key.endswith(".gguf") and not key.startswith("hf://"):
                out["hf://" + key] = out[key]
    return out


def _predicted(row: Mapping, goal: str) -> float | None:
    """Single-stream tok/s for latency; for throughput, that times the users
    the row seats (`users_fit`), capped where decode stops being bandwidth
    bound -- past that the extra seats add latency, not tokens, and nothing
    here models the compute ceiling."""
    tps = row.get("predicted_decode_tps")
    if not isinstance(tps, (int, float)) or tps <= 0:
        return None
    if goal == "latency":
        return float(tps)
    seats = row.get("users_fit") or row.get("max_seqs")
    return float(tps) * min(seats if isinstance(seats, int) and seats > 0 else 1, THROUGHPUT_SEATS_CAP)


def choose_variant(
    rows: list[dict], goal: str, measured: Mapping[str, float] | None = None, *, gpu: bool = True
) -> Choice | None:
    """The row to serve for *goal*, or None when nothing fits and loads.

    *rows* are in the ladder's order (best quality first within each fit
    tier), so "the first usable row" is the quality answer. On a cluster with
    GPUs (*gpu*) a GGUF row is a candidate only when nothing else fits: derate
    runs llama.cpp on the CPU, so a GGUF there is the same weights served
    without the GPU."""
    usable = [r for r in rows if r.get("fits") and r.get("launchable")]
    # By the file, not the dtype: a GGUF's dtype is often a plain `bf16`/`fp16`.
    if gpu and any(not r.get("gguf_file") for r in usable):
        usable = [r for r in usable if not r.get("gguf_file")]
    if not usable:
        return None
    best_quality = usable[0]
    if goal not in ("throughput", "latency"):
        return Choice(
            "variant", launch_id(best_quality),
            f"{best_quality['label']}: the highest-precision variant that fits and loads here",
        )
    unit = "per user" if goal == "latency" else "across the users it holds"
    scored: list[tuple[dict, float, str]] = []
    for row in usable:
        bpw = row.get("bits_per_weight")
        if isinstance(bpw, (int, float)) and bpw < QUALITY_FLOOR_BPW:
            continue
        value = (measured or {}).get(launch_id(row))
        if value is not None:
            scored.append((row, value, MEASURED))
        elif (estimate := _predicted(row, goal)) is not None:
            scored.append((row, estimate, RULE))
    if not scored:
        return Choice(
            "variant", launch_id(best_quality),
            f"{best_quality['label']}: no variant at {QUALITY_FLOOR_BPW:g} bits or more has a "
            f"decode estimate, so the highest-precision one that fits",
        )
    fastest = max(value for _, value, _ in scored)
    # `scored` keeps the ladder's order, so the first near-tie is the best quality.
    row, value, evidence = next(s for s in scored if s[1] >= fastest * NEAR)
    basis = "benchmarked here" if evidence == MEASURED else "predicted"
    reason = f"{row['label']}: best {goal} that fits at {QUALITY_FLOOR_BPW:g}+ bits, {value:.0f} tok/s {unit} ({basis})"
    if row is not best_quality:
        reason += f"; {best_quality['label']} also fits but serves less"
    passed = tuple(
        (launch_id(r), f"{v:.0f} tok/s {unit} ({'benchmarked' if e == MEASURED else 'predicted'})")
        for r, v, e in scored if r is not row
    )
    return Choice("variant", launch_id(row), reason, evidence, passed)


def recommend(ranked: list[dict], goal: str, gpu_name: str | None, *, gpu: bool = True) -> dict | None:
    """The ladder's `recommended` for *goal*: :func:`choose_variant` with this
    GPU's finished benchmarks read for it, shaped for the wire. *ranked* is the
    ladder in drawing order. Blocking (reads the benchmark directory)."""
    from backend.models.bench.measurements import load_bench_all

    try:
        measured = bench_scores(load_bench_all(), goal, gpu_name) if goal != "quality" else {}
    except Exception:
        log.debug("benchmark records unreadable while recommending", exc_info=True)
        measured = {}
    choice = choose_variant(ranked, goal, measured, gpu=gpu)
    if choice is None:
        return None
    best = next(r for r in ranked if launch_id(r) == choice.value)
    return {
        "repo_id": best["repo_id"], "label": best["label"], "dtype": best["dtype"],
        "goal": goal, "reason": choice.reason, "evidence": choice.evidence,
    }
