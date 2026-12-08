"""CPU and thermal telemetry on nodes without a GPU."""

import pytest

from backend.cluster.registry import hostfacts as tel
from backend.cluster.registry.probe import probe_local
from backend.cluster.registry.telemetry import read_telemetry
from tests.unit.test_registry import GIB, RTX3090_ROWS, fake_host_memory, run


def _async_value(value):
    """A stand-in for an async reader that always answers the same thing."""

    async def reader():
        return value

    return reader


def test_a_machine_with_no_gpu_reports_host_facts_instead_of_nothing(monkeypatch):
    """A Raspberry Pi joined the roster and sat at 0W / 0C / 0% forever.

    nvidia-smi is absent, so the sampler returned None and the agent never
    recorded anything -- every readout stayed at its zero default, which reads
    as broken telemetry rather than as absent hardware. There is nothing to say
    about a GPU on that machine, but /proc/meminfo, /sys/class/thermal and
    /proc/stat all answer.
    """
    profile = probe_local(
        address="192.168.0.45",
        rows=[],
        sysctl=lambda *a, **k: None,
        nvidia_present=lambda: False,
    )
    assert profile.gpu_count == 0  # the precondition the fallback is gated on
    fake_host_memory(monkeypatch, total=8 * GIB, available=6 * GIB)
    monkeypatch.setattr(
        "backend.cluster.registry.hostfacts.read_host_temperature", lambda: 47.5
    )
    monkeypatch.setattr(
        "backend.cluster.registry.hostfacts.read_cpu_utilization",
        _async_value(12.5),
    )

    sample = run(read_telemetry(profile, now=5.0, rows=[]))

    assert sample is not None
    assert sample.memory_used == 2 * GIB
    assert sample.memory_total == 8 * GIB
    assert sample.host_memory_available == 6 * GIB
    assert sample.temperature_c == 47.5
    assert sample.utilization_pct == 12.5
    # No GPU means no GPU power draw to read. Zero is not a measurement here,
    # and the gateway is what turns it into an unknown for display.
    assert sample.power_watts == 0.0


def test_a_gpu_node_with_a_wedged_nvidia_smi_reports_nothing(monkeypatch):
    """The fallback must not fire for hardware that HAS a GPU.

    Host RAM standing in for VRAM would be a wrong number rather than a missing
    one, and a wrong number outlives the outage that produced it.
    """
    profile = probe_local(address="10.0.0.50", rows=RTX3090_ROWS)
    fake_host_memory(monkeypatch, total=64 * GIB, available=8 * GIB)
    assert run(read_telemetry(profile, rows=[])) is None


def test_host_temperature_takes_the_hottest_zone_and_drops_sentinels(monkeypatch, tmp_path):
    for name, milli in (("thermal_zone0", "41200"), ("thermal_zone1", "58700"),
                        ("thermal_zone2", "-274000")):
        zone = tmp_path / name
        zone.mkdir()
        (zone / "temp").write_text(milli + "\n")
    monkeypatch.setattr(tel, "THERMAL_ZONES", tmp_path)

    # 58.7 and not 41.2 (an average would hide the hot one) and not -274, which
    # is an unpopulated sensor's sentinel rather than a temperature.
    assert tel.read_host_temperature() == 58.7


def test_host_temperature_is_unknown_when_the_board_exposes_no_zones(monkeypatch, tmp_path):
    monkeypatch.setattr(tel, "THERMAL_ZONES", tmp_path / "absent")
    assert tel.read_host_temperature() is None


def test_cpu_times_splits_proc_stat_into_busy_and_idle(monkeypatch, tmp_path):
    stat = tmp_path / "stat"
    # user nice system idle iowait irq softirq steal
    stat.write_text("cpu  100 0 50 800 40 0 10 0\ncpu0 1 2 3 4 5 6 7 8\n")
    monkeypatch.setattr(tel, "PROC_STAT", stat)

    times = tel.read_cpu_times()
    assert times.total == 1000
    assert times.busy == 160  # everything that is not idle(800) + iowait(40)


def test_cpu_utilisation_is_a_delta_between_polls(monkeypatch):
    """/proc/stat is cumulative, so one reading carries no rate at all."""
    readings = iter([
        tel._CpuTimes(busy=100, total=1000),  # first call: nothing to compare to
        tel._CpuTimes(busy=100, total=1012),  # after its own short delta: all idle
        tel._CpuTimes(busy=175, total=1312),  # the next poll: 75 busy jiffies of 300
    ])
    monkeypatch.setattr(tel, "read_cpu_times", lambda: next(readings))
    monkeypatch.setattr(tel, "_last_cpu_times", None)

    assert run(tel.read_cpu_utilization()) == 0.0
    assert run(tel.read_cpu_utilization()) == pytest.approx(25.0)


def test_cpu_utilisation_is_unknown_when_the_counters_have_not_moved(monkeypatch):
    """Two polls inside the same jiffy measure nothing.

    Returning 0% there would be indistinguishable from a genuinely idle
    machine, so it reports unknown and the next poll answers properly.
    """
    frozen = tel._CpuTimes(busy=100, total=1000)
    monkeypatch.setattr(tel, "read_cpu_times", lambda: frozen)
    monkeypatch.setattr(tel, "_last_cpu_times", None)

    assert run(tel.read_cpu_utilization()) is None
