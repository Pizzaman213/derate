"""The docker CLI on this machine, through one injectable seam.

Two things on a node talk to the daemon: the apps runner
(``serving/apps/docker.py``) and the workload executor
(``models/Drate_infrince/host.py``). Both go through :class:`DockerRunner`, a
callable that takes the CLI's argument list and answers a
:class:`~backend.cluster.links.runner.CommandResult` and **never raises** -- a
missing binary is code 127, a timeout is ``timed_out`` -- so a test fakes the
whole daemon with a function and production is :class:`SubprocessDocker`.

It lives here, beside ``containers.py`` and ``procs.py``, because it is about
this machine and because the node agent imports it on every worker: the apps
package's ``__init__`` pulls the gateway's keys, httpx and yaml in behind it,
which a worker must never pay for.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from typing import Protocol

from backend.cluster.links.runner import CommandResult

CALL_TIMEOUT_S = 30.0


def docker_binary() -> str:
    """The `docker` on PATH, or the bare name so a missing one is a 127."""
    return shutil.which("docker") or "docker"


class DockerRunner(Protocol):
    def __call__(
        self,
        args: list[str],
        *,
        timeout: float = CALL_TIMEOUT_S,
        input: bytes | None = None,
    ) -> CommandResult: ...


class SubprocessDocker:
    """The real daemon, through the `docker` CLI on PATH.

    Not ``links.runner.SubprocessRunner``: that one runs text in and out, and
    `docker cp -` and `--env-file /dev/stdin` need bytes on stdin. Same
    never-raise contract and the same ``CommandResult``.
    """

    def __init__(self, binary: str | None = None) -> None:
        self._binary = binary or docker_binary()

    def __call__(self, args, *, timeout=CALL_TIMEOUT_S, input=None) -> CommandResult:
        argv = [self._binary, *args]
        started = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                input=input,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return CommandResult(tuple(argv), -1, "", "timed out", time.monotonic() - started, True)
        except (OSError, ValueError) as exc:
            return CommandResult(tuple(argv), 127, "", str(exc), time.monotonic() - started)
        return CommandResult(
            tuple(argv),
            proc.returncode,
            proc.stdout.decode("utf-8", "replace"),
            proc.stderr.decode("utf-8", "replace"),
            time.monotonic() - started,
        )


def last_line(result: CommandResult) -> str:
    """Docker's own last line, or the sentence for a daemon that said nothing."""
    if result.timed_out:
        return "docker did not answer in time."
    if result.returncode == 127:
        return "docker is not installed here, or this process cannot run it."
    text = (result.stderr or result.stdout).strip().splitlines()
    return text[-1] if text else f"docker exited {result.returncode}."


#: The lines docker prints around the reason rather than as it. ``docker
#: start`` ends with ``Error: failed to start containers: <name>`` after the
#: daemon's own sentence; ``Error response from daemon:`` is a prefix on that
#: sentence, not the sentence.
_REASON_NOISE = ("failed to start containers", "Error: failed to start")
_REASON_PREFIX = "Error response from daemon: "
REASON_MAX_CHARS = 300


def docker_reason(result: CommandResult) -> str:
    """What went wrong, in docker's own words: the first stderr line that is
    not the generic epilogue, joined with the last line when that is a
    different reason and not the epilogue either.

    ``docker start`` on a container whose entrypoint does not exist prints
    ``Error response from daemon: ... exec: "--privileged": executable file
    not found in $PATH`` and then ``Error: failed to start containers:
    derate-dw-...-r0``; :func:`last_line` keeps the second, which names the
    container the caller already knows and not the reason. Bounded to
    ``REASON_MAX_CHARS``; the same sentences as ``last_line`` for a timeout
    and a missing binary.
    """
    if result.timed_out or result.returncode == 127:
        return last_line(result)
    lines = [line.strip() for line in (result.stderr or result.stdout).splitlines() if line.strip()]
    reasons = [line for line in lines if not any(noise in line for noise in _REASON_NOISE)]
    if not reasons:
        return last_line(result)
    first, last = reasons[0], reasons[-1]
    text = first if first == last else f"{first} ({last})"
    if text.startswith(_REASON_PREFIX):
        text = text[len(_REASON_PREFIX):]
    return text[:REASON_MAX_CHARS]
