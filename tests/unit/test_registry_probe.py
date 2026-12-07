"""Hardware identification and measured bandwidth at the registry boundary."""

import pytest

from backend.contracts import (
    DeviceClass, GB10_ADDRESSABLE, GB10_MEM_BANDWIDTH, GB10_TOTAL_MEMORY,
)
from backend.cluster.registry import probe as probe_mod, probe_local
from backend.cluster.registry.config import DISCRETE_MEMORY_RESERVE_SHARE
from backend.cluster.registry.telemetry import HostMemory
from tests.unit.registry_fixtures import GB10_ROWS, GIB, RTX3090_ROWS, RTX5090_ROWS


# ----------------------------------------------------------------------
# 1. Hardware probe
# ----------------------------------------------------------------------


def test_gb10_uses_constants_not_nvidia_smi():
    """Acceptance: probing a Spark yields GB10 and 119.7 GiB addressable.

    The row deliberately carries '[N/A]' for memory.total, which is what a real
    DGX Spark reports: unified memory has no framebuffer to describe.
    """
    profile = probe_local(node_id="spark-01", hostname="spark-01", address="10.0.0.11", rows=GB10_ROWS)
    assert profile.device_class is DeviceClass.GB10
    assert profile.addressable_memory == GB10_ADDRESSABLE
    assert profile.addressable_memory / 1024**3 == pytest.approx(119.7, abs=0.05)
    assert profile.total_memory == GB10_TOTAL_MEMORY
    assert profile.memory_bandwidth_gbps == GB10_MEM_BANDWIDTH
    assert profile.compute_capability == "12.1"


def test_gb10_addressable_is_not_the_nameplate():
    """The whole reason the constant exists: 119.7 is not 128."""
    profile = probe_local(address="10.0.0.11", rows=GB10_ROWS)
    assert profile.addressable_memory < profile.total_memory


def test_usable_memory_guardrail():
    """Acceptance: usable_memory(0.90) on GB10 is roughly 107.7 GiB."""
    profile = probe_local(address="10.0.0.11", rows=GB10_ROWS)
    assert profile.usable_memory(0.90) / 1024**3 == pytest.approx(107.7, abs=0.1)


def test_discrete_card_reserves_one_percent():
    profile = probe_local(node_id="ws", address="10.0.0.50", rows=RTX3090_ROWS, peak_bandwidth=lambda _i=0: 936.0)
    assert profile.device_class is DeviceClass.DISCRETE
    assert profile.total_memory == 24 * 1024**3
    assert DISCRETE_MEMORY_RESERVE_SHARE == 0.01
    assert profile.addressable_memory == 24 * 1024**3 - int(24 * 1024**3 * 0.01)
    assert profile.memory_bandwidth_gbps == 936.0


def test_multi_gpu_discrete_sums_memory():
    profile = probe_local(address="10.0.0.50", rows=RTX3090_ROWS * 2, peak_bandwidth=lambda _i=0: 936.0)
    assert profile.gpu_count == 2
    assert profile.total_memory == 48 * 1024**3
    assert profile.addressable_memory == 2 * (24 * 1024**3 - int(24 * 1024**3 * 0.01))
    # Bandwidth stays per-GPU; the strength score multiplies by gpu_count.
    assert profile.memory_bandwidth_gbps == 936.0


def test_unknown_card_returns_zero_bandwidth_not_a_guess():
    profile = probe_local(address="10.0.0.60", rows=[["Matrox Millennium", "8192", "1.0", "1.0"]])
    assert profile.device_class is DeviceClass.DISCRETE
    assert profile.memory_bandwidth_gbps == 0.0


@pytest.mark.parametrize(
    "clock_mhz,bus_bits,expected",
    [
        # Cards whose nameplate figure is published: the arithmetic has to
        # land on it, or the efficiency constants fitted against nameplate
        # peak no longer mean what they say.
        (10501, 384, 1008.0),  # RTX 3090 Ti / 4090
        (14001, 512, 1792.0),  # RTX 5090
        (1593, 5120, 2039.0),  # A100 80GB
    ],
)
def test_peak_bandwidth_is_clock_times_two_times_width(clock_mhz, bus_bits, expected):
    assert probe_mod.peak_bandwidth_gbps(clock_mhz, bus_bits) == pytest.approx(expected, abs=1.0)


@pytest.mark.parametrize("clock_mhz,bus_bits", [(0, 512), (14001, 0), (None, 512), (14001, None)])
def test_peak_bandwidth_is_none_without_both_numbers(clock_mhz, bus_bits):
    # GB10 answers bus width 0 and no memory clock: a non-answer, not 0 GB/s.
    assert probe_mod.peak_bandwidth_gbps(clock_mhz, bus_bits) is None




def test_discrete_card_reports_its_own_peak():
    profile = probe_local(address="10.0.0.70", rows=RTX5090_ROWS, peak_bandwidth=lambda _i=0: 1792.0)
    assert profile.device_class is DeviceClass.DISCRETE
    assert profile.memory_bandwidth_gbps == 1792.0


def test_a_card_that_does_not_answer_is_unknown_and_says_so(caplog):
    # No fallback: a card known by name is still unknown if it did not report.
    with caplog.at_level("WARNING", logger=probe_mod.log.name):
        profile = probe_local(node_id="ws", address="10.0.0.70", rows=RTX5090_ROWS, peak_bandwidth=lambda _i=0: None)
    assert profile.memory_bandwidth_gbps == 0.0
    assert any("RTX 5090" in r.getMessage() and "unknown" in r.getMessage() for r in caplog.records)


def test_there_is_no_bandwidth_table_to_fall_back_to():
    assert not hasattr(probe_mod, "MEMORY_BANDWIDTH_GBPS")
    assert not hasattr(probe_mod, "bandwidth_for")


def test_injected_rows_never_read_this_machines_nvml(monkeypatch):
    # Fake rows describe some other card; pairing them with the host's real
    # bus width would describe neither.
    monkeypatch.setattr(probe_mod, "read_peak_bandwidth", lambda: pytest.fail("read the host's NVML"))
    assert probe_local(address="10.0.0.70", rows=RTX5090_ROWS).memory_bandwidth_gbps == 0.0


def test_gb10_keeps_its_constant_whatever_nvml_says():
    profile = probe_local(address="10.0.0.11", rows=GB10_ROWS, peak_bandwidth=lambda _i=0: 9999.0)
    assert profile.memory_bandwidth_gbps == GB10_MEM_BANDWIDTH


def test_missing_nvidia_smi_on_nvidia_hardware_returns_unknown(monkeypatch):
    """Acceptance: no nvidia-smi returns UNKNOWN and does not raise.

    ``nvidia_present`` is injected rather than left to the machine running the
    tests, because it is now what decides the answer: a card the probe could
    not read is UNKNOWN, and a machine with no card is CPU. Left implicit this
    test would assert one thing on a GPU runner and the opposite on a laptop.
    """
    monkeypatch.setattr(probe_mod, "run_nvidia_smi", lambda *a, **k: None)
    profile = probe_local(
        node_id="headless",
        hostname="headless",
        address="10.0.0.9",
        nvidia_present=lambda: True,
    )
    assert profile.device_class is DeviceClass.UNKNOWN
    assert profile.total_memory == 0
    assert profile.addressable_memory == 0
    assert profile.usable_memory(0.90) == 0
    assert profile.gpu_count == 0
    # Still identifiable: the planner skips it, the UI can still list it.
    assert profile.node_id == "headless"


def test_a_machine_with_no_gpu_at_all_is_cpu_not_unknown(monkeypatch):
    """A Raspberry Pi is identified hardware, not unidentified hardware.

    It probed as UNKNOWN, which the gateway renders as "device class is not
    recognized; cannot confirm this hardware is eligible to join the pool" --
    a hedge about hardware we had in fact looked at from three directions and
    found no GPU on. Nothing about the machine changes here except the sentence
    said about it, which was the only thing that was wrong.
    """
    monkeypatch.setattr(probe_mod, "run_nvidia_smi", lambda *a, **k: None)
    profile = probe_local(
        node_id="connor-pi",
        hostname="Connor-Pi",
        address="192.168.0.45",
        sysctl=lambda *a, **k: None,
        nvidia_present=lambda: False,
        host_memory=lambda: HostMemory(
            total=2 * GIB, available=1 * GIB, swap_used=0
        ),
    )
    assert profile.device_class is DeviceClass.CPU
    # Every memory field stays 0, exactly as on a Mac: there is no GPU pool, so
    # the fit gate must still refuse every rank on this machine. Host RAM lives
    # on the live NodeState.memory_total, not here, where it would be summed
    # into cluster-wide totals.
    assert profile.total_memory == 0
    assert profile.addressable_memory == 0
    assert profile.usable_memory(0.90) == 0
    assert profile.gpu_count == 0
    assert profile.gpu_name == ""
    # No GPU to name means no empty parentheses in a reason line either.
    assert profile.describe() == "connor-pi"


def test_a_machine_that_cannot_report_its_own_memory_stays_unknown(monkeypatch):
    """The evidence CPU requires is one host reading.

    No GPU and no way to say how much RAM is here is not a CPU machine, it is
    a machine we could not look at -- a container locked down far enough that
    both /proc/meminfo and psutil come back empty. UNKNOWN is the honest answer
    and it keeps it.
    """
    monkeypatch.setattr(probe_mod, "run_nvidia_smi", lambda *a, **k: None)
    profile = probe_local(
        address="10.0.0.9",
        sysctl=lambda *a, **k: None,
        nvidia_present=lambda: False,
        host_memory=lambda: None,
    )
    assert profile.device_class is DeviceClass.UNKNOWN


def test_nvidia_hardware_is_found_without_nvidia_smi(tmp_path):
    """The gate that keeps a --gpus-less container distinguishable from a Pi.

    Both sources survive that container: the proc entry belongs to the loaded
    driver and the PCI bus is the host's, so neither needs the container
    toolkit that injects nvidia-smi. Either alone is enough -- a driver can be
    loaded with every card already handed to another container, and a card can
    sit on the bus with nothing bound to it.
    """
    absent = tmp_path / "nothing"
    driver = tmp_path / "version"
    driver.write_text("NVRM version: NVIDIA UNIX Open Kernel Module for aarch64\n")

    bus = tmp_path / "devices"
    (bus / "0000:01:00.0").mkdir(parents=True)
    (bus / "0000:01:00.0" / "vendor").write_text("0x10de\n")
    other = tmp_path / "other-devices"
    (other / "0000:00:00.0").mkdir(parents=True)
    (other / "0000:00:00.0" / "vendor").write_text("0x1b36\n")

    assert probe_mod.nvidia_hardware_present(proc=driver, pci=absent) is True
    assert probe_mod.nvidia_hardware_present(proc=absent, pci=bus) is True
    # A Pi: neither source says anything, and neither is an error.
    assert probe_mod.nvidia_hardware_present(proc=absent, pci=other) is False
    assert probe_mod.nvidia_hardware_present(proc=absent, pci=absent) is False


def test_probe_never_raises_on_garbage(monkeypatch):
    def explode(*a, **k):
        raise RuntimeError("nvidia-smi segfaulted")

    monkeypatch.setattr(probe_mod, "run_nvidia_smi", explode)
    profile = probe_local(address="10.0.0.9")
    assert profile.device_class is DeviceClass.UNKNOWN


def test_discrete_card_with_unreadable_memory_is_zeroed_not_guessed():
    profile = probe_local(address="10.0.0.9", rows=[["NVIDIA GeForce RTX 3090", "[N/A]", "550", "8.6"]])
    assert profile.addressable_memory == 0
    assert profile.usable_memory() == 0


@pytest.mark.skipif(
    not probe_mod.run_nvidia_smi(probe_mod.PROBE_QUERY), reason="no usable nvidia-smi here"
)
def test_real_hardware_probe_is_coherent():
    """Runs against whatever GPU this machine actually has."""
    profile = probe_local()
    assert profile.device_class is not DeviceClass.UNKNOWN
    assert profile.gpu_count >= 1
    assert profile.driver_version
    if profile.device_class is DeviceClass.GB10:
        assert profile.addressable_memory == GB10_ADDRESSABLE
        assert profile.usable_memory(0.90) / 1024**3 == pytest.approx(107.7, abs=0.1)


