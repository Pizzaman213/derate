#!/usr/bin/env python3
"""Is the vLLM base image derate builds on still the one the registry serves?

``docker/audio.Dockerfile`` and ``docker/tts.Dockerfile`` both start
``FROM`` the same ``ghcr.io/spark-arena/dgx-vllm-eugr-nightly:latest``, pinned
by digest. Each file says to bump the two together, and nothing checked that
they were, or whether the pin had fallen behind the registry.

Exit codes (the workflow reads them):

    0  every pin matches the registry's current digest
    1  the pins agree with each other but the registry has moved on
    2  the pins disagree, are missing, or the registry could not be read

Standard library only. This reads digests and one PyPI field; it cannot say
which vLLM version the image contains (that needs the image, which is far too
large for a hosted runner -- run ``vllm --version`` in it on the Spark box),
and it cannot say whether the newer image is *safe*. That is
``python3 -m tests.model_sweep --arch`` and the flag-catalogue diff, which need
the arm64 image. See the bump procedure in ``docker/README.md``.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = ("docker/audio.Dockerfile", "docker/tts.Dockerfile")

_BASE = re.compile(
    r"^ARG BASE=(?P<image>[A-Za-z0-9][^@\s]*)@(?P<digest>sha256:[0-9a-f]{64})\s*$", re.MULTILINE
)


def parse_pin(text: str) -> tuple[str, str] | None:
    """``(image reference, digest)`` from a Dockerfile's ``ARG BASE`` line."""
    match = _BASE.search(text)
    return (match["image"], match["digest"]) if match else None


def read_pins(root: Path, files: tuple[str, ...] = DOCKERFILES) -> dict[str, tuple[str, str] | None]:
    pins: dict[str, tuple[str, str] | None] = {}
    for name in files:
        path = root / name
        pins[name] = parse_pin(path.read_text()) if path.exists() else None
    return pins


def consistency_problems(pins: dict[str, tuple[str, str] | None]) -> list[str]:
    """Why the pins cannot be trusted as one fact. Empty when they agree."""
    problems = [
        "%s has no `ARG BASE=<image>@sha256:<digest>` line" % name
        for name, pin in pins.items()
        if pin is None
    ]
    found = {pin for pin in pins.values() if pin is not None}
    if len(found) > 1:
        problems.append(
            "the Dockerfiles pin different bases (bump them together): "
            + "; ".join("%s -> %s" % (n, p[1][:19]) for n, p in pins.items() if p)
        )
    return problems


def latest_digest(image: str) -> str | None:
    """The digest the registry currently serves for *image*, or None."""
    try:
        out = subprocess.run(
            ["docker", "buildx", "imagetools", "inspect", image, "--format", "{{json .Manifest}}"],
            capture_output=True, text=True, timeout=120, check=True,
        ).stdout
        return json.loads(out).get("digest")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def latest_pypi_version() -> str | None:
    try:
        with urllib.request.urlopen("https://pypi.org/pypi/vllm/json", timeout=30) as response:
            return json.load(response)["info"]["version"]
    except (OSError, urllib.error.URLError, ValueError, KeyError):
        return None


def render_report(
    pins: dict[str, tuple[str, str] | None],
    *,
    registry_digest: str | None,
    pypi_version: str | None,
) -> str:
    pin = next((p for p in pins.values() if p), None)
    lines = ["### vLLM base image", ""]
    if pin:
        lines += ["Pinned: `%s@%s`" % pin]
    lines += [
        "Registry `:latest` now: `%s`" % (registry_digest or "unreadable"),
        "Latest vLLM on PyPI: `%s` (for reference; the image is a nightly build and "
        "its own version is read on the Spark box with `vllm --version`)" % (pypi_version or "unreadable"),
        "",
    ]
    if pin and registry_digest and pin[1] != registry_digest:
        lines += [
            "The registry has moved on. Being behind a nightly is not itself a fault: "
            "what matters is whether the new image passes the gates. To bump, follow "
            "the procedure in `docker/README.md` (both Dockerfiles together, then "
            "`python3 -m tests.model_sweep --arch` and the flag-catalogue diff on the "
            "Spark box).",
        ]
    return "\n".join(lines) + "\n"


def main(
    argv: list[str] | None = None,
    *,
    root: Path = ROOT,
    fetch_digest: Callable[[str], str | None] = latest_digest,
    fetch_pypi: Callable[[], str | None] = latest_pypi_version,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path, help="write the markdown report here")
    parser.add_argument(
        "--consistency-only", action="store_true", help="compare the Dockerfiles only; no network"
    )
    args = parser.parse_args(argv)
    try:
        return _run(args, root, fetch_digest, fetch_pypi)
    except Exception as exc:  # a crash must not read as "the registry moved on" (1)
        print("vllm_freshness failed: %r" % (exc,), file=sys.stderr)
        return 2


def _run(
    args: argparse.Namespace,
    root: Path,
    fetch_digest: Callable[[str], str | None],
    fetch_pypi: Callable[[], str | None],
) -> int:
    pins = read_pins(root)
    problems = consistency_problems(pins)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    if args.consistency_only:
        return 0

    pin = next(p for p in pins.values() if p)
    current = fetch_digest(pin[0])
    report = render_report(pins, registry_digest=current, pypi_version=fetch_pypi())
    print(report)
    if args.report:
        args.report.write_text(report)
    if current is None:
        print("could not read the registry for %s" % pin[0], file=sys.stderr)
        return 2
    return 0 if current == pin[1] else 1


if __name__ == "__main__":
    sys.exit(main())
