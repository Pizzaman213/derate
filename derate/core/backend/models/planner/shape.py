"""Which TP x PP shapes are legal, and in what order to try them.

Legality is about loading at all: TP must divide both head counts, a pipeline
stage must own a layer, EP must divide the experts. Order is rule 4 of the
README: fewest machines, then fewest GPUs, and at each size the default split
-- tensor parallel inside a machine, pipeline across machines -- before the
alternative. Whether a shape FITS is not decided here; `place` asks fit.
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.contracts import ModelShape


@dataclass(frozen=True)
class Shape:
    tp: int
    pp: int
    machines: int
    ep: int = 1
    dp: int = 1

    @property
    def gpus(self) -> int:
        return self.tp * self.pp * self.dp

    def label(self) -> str:
        parts = [f"{name}={n}" for name, n in (("TP", self.tp), ("PP", self.pp), ("EP", self.ep), ("DP", self.dp)) if n > 1]
        return " × ".join(parts) or "one GPU"


def legal_tp(shape: ModelShape, limit: int) -> list[int]:
    """TP degrees up to *limit* that divide both the attention and KV heads.
    Under GQA the KV count binds: 64 query heads over 8 KV heads caps at 8."""
    return [
        t for t in range(1, max(1, limit) + 1)
        if shape.num_attention_heads % t == 0 and shape.num_kv_heads % t == 0
    ]


def auto_ep(shape: ModelShape, tp: int, machines: int) -> int:
    """Expert parallel for a MoE inside one machine: vLLM's EP size is
    TP x DP, so the experts shard over the same ranks TP made. Off across
    machines, and off when the experts do not divide evenly."""
    if not shape.is_moe or tp < 2 or machines != 1 or shape.num_experts % tp:
        return 1
    return tp


def candidates(
    shape: ModelShape,
    slots: list[int],
    *,
    shards: bool,
    tp: int | None = None,
    pp: int | None = None,
    machines: int | None = None,
) -> list[Shape]:
    """Every legal shape on a prefix of these machines, smallest first.

    ``slots`` is GPUs per machine, in the order machines are used. A machine's
    ranks are equal across the machines a shape uses, so a shape on ``m``
    machines puts ``r`` ranks on each, ``r <= min(slots[:m])``. ``tp``, ``pp``
    and ``machines`` are the operator's constraints; set, they filter.
    """
    if not shards or shape.qwen4_cache is not None:
        return [Shape(1, 1, 1)]
    out: list[tuple[tuple, Shape]] = []
    for m in range(1, len(slots) + 1):
        if machines is not None and m != machines:
            continue
        for r in range(1, min(slots[:m]) + 1):
            world = r * m
            for t in legal_tp(shape, world):
                if world % t:
                    continue
                p = world // t
                if p > shape.num_layers:
                    continue
                default = t == r and p == m  # TP inside each machine, PP across
                if tp is None and pp is None:
                    if not default:
                        continue
                elif (tp is not None and t != tp) or (pp is not None and p != pp):
                    continue
                out.append(((m, world, not default, -t), Shape(t, p, m, auto_ep(shape, t, m))))
    return [s for _, s in sorted(out, key=lambda x: x[0])]


# ---- the operator's degrees: refused by name when they cannot load ----------


@dataclass(frozen=True)
class DegreeRefusal:
    axis: str  # the wire field: tensor_parallel, pipeline_parallel, ...
    degree: int
    message: str


class IllegalDegrees(ValueError):
    def __init__(self, refusals: list[DegreeRefusal]) -> None:
        self.refusals = refusals
        super().__init__("; ".join(r.message for r in refusals))


def check_degrees(shape: ModelShape, tp: int, pp: int, ep: int, dp: int) -> list[DegreeRefusal]:
    """Every reason these degrees cannot load, in axis order."""
    out: list[DegreeRefusal] = []

    def bad(axis: str, n: int, msg: str) -> None:
        out.append(DegreeRefusal(axis, n, msg))

    for axis, name, n in (("tensor_parallel", "TP", tp), ("pipeline_parallel", "PP", pp),
                          ("expert_parallel", "EP", ep), ("data_parallel", "DP", dp)):
        if n < 1:
            bad(axis, n, f"{name}={n}: illegal, a parallelism degree is at least 1")
    if out:
        return out
    heads = [f"{k}={v} is not divisible by {tp}" for k, v in
             (("num_attention_heads", shape.num_attention_heads), ("num_kv_heads", shape.num_kv_heads)) if v % tp]
    if heads:
        bad("tensor_parallel", tp, f"TP={tp}: illegal, {' and '.join(heads)} for this model")
    if pp > shape.num_layers:
        bad("pipeline_parallel", pp, f"PP={pp}: illegal, the model has {shape.num_layers} layers and a stage must own at least one")
    if ep > 1:
        if not shape.num_experts:
            bad("expert_parallel", ep, f"EP={ep}: illegal, this is a dense model and has no experts to shard")
        elif shape.num_experts % ep:
            bad("expert_parallel", ep, f"EP={ep}: illegal, num_experts={shape.num_experts} is not divisible by {ep}")
        elif ep != tp * dp:
            bad("expert_parallel", ep, f"EP={ep} requires DP × TP = {ep}: vLLM shards experts over the ranks tensor and data parallel already made, and this plan is DP={dp} × TP={tp}")
    return out
