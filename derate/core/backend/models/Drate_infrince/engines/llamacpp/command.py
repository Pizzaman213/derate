"""``llama-server`` for the one rank a llama.cpp launch has.

The model token is the GGUF's path INSIDE the container (``-m``), which the
launcher learns from the node's weights job after the download: sparkrun's
llama-cpp plugin used to rewrite ``-hf`` to ``-m`` once it had resolved the
file, and that rewrite is derate's now. ``--ctx-size`` is the shared pool
(context x concurrency); the shared composition does that multiplication
from ``EngineSpec.context_is_shared_pool``.
"""

from __future__ import annotations

from ..render import base_env, rendered_flags, serve_argv
from ...command import LaunchContext
from . import SPEC


def argv(ctx: LaunchContext, rank: int) -> list[str]:
    if ctx.model_path_in_container is None:
        raise ValueError(
            "model_path_in_container is not set: llama-server reads the GGUF by "
            "path, and the launcher learns that path from the node's weights job "
            "before it renders the command"
        )
    return serve_argv(ctx, model=ctx.model_path_in_container)


def env(ctx: LaunchContext, rank: int) -> dict[str, str]:
    return base_env(ctx)


RENDERED_FLAGS: tuple[str, ...] = rendered_flags(SPEC)
