"""The docker calls an app needs, through one injectable seam.

Every call goes through :class:`Docker`, whose runner returns a
:class:`~backend.cluster.links.runner.CommandResult` and never raises -- a
missing binary is code 127, a timeout ``timed_out`` -- so a test fakes the
whole daemon with a function, and production is :class:`SubprocessDocker`.

**An app's variables never touch the CLI.** They go to ``docker create
--env-file /dev/stdin``, one line each: never on the command line, where `ps`
reads the key and the password, and never in the docker CLI's own
environment, where a definition naming ``DOCKER_HOST``, ``PATH`` or
``LD_PRELOAD`` would steer the very process that holds the secrets. The CLI
always runs with the coordinator's environment, unchanged.

**Every container is made the same way**: host network (so it reaches
`/v1`), its one named volume, its label, and a floor of confinement no
definition can lower -- no raw sockets (``NET_RAW`` would let it read every
packet on the host's interfaces, keys and session cookies included), no
privilege gain through setuid binaries, and a ceiling on processes and memory
so an app cannot starve the models that share this machine's memory.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from typing import Protocol

from backend.cluster.links.runner import CommandResult

from .spec import AppSpec

LABEL = "io.derate.app"
#: The confinement every app gets. Not configurable from a definition.
HARDENING = (
    "--cap-drop", "NET_RAW",
    "--security-opt", "no-new-privileges",
    "--pids-limit", "4096",
    "--memory", "16g",
)
PULL_TIMEOUT_S = 1800.0
CALL_TIMEOUT_S = 30.0
STOP_GRACE_S = 20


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
        self._binary = binary or shutil.which("docker") or "docker"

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


class DockerError(RuntimeError):
    """A docker call that failed; the message is docker's own last line."""


def _last_line(result: CommandResult) -> str:
    if result.timed_out:
        return "docker did not answer in time."
    if result.returncode == 127:
        return "docker is not installed here, or this process cannot run it."
    text = (result.stderr or result.stdout).strip().splitlines()
    return text[-1] if text else f"docker exited {result.returncode}."


class Docker:
    def __init__(self, run: DockerRunner | None = None) -> None:
        self._run = run or SubprocessDocker()

    def _ok(self, args: list[str], **kw) -> CommandResult:
        result = self._run(args, **kw)
        if not result.ok:
            raise DockerError(_last_line(result))
        return result

    # -- images ---------------------------------------------------------------

    def pull(self, image: str) -> None:
        self._ok(["pull", image], timeout=PULL_TIMEOUT_S)

    def has_image(self, image: str) -> bool:
        """Whether *image* is already in this machine's image store. A key
        renewal or a password reset recreates from it rather than pulling: a
        registry outage must not take a working app down for a key change,
        and a tag that moved upstream must not upgrade it behind the
        operator's back."""
        return self._run(["image", "inspect", "--format", "{{.Id}}", image]).ok

    def image_arches(self, image: str) -> tuple[list[str] | None, str | None]:
        """Architectures the registry lists for *image*, or ``(None, why)``.

        ``None`` with no reason means the image exists but is a single
        manifest, which does not say what it was built for.
        """
        result = self._run(["manifest", "inspect", image], timeout=CALL_TIMEOUT_S)
        if not result.ok:
            # docker's own line can quote whatever the registry answered;
            # say that it failed, not what came back.
            if result.returncode == 127 or result.timed_out:
                return None, _last_line(result)
            return None, "the registry has no such image, or did not answer for it."
        try:
            doc = json.loads(result.stdout)
        except ValueError:
            return None, "the registry answered something that is not a manifest."
        manifests = doc.get("manifests") if isinstance(doc, dict) else None
        if not isinstance(manifests, list):
            return None, None
        arches = sorted(
            {
                m.get("platform", {}).get("architecture")
                for m in manifests
                if isinstance(m, dict)
                and m.get("platform", {}).get("architecture") not in (None, "unknown")
            }
        )
        return arches, None

    # -- containers -----------------------------------------------------------

    def create(self, spec: AppSpec, env: dict[str, str], command: tuple[str, ...]) -> None:
        args = [
            "create",
            "--name", spec.container,
            "--label", f"{LABEL}={spec.id}",
            "--network", "host",
            "--restart", "unless-stopped",
            *HARDENING,
            "--env-file", "/dev/stdin",
        ]
        if spec.data:
            args += ["-v", f"{spec.volume}:{spec.data}"]
        args += [spec.image, *command]
        lines = []
        for name in sorted(env):
            value = env[name]
            if any(c in value for c in "\n\r\0"):
                raise DockerError(f"{name} has a line break in it, which an env file cannot carry.")
            lines.append(f"{name}={value}")
        self._ok(args, input=("\n".join(lines) + "\n").encode("utf-8"))

    def copy_in(self, spec: AppSpec, tar: bytes) -> None:
        self._ok(["cp", "-", f"{spec.container}:/"], input=tar)

    def start(self, spec: AppSpec) -> None:
        self._ok(["start", spec.container])

    def stop(self, spec: AppSpec) -> None:
        self._ok(["stop", "-t", str(STOP_GRACE_S), spec.container], timeout=STOP_GRACE_S + 15)

    def restart(self, spec: AppSpec) -> None:
        self._ok(["restart", "-t", str(STOP_GRACE_S), spec.container], timeout=STOP_GRACE_S + 30)

    def remove(self, spec: AppSpec) -> None:
        result = self._run(["rm", "-f", spec.container])
        if not result.ok and "No such container" not in result.stderr:
            raise DockerError(_last_line(result))

    def remove_volume(self, spec: AppSpec) -> None:
        result = self._run(["volume", "rm", spec.volume])
        if not result.ok and "no such volume" not in result.stderr.lower():
            raise DockerError(_last_line(result))

    def states(self) -> dict[str, tuple[str, str]] | None:
        """``app id -> (state, docker's own status line)`` for every app
        container, or ``None`` when docker cannot be asked."""
        result = self._run(
            [
                "ps", "-a", "--no-trunc",
                "--filter", f"label={LABEL}",
                "--format", '{{.Label "' + LABEL + '"}}\t{{.State}}\t{{.Status}}',
            ]
        )
        if not result.ok:
            return None
        out: dict[str, tuple[str, str]] = {}
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[0]:
                out[parts[0]] = (parts[1].strip(), parts[2].strip())
        return out

    def env_of(self, spec: AppSpec) -> dict[str, str]:
        """The container's own environment, or ``{}``. Read only to carry a
        generated login across a recreate; never returned to a caller."""
        result = self._run(["inspect", "--format", "{{json .Config.Env}}", spec.container])
        if not result.ok:
            return {}
        try:
            pairs = json.loads(result.stdout)
        except ValueError:
            return {}
        return dict(p.split("=", 1) for p in pairs or [] if isinstance(p, str) and "=" in p)

    def logs(self, spec: AppSpec, tail: int) -> str:
        result = self._ok(["logs", "--tail", str(tail), "--timestamps", spec.container])
        # Docker writes the container's stdout and stderr to its own two; each
        # line starts with an RFC 3339 timestamp, so one stable sort on it puts
        # them back in the order they were written.
        lines = [*result.stdout.splitlines(), *result.stderr.splitlines()]
        lines.sort(key=lambda line: line.split(" ", 1)[0])
        return "\n".join(line for line in lines if line.strip())
