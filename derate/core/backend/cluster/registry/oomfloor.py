"""Where THIS machine's OOM killer fires, read off the machine.

The GB10 reserve (``config.host_reserve_bytes``, a share of the pool) knows
nothing about this node's killer, and the line a launch must stay above is
per node: spark-26af runs ``earlyoom -m 5,3`` (6.03 GiB of its
pool) and spark-4d38 ``earlyoom -m 2`` (2.43 GiB). Against the first, an 8 GiB
reserve left under 2 GiB between "the gate says it fits" and SIGTERM, and two
launches planned to 0.1-0.3 GiB of headroom died there.

earlyoom's own rule, from its argv:

* ``-m PERCENT[,KILL_PERCENT]`` -- act when MemAvailable falls to PERCENT of
  MemTotal (default 10). The first number is the SIGTERM line, the one that
  ends a launch.
* ``-M SIZE[,KILL_SIZE]`` -- the same in KiB; with both, the lower applies.
* ``-s PERCENT`` -- AND only when free swap is at or below PERCENT.

The swap condition is deliberately NOT credited. A pool with swap to spare
does not reach the kill line; it swaps instead, and a model that swaps is a
model that has stopped serving. Without earlyoom the kernel's own OOM killer
fires at about ``vm.min_free_kbytes``.

Never raises. A machine where nothing can be read reports None, and the
reserve falls back to the configured share of the pool.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

PROC = Path("/proc")
#: Scanning every pid for earlyoom costs a directory walk; its argv changes
#: when somebody edits a unit file, so once a minute is plenty.
TTL_S = 60.0
_EARLYOOM_DEFAULT_PERCENT = 10.0


@dataclass(frozen=True)
class OomFloor:
    bytes: int
    #: "earlyoom -m 5,3", or "kernel (vm.min_free_kbytes)" -- for the sentence.
    source: str


_cache: tuple[float, int, OomFloor | None] | None = None


def floor_from_argv(argv: list[str], mem_total: int) -> tuple[int, str]:
    """earlyoom's SIGTERM line in bytes, and the flags it came from."""
    percent: float | None = None
    size_kib: int | None = None
    shown: list[str] = []
    args = iter(argv[1:])
    for arg in args:
        flag, value = arg[:2], arg[2:]
        if flag not in ("-m", "-M"):
            continue
        if not value:
            value = next(args, "")
        first = value.split(",", 1)[0].strip()
        try:
            if flag == "-m":
                percent = float(first)
            else:
                size_kib = int(float(first))
        except ValueError:
            continue
        shown.append(f"{flag} {value}")
    flags = " ".join(shown) or f"default -m {_EARLYOOM_DEFAULT_PERCENT:g}"
    share = percent if percent is not None else _EARLYOOM_DEFAULT_PERCENT
    by_percent = int(mem_total * share / 100)
    if size_kib is None:
        return by_percent, flags
    by_size = size_kib * 1024
    return (min(by_percent, by_size) if percent is not None else by_size), flags


def _earlyoom_argv(proc: Path) -> list[str] | None:
    try:
        entries = list(proc.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if (entry / "comm").read_text().strip() != "earlyoom":
                continue
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [part.decode(errors="replace") for part in raw.split(b"\0") if part]
        if argv:
            return argv
    return None


def read_oom_floor(
    mem_total: int, *, proc: Path = PROC, now: float | None = None
) -> OomFloor | None:
    """This machine's kill line, cached for ``TTL_S``. None when unreadable."""
    global _cache
    now = time.monotonic() if now is None else now
    if _cache is not None and now - _cache[0] < TTL_S and _cache[1] == mem_total and proc is PROC:
        return _cache[2]
    found: OomFloor | None = None
    if mem_total > 0:
        argv = _earlyoom_argv(proc)
        if argv is not None:
            line, flags = floor_from_argv(argv, mem_total)
            found = OomFloor(line, f"earlyoom {flags}")
        else:
            try:
                kib = int((proc / "sys" / "vm" / "min_free_kbytes").read_text().strip())
                found = OomFloor(kib * 1024, "kernel (vm.min_free_kbytes)")
            except (OSError, ValueError):
                found = None
    if proc is PROC:
        _cache = (now, mem_total, found)
    return found


def floor_bytes(mem_total: int) -> int | None:
    """:func:`read_oom_floor` as the bare figure a telemetry sample carries."""
    found = read_oom_floor(mem_total) if mem_total > 0 else None
    return found.bytes if found is not None else None
