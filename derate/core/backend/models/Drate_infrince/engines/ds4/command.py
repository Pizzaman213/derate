"""``ds4-server`` for the one rank a ds4 launch has. Like llama.cpp it reads
its GGUF by path, which the launcher learns from the node's weights job."""

from __future__ import annotations

from ...flags import cache_slug
from ..render import base_env, rendered_flags, serve_argv
from .. import functions
from ..spec import RUNTIME_CACHE_DIR
from ...command import LaunchContext
from . import SPEC

#: ds4 fills spare memory with a second copy of some weights, 8 GiB for
#: ds4f-q2, until 512 MiB is left on the machine. Decoding is no faster with it
#: (20.5 tok/s either way) and a 4900-token prompt takes 6.6 s rather than 5.7
#: (spark-26af, 2026-12-15). Off, the memory a launch takes does not depend on
#: what happened to be free.
NO_SPARE_COPY = {"DS4_CUDA_Q8_F16_CACHE_MB": "0"}


def argv(ctx: LaunchContext, rank: int) -> list[str]:
    if ctx.model_path_in_container is None:
        raise ValueError(
            "model_path_in_container is not set: ds4-server reads the GGUF by "
            "path, and the launcher learns that path from the node's weights job "
            "before it renders the command"
        )
    measured = SPEC.proved_model(ctx.shape.model_id)
    chosen = functions.args(
        SPEC, ctx.shape.model_id, ctx.engine_options.functions, paths=dict(ctx.function_paths),
        folder=chat_folder(ctx.shape.model_id, ctx.engine_version))
    return serve_argv(ctx, model=ctx.model_path_in_container) + functions.merge(measured.args if measured else (), chosen)


def chat_folder(model_id: str, version: str) -> str:
    """Where saved chats go: the one place that outlives a container, apart
    for each model and each ds4, whose file format is its own business. ds4
    makes it, readable by its owner only."""
    return "/".join((RUNTIME_CACHE_DIR, "ds4", version or "unpinned", cache_slug(model_id)))


def env(ctx: LaunchContext, rank: int) -> dict[str, str]:
    return {**base_env(ctx), **NO_SPARE_COPY}


RENDERED_FLAGS: tuple[str, ...] = rendered_flags(
    SPEC, *dict.fromkeys(
        a for m in SPEC.proved or ()
        for args in (m.args, *(args for f in m.functions for _, args in f.args))
        for a in args if a.startswith("-")))
