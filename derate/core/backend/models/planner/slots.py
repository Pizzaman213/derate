"""Machines -> GPU slots, in the order they are used.

A slot is one rank: one card on a multi-GPU discrete machine, or the whole
memory pool on a GB10, a Jetson, a one-card PC or a CPU box (fit's
`ranks_per_node`). Machines are used biggest first so a model lands on as few
of them as possible; the operator's own order is kept when they named them,
because the first one is the pipeline head.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from backend.contracts import NodeProfile
from backend.models.fit.calculator import ranks_per_node


def per_machine(node: NodeProfile, gpu_ids: tuple[int, ...] | None) -> int:
    """How many slots this machine offers: the selected cards, else every rank."""
    return len(gpu_ids) if gpu_ids else ranks_per_node(node)


def order(
    nodes: list[NodeProfile],
    *,
    pinned: bool,
    gpu_ids: tuple[int, ...] | None = None,
    allocatable: Mapping[str, int] | None = None,
    last: Callable[[NodeProfile], bool] = lambda node: False,
) -> tuple[list[NodeProfile], list[str]]:
    """The machines in the order a plan fills them, and what was left out.

    One CPU architecture per deployment: an engine image is built for one,
    and the ranks of a split run the same image. Unpinned, the machines that
    do not share the biggest machine's architecture are left out and named;
    pinned, that mix is the operator's request and is refused by `place`.
    *last* picks out machines to fill only after every other, whatever their size.
    """
    if pinned or not nodes:
        return list(nodes), []

    def capacity(n: NodeProfile) -> int:
        per_slot = (allocatable or {}).get(n.node_id)
        if per_slot is None:
            per_slot = n.rank_memory()
        return per_slot * per_machine(n, gpu_ids)

    ranked = sorted(nodes, key=lambda n: (last(n), -capacity(n), n.node_id))
    head_arch = ranked[0].arch
    kept = [n for n in ranked if n.arch == head_arch or not n.arch or not head_arch]
    left = [n.node_id for n in ranked if n not in kept]
    notes = []
    if left:
        notes.append(
            f"{', '.join(left)} {'runs' if len(left) == 1 else 'run'} a different CPU "
            f"architecture from {ranked[0].node_id}, and one deployment runs one "
            f"engine image, so {'it was' if len(left) == 1 else 'they were'} left out."
        )
    return kept, notes


def mixed_arch(nodes: list[NodeProfile]) -> str | None:
    """Why these named machines cannot serve one model together, or None."""
    archs = sorted({n.arch for n in nodes if n.arch})
    if len(archs) < 2:
        return None
    return (
        f"These machines mix CPU architectures ({', '.join(archs)}); the ranks of "
        f"one deployment run one engine image, which is built for one. Pick "
        f"machines of one architecture."
    )
