"""``python3 -m control_plane.runtimes.tts`` for the one rank a speech launch
has: the shared composition and nothing else. The server takes vLLM's
spellings for the plan flags (and refuses any degree but 1 itself), so there
is no engine-specific block here.
"""

from __future__ import annotations

from ..render import base_env, rendered_flags, serve_argv
from ...command import LaunchContext
from . import SPEC


def argv(ctx: LaunchContext, rank: int) -> list[str]:
    return serve_argv(ctx, model=ctx.shape.model_id)


def env(ctx: LaunchContext, rank: int) -> dict[str, str]:
    return base_env(ctx)


RENDERED_FLAGS: tuple[str, ...] = rendered_flags(SPEC)
