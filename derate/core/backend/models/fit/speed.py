"""How long one decode step takes, learned from decode rates that were measured.

One token costs three things on a GPU:

* reading its bytes: the active weights and the cache, over the memory
  bandwidth, and some fraction more than that in practice;
* a fixed time per step, whatever the model is;
* a fixed time per mixture-of-experts block. Routing a token and gathering its
  experts costs the same however few bytes they hold, so a model that reads
  2 GB a token is nowhere near as fast as a dense one that does.

The three rates belong to a machine, not to a model, so they are fitted per GPU
from every model measured on it: `MEASURED` below, plus the records this
cluster has taken itself (`bench/engine_records.py::DecodeRecord`). No model or
family is named in the arithmetic. What a model brings is `bytes_per_token` and
`moe_blocks`, and every `ModelShape` has both.

**The width of the range is how wrong the fit has been.** Each measured model is
predicted from a fit that leaves it out, and the range runs from the worst miss
on one side to the worst on the other. A new kind of model can widen it, which
is the fit saying how little it knew. A GPU with too few of its own takes the span of the GPUs that have
enough, shifted by whatever it has.

Pure: the caller reads the records.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import combinations
from math import exp, log

from backend.contracts import ModelShape

from .kv import loops_of

#: A GPU is fitted on its own once this many models were measured on it: one
#: more than the three rates, so that leaving one out still determines them.
MIN_SAMPLES = 4

#: How far two runs of one model on one machine differ, as a fraction.
RERUN_SPREAD = 0.05


@dataclass(frozen=True)
class SpeedSample:
    """One model's single-stream decode rate on one GPU."""

    model_id: str
    gpu_name: str
    bandwidth_gbps: float
    #: Weights and cache read per token at the context it was measured at.
    bytes_per_token: float
    moe_blocks: int
    decode_tps: float
    #: Taken under the very engine build being planned for, so it answers for
    #: its own model instead of only informing the fit.
    exact: bool = False
    #: Tokens of context it was measured at, about; 0 when nobody wrote it down.
    context: int = 0
    #: The weights alone; 0 when nobody wrote them down, and then the rate is
    #: no measurement of any particular quantization of the model.
    weight_bytes: float = 0.0

    @property
    def ideal_ms(self) -> float:
        return self.bytes_per_token / (self.bandwidth_gbps * 1e6)

    @property
    def ms(self) -> float:
        return 1e3 / self.decode_tps

    @property
    def believable(self) -> bool:
        """Whether a GPU can have done it: no faster than its memory delivers
        the bytes, and no slower than ten times that and a quarter of a second a
        step, where the slowest in `MEASURED` is four times and 28 ms. The
        counters are the engine's, and one request filed at 10**300 bytes a
        token overflowed the fit, and with it every plan on that GPU."""
        return (
            self.decode_tps > 0 and self.bandwidth_gbps > 0 and self.bytes_per_token > 0
            and 1e-3 <= self.ms <= 1e6 and self.ideal_ms <= self.ms <= 10 * self.ideal_ms + 250
        )


#: The GPUs measured so far, by the name `nvidia-smi` gives them.
GB10 = "NVIDIA GB10"
RTX_3090_TI = "NVIDIA GeForce RTX 3090 Ti"

#: What models decoded at under vLLM, one sequence at a time and a near-empty
#: cache: (GPU, its bandwidth, model, gigabytes read per token, expert blocks,
#: tok/s). The first seven are vLLM's own counters through
#: `tests/decode_sweep.py`; the rest are the 2026-12-15 sweep.
MEASURED: tuple[SpeedSample, ...] = tuple(
    SpeedSample(model, gpu, bandwidth, gigabytes * 1e9, blocks, tps)
    for gpu, bandwidth, model, gigabytes, blocks, tps in (
        (GB10, 273.0, "LiquidAI/LFM2.5-350M", 0.711, 0, 214.9),
        (GB10, 273.0, "Qwen/Qwen2.5-0.5B-Instruct", 0.990, 0, 159.0),
        (GB10, 273.0, "Qwen/Qwen3-0.6B", 1.523, 0, 123.2),
        (GB10, 273.0, "Qwen/Qwen3-4B-AWQ", 2.288, 0, 71.2),
        (GB10, 273.0, "Qwen/Qwen3-1.7B", 4.083, 0, 49.2),
        (GB10, 273.0, "microsoft/Phi-3.5-mini-instruct", 7.709, 0, 22.9),
        (GB10, 273.0, "Qwen/Qwen3-4B", 8.070, 0, 21.7),
        (GB10, 273.0, "openbmb/MiniCPM5-2B", 5.041, 0, 35.6),
        (GB10, 273.0, "openai/gpt-oss-20b", 1.927, 24, 43.0),
        (GB10, 273.0, "nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4", 1.866, 23, 54.9),
        (GB10, 273.0, "QuantTrio/gemma-4-31B-it-AWQ", 17.744, 0, 10.0),
        (GB10, 273.0, "RedHatAI/Qwen3-Coder-Next-NVFP4", 1.965, 48, 35.1),
        (GB10, 273.0, "RedHatAI/Llama-4-Scout-17B-16E-Instruct-quantized.w4a16", 9.602, 48, 13.6),
        (GB10, 273.0, "RedHatAI/Apertus-70B-Instruct-2509-quantized.w4a16", 39.768, 0, 5.6),
        (GB10, 273.0, "nvidia/NVIDIA-Nemotron-3-Super-120B-A12B-NVFP4", 7.052, 40, 14.9),
        (GB10, 273.0, "openai/gpt-oss-120b", 2.758, 36, 32.5),
        (RTX_3090_TI, 1008.1, "openbmb/MiniCPM5-2B", 5.041, 0, 142.5),
        (RTX_3090_TI, 1008.1, "Nanbeige/Nanbeige4.2-3B", 16.710, 0, 55.9),
        (RTX_3090_TI, 1008.1, "allenai/Olmo-3-7B-Instruct", 14.685, 0, 60.3),
        (RTX_3090_TI, 1008.1, "QuantTrio/gemma-4-31B-it-AWQ", 17.744, 0, 42.1),
        (RTX_3090_TI, 1008.1, "LiquidAI/LFM3-1.7B", 3.462, 0, 210.0),
        (RTX_3090_TI, 1008.1, "openai/gpt-oss-20b", 1.927, 24, 187.7),
        (RTX_3090_TI, 1008.1, "nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4", 1.866, 23, 212.9),
    )
)


@dataclass(frozen=True)
class StepCost:
    """Milliseconds a step takes beyond the ideal read, three ways."""

    read_overhead: float
    per_step_ms: float
    per_moe_block_ms: float

    def ms(self, ideal_ms: float, moe_blocks: int) -> float:
        return (
            ideal_ms * (1 + self.read_overhead)
            + self.per_step_ms
            + self.per_moe_block_ms * moe_blocks
        )


@dataclass(frozen=True)
class Estimate:
    """A step's time at its fastest and slowest, and where that came from."""

    fast_ms: float
    slow_ms: float
    basis: str
    #: It is this very model's own rate, not one worked out from others.
    measured: bool = False


def moe_blocks(shape: ModelShape) -> int:
    """Mixture-of-experts blocks one token passes through.

    The resolver counts them. Where it could not (a GGUF with no base config, a
    shape stored before it did), cache-free layers are the blocks of a model
    that keeps them apart from its attention (Nemotron-H), and any other is
    taken to hold one in every layer.
    """
    if not shape.is_moe:
        return 0
    apart = shape.moe_layers or sum(g[1] for g in (shape.cache_layout or ()) if g[0] == "none")
    return (apart or shape.num_layers) * loops_of(shape)


def _solve(rows: list[list[float]], want: list[float]) -> list[float] | None:
    """Gaussian elimination; None when the system is singular."""
    n = len(want)
    m = [list(r) + [w] for r, w in zip(rows, want)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                m[r] = [a - f * b for a, b in zip(m[r], m[col])]
    return [m[i][n] / m[i][i] for i in range(n)]


def _fit(samples: Sequence[SpeedSample]) -> StepCost:
    """The three rates with the least squared RELATIVE error, none negative.

    Relative, so a 100 ms step does not outvote a 5 ms one. Every choice of
    which rates are zero is tried: three rates make seven, and the best one
    with no negative rate is the constrained optimum.
    """
    best, best_error = StepCost(0.0, 0.0, 0.0), float("inf")
    xs = [(s.ideal_ms / s.ms, 1 / s.ms, s.moe_blocks / s.ms) for s in samples]
    ys = [1 - s.ideal_ms / s.ms for s in samples]
    for size in range(4):
        for used in combinations(range(3), size):
            solved = _solve(
                [[sum(x[i] * x[j] for x in xs) for j in used] for i in used],
                [sum(x[i] * y for x, y in zip(xs, ys)) for i in used],
            ) if used else []
            if solved is None or any(c < 0 for c in solved):
                continue
            rates = [0.0, 0.0, 0.0]
            for i, c in zip(used, solved):
                rates[i] = c
            error = sum(
                (sum(r * v for r, v in zip(rates, x)) - y) ** 2 for x, y in zip(xs, ys)
            )
            if error < best_error - 1e-12:
                best, best_error = StepCost(*rates), error
    return best


@dataclass(frozen=True)
class _Machine:
    gpu_name: str
    cost: StepCost
    count: int
    #: Measured over predicted time, worst each way, for dense and for MoE.
    dense: tuple[float, float]
    moe: tuple[float, float]
    has_moe: bool

    def spread(self, blocks: int) -> tuple[float, float]:
        return self.moe if blocks else self.dense


@lru_cache(maxsize=64)
def _machine(samples: tuple[SpeedSample, ...]) -> _Machine:
    misses: dict[bool, list[float]] = {False: [1.0], True: [1.0]}
    for i, s in enumerate(samples):
        cost = _fit(samples[:i] + samples[i + 1:])
        misses[s.moe_blocks > 0].append(s.ms / cost.ms(s.ideal_ms, s.moe_blocks))
    # A fit of three rates to few models follows them closely and the next one
    # badly, so the misses are widened by what the rates used up: four times
    # with four models, 1.3 with twelve. Unwidened, four models on a 3090 gave a
    # range that the fifth one measured there fell out of. The expert rate
    # rests on the expert models alone, so it counts those the same way.
    thin = {False: len(samples) / (len(samples) - 3)}
    experts = sum(s.moe_blocks > 0 for s in samples)
    thin[True] = max(thin[False], experts / max(0.5, experts - 1))
    # And what is being predicted is one run, which differs from the next one.
    span = {
        k: (min(v) ** thin[k] * (1 - RERUN_SPREAD), max(v) ** thin[k] * (1 + RERUN_SPREAD))
        for k, v in misses.items()
    }
    return _Machine(
        gpu_name=samples[0].gpu_name,
        cost=_fit(samples),
        count=len(samples),
        dense=span[False],
        moe=span[True],
        has_moe=any(s.moe_blocks for s in samples),
    )


def _by_gpu(samples: Sequence[SpeedSample]) -> dict[str, tuple[SpeedSample, ...]]:
    """One sample a model on each GPU, the last one given winning."""
    out: dict[str, dict[str, SpeedSample]] = {}
    for s in samples:
        out.setdefault(s.gpu_name, {})[s.model_id] = replace(s, exact=False)
    return {gpu: tuple(rows.values()) for gpu, rows in out.items()}


def estimate(
    gpu_name: str,
    bandwidth_gbps: float,
    bytes_per_token: float,
    blocks: int,
    *,
    model_id: str = "",
    weight_bytes: float = 0.0,
    measured: Sequence[SpeedSample] = (),
    shipped: bool = True,
) -> Estimate:
    """One decode step on *gpu_name*, from what was measured.

    *measured* is this cluster's own records, newest last. *shipped* is False
    for an engine `MEASURED` was not taken under: its rates then say how GPUs
    differ, and nothing about this one.
    """
    measured = [s for s in measured if s.believable]
    ideal = bytes_per_token / (bandwidth_gbps * 1e6)
    own = _by_gpu(([s for s in MEASURED if s.gpu_name == gpu_name] if shipped else [])
                  + [s for s in measured if s.gpu_name == gpu_name]).get(gpu_name, ())
    known = [
        _machine(rows) for gpu, rows in _by_gpu(MEASURED).items()
        if len(rows) >= MIN_SAMPLES and not (shipped and gpu == gpu_name)
    ]
    here = _machine(own) if len(own) >= MIN_SAMPLES else None
    free_blocks_ms = None
    if here is not None and blocks and not here.has_moe:
        # Nothing measured here says what an expert block costs: between
        # nothing at all and what it costs on the other GPUs.
        free_blocks_ms = here.cost.ms(ideal, 0) * here.dense[0]
        here = None

    mine = [s for s in reversed(measured)
            if s.exact and s.model_id == model_id and s.gpu_name == gpu_name
            and abs(s.weight_bytes - weight_bytes) < 0.01 * weight_bytes]
    if mine:
        # The one taken nearest the context asked about, the newest of equals.
        s = min(mine, key=lambda s: abs(s.ideal_ms - ideal))
        # The cache read moves with the context; the rest of it is fact.
        per_ideal = 1 + (here.cost.read_overhead if here else max(m.cost.read_overhead for m in known))
        ms = max(ideal, s.ms + (ideal - s.ideal_ms) * per_ideal)
        rate = f"{s.decode_tps:.0f}" if s.decode_tps >= 10 else f"{s.decode_tps:.1f}"
        at = f" at about {s.context:,} tokens of context" if s.context else ""
        return Estimate(
            ms * (1 - RERUN_SPREAD), ms * (1 + RERUN_SPREAD),
            f"Measured: this model decoded at {rate} tok/s on this {gpu_name}{at}, "
            "one sequence at a time. The rest of the range, from an empty context to a full one, "
            "is worked out from that.",
            measured=True,
        )

    if here is not None:
        low, high = here.spread(blocks)
        ms = here.cost.ms(ideal, blocks)
        return Estimate(
            max(ideal, ms * low), ms * high,
            f"Estimated from {here.count} models measured on {gpu_name}. The low end is a full "
            "context and the high end an almost empty one, and both allow for how far off "
            "this estimate has been.",
        )

    spans = [] if free_blocks_ms is None else [max(ideal, free_blocks_ms)]
    for m in known:
        shift = exp(sum(log(s.ms / m.cost.ms(s.ideal_ms, s.moe_blocks)) for s in own)
                    / len(own)) if own else 1.0
        ms = m.cost.ms(ideal, blocks) * shift
        low, high = m.spread(blocks)
        spans += [max(ideal, ms * low), max(ideal, ms * high)]
    names = " and ".join(m.gpu_name for m in known)
    seen = (
        f"no mixture-of-experts model measured on {gpu_name}" if free_blocks_ms is not None
        else f"only {len(own)} model{'s' if len(own) != 1 else ''} measured on {gpu_name}"
        if own else f"no model measured on {gpu_name or 'this machine'} with this engine"
    )
    return Estimate(
        min(spans), max(spans),
        f"A wide estimate: {seen}, so the range spans what {names} would do with this "
        "machine's memory bandwidth.",
    )
