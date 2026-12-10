"""``python3 -m sglang.launch_server`` for one rank: the shared composition
plus SGLang's own rendezvous, ``--nnodes/--node-rank/--dist-init-addr`` on
every rank of a replica (no ``--headless``, no torch master port).
"""

from __future__ import annotations

from ..render import base_env, rendered_flags, serve_argv
from ...command import LaunchContext
from . import SPEC, qwen4

NNODES = "--nnodes"
NODE_RANK = "--node-rank"
DIST_INIT_ADDR = "--dist-init-addr"


def multinode_tokens(ctx: LaunchContext, rank: int) -> list[str]:
    hosts = ctx.hosts
    if len(hosts) <= 1:
        return []
    if ctx.rendezvous is None:
        raise ValueError("a launch across several hosts needs a rendezvous (master and DP ports)")
    dp = max(1, ctx.plan.data_parallel)
    if len(hosts) % dp:
        raise ValueError(
            f"{len(hosts)} hosts cannot be split into {dp} data-parallel replicas"
        )
    per_replica = len(hosts) // dp
    dp_rank, intra = divmod(rank, per_replica)
    if per_replica <= 1:
        if ctx.plan.expert_parallel > 1:
            # One host per replica gets no rendezvous, so each replica is a
            # lone server holding every expert, not 1/EP of them as priced.
            raise ValueError(
                f"sglang cannot split experts across {dp} single-host replicas: "
                f"each would load every expert. Use tensor parallel across the "
                "nodes for expert parallel, or plan without expert parallel"
            )
        return []
    master = hosts[dp_rank * per_replica]
    return [
        NNODES, str(per_replica),
        NODE_RANK, str(intra),
        DIST_INIT_ADDR, f"{master}:{ctx.rendezvous.master_port}",
    ]


def argv(ctx: LaunchContext, rank: int) -> list[str]:
    out = serve_argv(ctx, model=ctx.shape.model_id, multinode=multinode_tokens(ctx, rank))
    if not ctx.custom_command:
        out += qwen4.recipe_tokens(ctx)
    return out


def env(ctx: LaunchContext, rank: int) -> dict[str, str]:
    return base_env(ctx)


RENDERED_FLAGS: tuple[str, ...] = rendered_flags(SPEC, NNODES, NODE_RANK, DIST_INIT_ADDR)
