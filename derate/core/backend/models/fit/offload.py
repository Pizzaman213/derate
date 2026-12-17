"""Weights and KV cache kept in the machine's own memory instead of the card's.

vLLM can pin part of the weights in host memory, where the GPU reads them over
PCIe at every step (``--cpu-offload-gb``), and can give the KV cache a second
tier there that holds evicted prefixes (``--kv-offloading-size``). The first
comes off the card; the second does not, because the card's pool stays as it
was. Both are charged to the host, and a machine whose GPU has no memory of its
own gains nothing from either.

Pure: the gate (`calculator.py`) is handed what each machine has free.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from backend.core.humanize import binary_bytes
from backend.contracts import EngineOptions, FitRequest, ModelShape, NodeProfile, ParallelismPlan, is_discrete

from .constants import HOST_PIN_FACTOR, HOST_PROCESSES
from .kv import stage_fraction

#: Said in place of a decode rate. Nothing here reads a machine's PCIe link, and
#: the rate of the same model held on the card is no estimate of this one. The
#: examples are Olmo 3 7B and gpt-oss-20b on 2026-12-15.
NO_SPEED = (
    "No decode rate is predicted: the GPU reads the offloaded weights over PCIe "
    "for every token, and derate has not measured that link. Expect far less than "
    "without: on an RTX 3090 Ti, 6 GiB kept off the card took a 7B model from 60 "
    "to 4 tok/s, and a mixture-of-experts model giving up only experts from 188 "
    "to 28."
)


def moved_weight_bytes(
    shape: ModelShape, plan: ParallelismPlan, rank_bytes: float, asked: int, *, experts_only: bool,
) -> tuple[int, int]:
    """(least, most) of one rank's *rank_bytes* of weights that leave the card.

    The engine moves whole parameters until it passes *asked*. It moves decoder
    layers only: the embeddings and the output head stay, and with
    *experts_only* so does everything that is not an expert. What stays is
    priced at no less than 16 bits a parameter, which is how quantized
    checkpoints keep it. The card is relieved of the least and the host charged
    the most, so neither is under-charged by what derate cannot see.
    """
    if asked <= 0 or rank_bytes <= 0:
        return 0, 0
    stays = (
        max(0, shape.total_params - shape.routed_expert_params) * stage_fraction(shape, plan.pipeline_parallel)
        if experts_only
        # The head and the embeddings can sit on one stage.
        else 2 * shape.vocab_size * shape.hidden_size
    ) * max(2.0, shape.bytes_per_param()) / max(1, plan.tensor_parallel)
    return int(min(asked, max(0.0, rank_bytes - stays))), int(min(asked, rank_bytes))


def options_refusal(shape: ModelShape, options: EngineOptions, *, quantized_online: bool = False) -> str | None:
    """Why this model cannot be offloaded the way *options* asks, or None."""
    if options.cpu_offload_gb and quantized_online:
        return (
            "engine_options.cpu_offload_gb: vLLM keeps the weights it quantizes while loading on the "
            "GPU, so offloading would free nothing. Leave the quantization as the checkpoint ships it, "
            "or turn offloading off."
        )
    if options.cpu_offload_experts and not shape.routed_expert_params:
        return (
            f"engine_options.cpu_offload_experts: {shape.model_id} has no experts derate can tell "
            "apart from its other weights. Leave it out to offload whole layers."
        )
    return None


def off_card(asked: int, node: NodeProfile) -> int:
    """What offloading may take off *node*'s card: nothing where the GPU has no
    memory of its own."""
    return asked if is_discrete(node) else 0


def able(nodes: Sequence[NodeProfile]) -> list[NodeProfile]:
    """The machines offloading can free a card on; all of them when none can,
    so the gate says why."""
    return [n for n in nodes if is_discrete(n)] or list(nodes)


def describe(weights: int, kv: int) -> str:
    parts = [f"{binary_bytes(n)} of {what}" for n, what in ((weights, "weights"), (kv, "KV cache")) if n]
    return " and ".join(parts)


def ranks_each(req: FitRequest, nodes: Sequence[NodeProfile]) -> int:
    """Ranks on the busiest machine."""
    return -(-req.plan.world_size // max(1, len(nodes)))


def on_host(req: FitRequest, moved: int, nodes: Sequence[NodeProfile]) -> tuple[int, int]:
    """(weights, KV) bytes the busiest machine keeps in its own memory. The
    engine is told one KV size for all its tensor-parallel ranks together."""
    ranks = ranks_each(req, nodes)
    return moved * ranks, req.offload_kv_bytes * ranks // max(1, req.plan.tensor_parallel)


def host_refusal(
    req: FitRequest, moved: int, nodes: Sequence[NodeProfile], fits: Callable[[int], bool] = lambda weights: True,
) -> str | None:
    """Why these machines cannot keep what is offloaded, or None.

    An unread machine is refused: there is no static figure to fall back on,
    since nothing says how much of a machine's memory its owner is using.
    *fits* says whether the card takes the model with only so many bytes a rank
    offloaded, so that a smaller offload is advised only where it would do.
    """
    if not (req.offload_weight_bytes or req.offload_kv_bytes):
        return None
    shared = next((n for n in nodes if not is_discrete(n)), None)
    if shared is not None:
        return (
            f"Won't fit: offloading frees nothing on {shared.node_id}, whose GPU shares one memory "
            "with the rest of the machine. Turn offloading off."
        )
    weights, kv = on_host(req, moved, nodes)
    read = {room.node_id: room for room in req.host_free_bytes}
    unread = next((n.node_id for n in nodes if n.node_id not in read), None)
    if unread is not None:
        return (
            f"Won't fit: derate has no reading of {unread}'s own memory, so it cannot tell whether "
            f"{describe(weights, kv)} would go there. Update derate on that machine, or turn "
            "offloading off."
        )
    ranks = ranks_each(req, nodes)
    rooms = [read[n.node_id] for n in nodes]
    shm = min(rooms, key=lambda room: room.shared_bytes)
    tight = min(rooms, key=lambda room: room.free_bytes)
    spare = max(0, tight.free_bytes - HOST_PROCESSES * ranks)
    pinned = int(weights * HOST_PIN_FACTOR)
    if pinned + kv <= spare and kv <= shm.shared_bytes:
        return None
    has = f"{tight.node_id}'s own memory, which has {binary_bytes(spare)} to spare beside the engine itself."
    if pinned <= spare:
        # The cache is what is too much. Both limits, or the figure named here
        # is refused by the next one.
        left = spare - pinned
        gib = req.offload_kv_bytes * min(shm.shared_bytes, left) // kv // 2**30
        fix = f"Lower kv_offload_gb to at most {gib}." if gib else "Leave kv_offload_gb out."
        if not fits(req.offload_weight_bytes):
            fix += " The model does not fit the GPU as asked either."
        if kv <= shm.shared_bytes:
            return f"Won't fit: keeping {describe(weights, kv)} off the GPU takes up to {binary_bytes(pinned + kv)} of {has} {fix}"
        return (
            f"Won't fit: vLLM keeps offloaded KV cache in shared memory, which Linux limits to half of a "
            f"machine's own. {shm.node_id} has {binary_bytes(shm.shared_bytes)} of it free, and "
            f"{binary_bytes(kv)} is asked for. "
            + (f"{tight.node_id} also has only {binary_bytes(left)} of memory to spare for it. "
               if left < shm.shared_bytes else "")
            + fix
        )
    # A cache that is too much whatever the weights do comes down in the same
    # sentence, or the amount named here is refused for the cache next.
    room, kept, also = min(shm.shared_bytes, spare), kv, ""
    if kv > room:
        cache = req.offload_kv_bytes * room // kv // 2**30
        kept = cache * 2**30 * kv // req.offload_kv_bytes
        also = f"lower kv_offload_gb to at most {cache}" if cache else "leave kv_offload_gb out"
    shared = (f" {shm.node_id} has only {binary_bytes(shm.shared_bytes)} of shared memory free, where the cache goes."
              if kv > shm.shared_bytes else "")
    gib = int(max(0, spare - kept) // (HOST_PIN_FACTOR * ranks) // 2**30)
    if fits(gib * 2**30):
        fix = (f"Lower cpu_offload_gb to at most {gib}" if gib else "Leave cpu_offload_gb out") + (
            f" and {also}" if also else "") + ("." if shared else ", or free memory on that machine.")
    else:
        fix = (f"The most it can take is {gib} GiB a GPU, and the model does not fit the card with so little moved: "
               if gib else "") + "free memory on that machine, or serve a smaller quantization."
        fix = fix[0].upper() + fix[1:] + (f" Also {also}." if also else "")
    return f"Won't fit: keeping {describe(weights, kv)} off the GPU takes up to {binary_bytes(pinned + kv)} of {has}{shared} {fix}"


def note(req: FitRequest, least: int, most: int, nodes: Sequence[NodeProfile]) -> str:
    """What the verdict says about an offload the host has room for."""
    weights, kv = on_host(req, most, nodes)
    where = "each machine's" if len(nodes) > 1 else f"{nodes[0].node_id}'s"
    said = f"{describe(weights, kv)} {'are' if weights and kv else 'is'} kept in {where} own memory"
    if not weights:
        return said + ", for prompts seen before; the card's share of the cache is unchanged"
    if least < req.offload_weight_bytes:
        return (
            f"up to {said}; derate can be sure of only {binary_bytes(least)} a GPU leaving the card, and "
            "charges it for the rest"
        )
    return said + ", so the card is not charged for those"


def judge(
    req: FitRequest, rank_bytes: float, nodes: Sequence[NodeProfile], fits: Callable[[int], bool],
) -> tuple[str | None, list[str]]:
    """(why the machines cannot keep what is offloaded, what to say if they can)."""
    least, most = moved_weight_bytes(
        req.shape, req.plan, rank_bytes, req.offload_weight_bytes, experts_only=req.offload_experts_only)
    refusal = host_refusal(req, most, nodes, fits)
    said = refusal is None and (most or req.offload_kv_bytes)
    return refusal, [note(req, least, most, nodes)] if said else []


def remedy(req: FitRequest, over: int, node: NodeProfile, fits: Callable[[FitRequest], bool]) -> list[str]:
    """The offload that would make a refused launch fit, or nothing: both the
    card (*fits*) and the machine's memory have been asked at that size.
    Experts where there are some, since a token reads only a few of them."""
    gib = -(-(req.offload_weight_bytes + over) // 2**30)
    experts = bool(req.shape.routed_expert_params)
    asked = replace(req, offload_weight_bytes=gib * 2**30, offload_experts_only=experts)
    if (req.runtime != "vllm" or req.quantized_online or req.shape.qwen4_cache is not None or len(req.plan.node_ids) > 1
            or not fits(asked) or host_refusal(asked, gib * 2**30, [node]) is not None):
        return []
    what, how = ("experts", "cpu_offload_gb with cpu_offload_experts") if experts else ("weights", "cpu_offload_gb")
    return [f"keep {gib} GiB of its {what} in the machine's own memory ({how}, far slower to answer)"]
