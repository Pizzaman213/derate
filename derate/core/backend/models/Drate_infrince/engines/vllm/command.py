"""``vllm serve`` for one rank: the shared composition plus torch's own
multi-node rendezvous.

The multi-node block reproduces what sparkrun 0.2.40 generated per node
(``runtimes/vllm_distributed.py::generate_node_command``): ``--nnodes`` and
``--node-rank`` with torch's ``--master-addr``/``--master-port`` on every
rank of a replica and ``--headless`` on every rank but the replica's first;
with data parallel, ``--data-parallel-size/-rank/-address/-rpc-port`` so the
replicas find the one DP coordinator on the launch's first host.
"""

from __future__ import annotations

from ...flags import is_hub_gguf_blob
from ..render import base_env, rendered_flags, serve_argv
from ...command import LaunchContext
from . import SPEC
from .gguf import TEXT_ONLY, TOKENIZER, gguf_refusal

NNODES = "--nnodes"
NODE_RANK = "--node-rank"
MASTER_ADDR = "--master-addr"
MASTER_PORT = "--master-port"
HEADLESS = "--headless"
DP_SIZE = "--data-parallel-size"
DP_RANK = "--data-parallel-rank"
DP_ADDRESS = "--data-parallel-address"
DP_RPC_PORT = "--data-parallel-rpc-port"


def multinode_tokens(ctx: LaunchContext, rank: int) -> list[str]:
    """torch's rendezvous flags for *rank*, or nothing on one host."""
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
    out: list[str] = []
    if per_replica > 1:
        out += [
            NNODES, str(per_replica),
            NODE_RANK, str(intra),
            MASTER_ADDR, hosts[dp_rank * per_replica],
            MASTER_PORT, str(ctx.rendezvous.master_port),
        ]
        if intra > 0:
            out.append(HEADLESS)
    if dp > 1:
        out += [
            DP_SIZE, str(dp),
            DP_RANK, str(dp_rank),
            DP_ADDRESS, ctx.rendezvous.dp_address,
            DP_RPC_PORT, str(ctx.rendezvous.dp_rpc_port),
        ]
    return out


ENGRAM_CONFIG = "--engram-config"
#: `LaunchContext.ple_tables` -> one argv token, a fixed literal: nothing an
#: operator types reaches it.
ENGRAM = {"host": '{"disk_offload": true}', "device": '{"cpu_offload": false}'}


def argv(ctx: LaunchContext, rank: int) -> list[str]:
    if not is_hub_gguf_blob(ctx.shape.model_id):
        out = serve_argv(ctx, model=ctx.shape.model_id, multinode=multinode_tokens(ctx, rank))
        if ctx.ple_tables is not None:
            out += [ENGRAM_CONFIG, ENGRAM[ctx.ple_tables]]
        return out
    # A GGUF goes in by its path inside the cache mount -- part 1 of a split,
    # which the plugin finds the rest beside, as llama.cpp does -- once the
    # launcher has it; a preview, which asks no node, shows the hub spelling.
    refusal = gguf_refusal("vllm", ctx.shape, 1)
    if refusal is not None:
        raise ValueError(refusal)
    model = ctx.model_path_in_container or ctx.shape.model_id
    return [
        *serve_argv(ctx, model=model, multinode=multinode_tokens(ctx, rank)),
        TOKENIZER, str(ctx.shape.base_model), TEXT_ONLY,
    ]


def env(ctx: LaunchContext, rank: int) -> dict[str, str]:
    return base_env(ctx)


#: Every flag `argv` can ever emit. The pin-time flag check and the harness's
#: `--image` mode hold a candidate image to this list.
RENDERED_FLAGS: tuple[str, ...] = rendered_flags(
    SPEC,
    NNODES, NODE_RANK, MASTER_ADDR, MASTER_PORT, HEADLESS,
    DP_SIZE, DP_RANK, DP_ADDRESS, DP_RPC_PORT, TOKENIZER,
)
