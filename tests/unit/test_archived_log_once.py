"""A failed launch's archived log carries the launcher's output once.

The launcher's output streams into the log buffer AND comes back as the
error's raw, which `_fail_launch` puts under "--- launcher output ---". The
archive used to print both: d-d59d4918's 50 lines, twice.
"""

from __future__ import annotations

from backend.models.deploy import progress
from backend.models.Drate_infrince.launcher import LaunchError
from tests import fixtures as fx
from tests.unit.test_deploy import FakeProbe, make_manager, wait_for


def test_the_archived_log_holds_the_launchers_output_once(tmp_path):
    """The indented dump stays; a line only the buffer has is still kept."""
    manager = make_manager(tmp_path, probe=FakeProbe())
    output = ["spark-01: pulling the image", "VRAM Estimation:", "  Model dtype:      nvfp4",
              "spark-02: weights download failed: rsync failed (rc=20) on 192.168.11.13"]

    def launch(*_args, on_output=None, **_kwargs):
        for line in ["only the buffer saw this"] + [ln.strip() for ln in output]:
            on_output(line)
        raise LaunchError("spark-02: weights download failed", raw="\n".join(output))

    manager.adapter.launch = launch
    try:
        dep = manager.launch(fx.GPT_OSS_120B, fx.pp2_plan(), fx.fits(), "vllm", 65536, 256)
        archived = manager.failed_log_dir / ("%s.log" % dep.deployment_id)
        assert wait_for(archived.exists, timeout=5)
        text = archived.read_text()
        assert text.count("Model dtype:") == 1
        assert "  Model dtype:      nvfp4" in text  # the indented copy
        assert text.count("on 192.168.11.13") == 1
        assert "only the buffer saw this" in text
        assert "--- printed besides the launcher's output above ---" in text
        assert "--- the launch, as it was printed ---" not in text
    finally:
        manager.close()


def test_without_a_launcher_dump_every_buffered_line_is_kept():
    lines = ["a", "  b"]
    assert progress.not_in_launcher_dump("backend exited during startup", lines) == lines


def test_a_backend_log_tail_after_the_dump_is_not_counted_as_the_launchers():
    error = "x\n--- launcher output ---\nA\n--- backend log tail ---\nB"
    assert progress.not_in_launcher_dump(error, ["A", "B"]) == ["B"]
