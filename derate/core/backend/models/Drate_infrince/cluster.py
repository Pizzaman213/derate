"""Where each container of a plan goes.

One container per entry of ``plan.node_ids``, in the planner's order: the
first is the head, and ``hosts[0]`` is the address every client and every
other rank reaches it on. A rank here is a CONTAINER, not a GPU: each
container drives ``world_size // len(node_ids)`` engine ranks on its own
cards, so a single node with eight GPUs runs one container with
``--tensor-parallel-size 8``, and a two-node TP=4 plan runs one container
per node with two GPUs each. That is why the world size is checked for
dividing across the nodes rather than for equalling their count, and why an
engine's node count flag (vLLM's ``--nnodes``) is the number of nodes in a
replica, never the world size. ``plan.gpu_ids`` is one set for every node (a
contract field), which is also what every multi-node engine wants: the same
cards on every machine.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import command as _command

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from backend.contracts import ParallelismPlan

    from .command import LaunchContext, WorkloadStart


def placement_refusal(plan: "ParallelismPlan") -> str | None:
    """Why this build cannot spread *plan*'s ranks over its nodes, or None."""
    nodes = len(plan.node_ids)
    if nodes == 0:
        return "the plan names no nodes"
    world = plan.tensor_parallel * plan.pipeline_parallel * plan.data_parallel
    if world % nodes:
        return (
            f"this build places one container per node and {world} ranks do not "
            f"divide across {nodes} nodes; every node of a plan carries the same "
            "number of ranks"
        )
    if nodes == 1 and plan.data_parallel > 1:
        # No engine command here renders a data-parallel degree on one host
        # (engines/*/command.py), so the replicas the gate priced would never
        # start.
        return (
            f"this build starts one engine process per node and cannot run "
            f"{plan.data_parallel} data-parallel replicas on one node; plan data "
            "parallel across that many nodes, or use tensor parallel on this one"
        )
    return None


def plan_ranks(ctx: "LaunchContext") -> list[tuple[str, "WorkloadStart"]]:
    """``(node_id, start)`` per container, rank ``r`` on ``plan.node_ids[r]``.
    ``ValueError`` with :func:`placement_refusal`'s sentence when the plan
    cannot be placed."""
    refusal = placement_refusal(ctx.plan)
    if refusal:
        raise ValueError(refusal)
    return [
        (node_id, _command.render(ctx, rank)) for rank, node_id in enumerate(ctx.plan.node_ids)
    ]
