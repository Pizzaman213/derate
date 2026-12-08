"""Host CPU and thermal readings, and fallbacks when /proc is unavailable.

The CPU and temperature readers prefer the kernel's own counters and sensors.
Only missing evidence reaches psutil: nothing here asks ``sys.platform``,
because Linux containers on a Mac, WSL, and a hardened /proc can all expose
different subsets of the same readings.

Memory's /proc reader stays with telemetry's pool accounting and calls
``host_memory`` here when its file cannot be read. psutil remains a lazy, soft
dependency: its absence leaves an unknown reading, never a fabricated zero.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from .probe import _num

log = logging.getLogger(__name__)
THERMAL_ZONES = Path("/sys/class/thermal")
PROC_STAT = Path("/proc/stat")
# A zone reporting outside this range is handing back a sentinel rather than a
# temperature. Unpopulated sensors read 0 or -274 on plenty of boards.
TEMP_MIN_C = 1.0
TEMP_MAX_C = 150.0
# How long the first CPU reading waits for something to difference against.
# /proc/stat is cumulative, so one reading carries no rate at all.
CPU_FIRST_DELTA_S = 0.12


def _psutil():
    """psutil, or None. Imported lazily so this module is importable without it."""
    try:
        import psutil
    except Exception as exc:  # pragma: no cover - exercised only where it is absent
        log.debug("psutil unavailable, host facts stay unknown: %s", exc)
        return None
    return psutil


def host_memory() -> tuple[int, int, int] | None:
    """``(total, available, swap_used)`` in bytes, or None.

    ``available`` rather than free, matching the ``MemAvailable`` choice the
    Linux reader documents: page cache is reclaimable, and counting it as spent
    would read as a permanently full machine. psutil computes the same quantity
    per platform, which is the reason to use it rather than to divide a
    ``vm_stat`` page count here and get it subtly wrong.
    """
    ps = _psutil()
    if ps is None:
        return None
    try:
        vm = ps.virtual_memory()
        swap = ps.swap_memory()
    except Exception as exc:
        log.debug("psutil could not read memory: %s", exc)
        return None
    return int(vm.total), int(vm.available), int(swap.used)


def cpu_utilization() -> float | None:
    """Busy percentage since the previous call, or None.

    ``interval=None`` is non-blocking and differences against psutil's own
    previous reading, which is the same contract ``read_cpu_utilization`` has
    with its ``_last_cpu_times`` global -- including that the first call after
    start has nothing to difference against and reports 0.0.
    """
    ps = _psutil()
    if ps is None:
        return None
    try:
        return float(ps.cpu_percent(interval=None))
    except Exception as exc:
        log.debug("psutil could not read cpu: %s", exc)
        return None


def temperature() -> float | None:
    """Always None, on purpose.

    ``psutil.sensors_temperatures`` is Linux-only. macOS needs root for
    ``powermetrics`` and the SMC otherwise; Windows exposes motherboard
    thermal zones through WMI that are not the GPU. There is no portable
    reading here, and the honest answer is the one the gateway already renders
    as an em dash. A motherboard sensor reported as a board temperature would
    be a number nobody could tell from a measurement.

    Present as a function rather than absent so the fallthrough in
    ``read_host_temperature`` reads the same as the other two.
    """
    return None


def read_host_temperature() -> float | None:
    """The hottest thermal zone in degrees C, or None when there are none.

    Same aggregation rule as the GPU path: a node is one planning unit, so it
    reports its hottest sensor rather than an average that hides a hot one. A
    machine exposing no /sys/class/thermal at all returns None, which is
    reported as unknown -- never as a cold 0, which reads like a measurement.
    """
    try:
        zones = sorted(THERMAL_ZONES.glob("thermal_zone*/temp"))
    except OSError:
        return temperature()
    readings: list[float] = []
    for zone in zones:
        try:
            milli = _num(zone.read_text())
        except OSError:
            continue
        if milli is None:
            continue
        celsius = milli / 1000.0
        if TEMP_MIN_C <= celsius <= TEMP_MAX_C:
            readings.append(celsius)
    return max(readings) if readings else None


@dataclass(frozen=True)
class _CpuTimes:
    """The aggregate cpu line of /proc/stat, split into busy and idle."""

    busy: int
    total: int


def read_cpu_times() -> _CpuTimes | None:
    try:
        first = PROC_STAT.read_text().split("\n", 1)[0]
    except OSError:
        return None
    parts = first.split()
    if len(parts) < 5 or parts[0] != "cpu":
        return None
    try:
        values = [int(cell) for cell in parts[1:]]
    except ValueError:
        return None
    # Fields 3 and 4 are idle and iowait; everything else is the CPU doing
    # something. iowait counts as idle because the CPU is available.
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values)
    return _CpuTimes(busy=max(0, total - idle), total=total)


_last_cpu_times: _CpuTimes | None = None


async def read_cpu_utilization() -> float | None:
    """Busy percentage of the whole CPU since the previous call.

    /proc/stat is cumulative, so a single reading carries no rate. Every poll
    after the first differences against the one before it, which at the sample
    cadence is exactly the window the UI draws. The first call has nothing to
    difference against and takes its own short delta rather than reporting a
    fabricated 0%.
    """
    global _last_cpu_times
    current = read_cpu_times()
    if current is None:
        # No /proc/stat. psutil keeps its own previous reading, so it has the
        # same difference-against-last-call contract as the block below --
        # including that the first call has nothing to difference against.
        return cpu_utilization()
    previous = _last_cpu_times
    _last_cpu_times = current
    if previous is None or current.total <= previous.total:
        # Nothing to difference against: either the first call ever, or one
        # soon enough after the last that the counters have not ticked. Take a
        # short delta of our own rather than reporting a fabricated 0%.
        await asyncio.sleep(CPU_FIRST_DELTA_S)
        previous, current = current, read_cpu_times()
        if current is None:
            return None
        _last_cpu_times = current
    span = current.total - previous.total
    if span <= 0:
        return None
    busy = current.busy - previous.busy
    return max(0.0, min(100.0, busy / span * 100.0))
