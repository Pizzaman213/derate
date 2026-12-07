"""Each node's budget keeps back ITS OWN kill line, not one constant for all.

spark-26af runs `earlyoom -m 5,3 -s 100` and spark-4d38 `earlyoom -m 2 -s 80`
(read off `/proc/<pid>/cmdline` on both, 2026-12-02). An 8 GiB reserve was
1.97 GiB above the first one's SIGTERM line.
"""

from __future__ import annotations

import pytest

from backend.cluster.registry import oomfloor
from backend.cluster.registry.config import (
    HOST_MEMORY_RESERVE,
    MIN_HEADROOM,
    host_reserve_bytes,
    host_reserve_for,
)
from backend.cluster.registry.oomfloor import floor_from_argv, read_oom_floor

GIB = 2**30
SPARK_26AF = 126420876 * 1024  # MemTotal
SPARK_4D38 = 127600524 * 1024
PREFER = "--prefer", "(vllm|python3)", "--avoid", "(sshd)"


@pytest.mark.parametrize(("argv", "total", "gib", "flags"), [
    (["earlyoom", "-m", "5,3", "-s", "100", *PREFER], SPARK_26AF, 6.03, "-m 5,3"),
    (["earlyoom", "-m", "2", "-s", "80", *PREFER], SPARK_4D38, 2.43, "-m 2"),
    (["earlyoom", "-m5"], SPARK_26AF, 6.03, "-m 5"),
    (["earlyoom"], SPARK_26AF, 12.06, "default -m 10"),
    # -M is KiB, and with both the lower one applies.
    (["earlyoom", "-m", "5", "-M", "1048576"], SPARK_26AF, 1.0, "-m 5 -M 1048576"),
    (["earlyoom", "-M", "3145728,1048576"], SPARK_26AF, 3.0, "-M 3145728,1048576"),
])
def test_the_sigterm_line_is_read_off_earlyooms_argv(argv, total, gib, flags):
    floor, shown = floor_from_argv(argv, total)
    assert floor / GIB == pytest.approx(gib, abs=0.01)
    assert shown == flags


def _proc(tmp_path, argv: list[str] | None, min_free: str | None = "45056"):
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "comm").write_text("systemd\n")
    (tmp_path / "1" / "cmdline").write_bytes(b"/sbin/init\0")
    if argv is not None:
        (tmp_path / "812").mkdir()
        (tmp_path / "812" / "comm").write_text("earlyoom\n")
        (tmp_path / "812" / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    if min_free is not None:
        (tmp_path / "sys" / "vm").mkdir(parents=True)
        (tmp_path / "sys" / "vm" / "min_free_kbytes").write_text(min_free)
    return tmp_path


def test_a_running_earlyoom_is_found_and_named(tmp_path):
    found = read_oom_floor(SPARK_26AF, proc=_proc(tmp_path, ["/usr/bin/earlyoom", "-m", "5,3"]))
    assert found is not None and found.source == "earlyoom -m 5,3"
    assert found.bytes / GIB == pytest.approx(6.03, abs=0.01)


def test_without_earlyoom_the_kernel_line_is_min_free(tmp_path):
    found = read_oom_floor(SPARK_26AF, proc=_proc(tmp_path, None))
    assert found == oomfloor.OomFloor(45056 * 1024, "kernel (vm.min_free_kbytes)")


def test_nothing_readable_is_none_never_zero(tmp_path):
    assert read_oom_floor(SPARK_26AF, proc=_proc(tmp_path, None, min_free=None)) is None
    (tmp_path / "x").mkdir()
    assert read_oom_floor(0, proc=_proc(tmp_path / "x", None)) is None


def test_the_reserve_is_the_larger_of_the_constant_and_the_floor_plus_headroom():
    assert MIN_HEADROOM == 4 * GIB
    on_26af = host_reserve_for(HOST_MEMORY_RESERVE, int(6.03 * GIB))
    assert on_26af == int(6.03 * GIB) + MIN_HEADROOM > HOST_MEMORY_RESERVE
    assert host_reserve_for(HOST_MEMORY_RESERVE, int(2.43 * GIB)) == HOST_MEMORY_RESERVE
    # An older agent reports no floor: the reserve is what it always was.
    assert host_reserve_for(HOST_MEMORY_RESERVE, None) == HOST_MEMORY_RESERVE


def test_a_sparks_live_budget_keeps_back_its_own_kill_line_and_an_old_agent_keeps_the_share():
    from backend.cluster.registry import probe_local
    from backend.cluster.registry.telemetry import TelemetrySample, allocatable_bytes
    from tests.unit.registry_fixtures import GB10_ROWS

    profile = probe_local(address="10.0.0.11", rows=GB10_ROWS)

    def sample(floor):
        return TelemetrySample(
            ts=1.0, memory_used=10 * GIB, memory_total=SPARK_26AF, power_watts=0.0,
            temperature_c=0.0, utilization_pct=0.0, host_memory_total=SPARK_26AF,
            host_memory_available=60 * GIB, oom_floor_bytes=floor,
        )

    floor = floor_from_argv(["earlyoom", "-m", "5,3"], SPARK_26AF)[0]
    assert allocatable_bytes(profile, sample(floor)) == 60 * GIB - floor - MIN_HEADROOM
    assert allocatable_bytes(profile, sample(None)) == 60 * GIB - host_reserve_bytes(SPARK_26AF)
    # The agent's live payload carries it; the history sample shape does not.
    from backend.cluster.registry.serde import telemetry_to_dict

    assert telemetry_to_dict("spark-26af", sample(floor))["oom_floor_bytes"] == floor
    assert "oom_floor_bytes" not in sample(floor).as_dict()
