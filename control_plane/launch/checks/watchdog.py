"""A launch that finished starting and never bound its port.

``TODO.md`` records one: both workers loaded, graph capture finished, uvicorn
logged ``Application startup complete``, and nothing was listening for thirteen
minutes with every process alive. The ready-waiter kept polling until its
whole timeout (up to 1800 s) ran out, and sparkrun's reused cluster id meant
the stale container pair then collided with the retry.

uvicorn prints that line AFTER it has bound its socket, so once the line is
seen the port should answer within moments. This is the decision about when
"should answer" has become "will not": a pure function of two timestamps, so it
is testable without a clock or a container. If the line is never seen (an
engine that words it differently) the answer is always "not stalled" -- the
check can only ever shorten a wait it has positive evidence about.
"""

from __future__ import annotations

STARTUP_COMPLETE_MARK = "Application startup complete"

#: Seconds from that line to a port that still does not answer before we stop
#: waiting. Generous against a probe that takes a few seconds, and tiny
#: against the 1800 s it replaces.
BOUND_PORT_GRACE_S = 90.0


def is_startup_complete(line: str) -> bool:
    return STARTUP_COMPLETE_MARK in line


def stalled(
    startup_complete_at: float | None,
    now: float,
    *,
    grace: float = BOUND_PORT_GRACE_S,
) -> bool:
    """True once the engine said it was up *grace* seconds ago and the caller
    has still not seen the port answer."""
    return startup_complete_at is not None and now - startup_complete_at >= grace


def explain(seconds: float) -> str:
    return (
        "the engine logged '%s' %.0f s ago but nothing is answering on its "
        "port. It initialised and never bound it, so waiting longer will not "
        "help; its containers were stopped first so a retry does not collide "
        "with them." % (STARTUP_COMPLETE_MARK, seconds)
    )
