"""The image's entrypoint refuses a build that cannot import the node app.

It used to fall back to ``docker/placeholder_app.py``, a stdlib server that
answered ``/agent/health`` -- so a broken image passed its own HEALTHCHECK and
showed up green. The dispatch tail is run here on its own (the rest of the
script prepares ``/data`` and needs the container), once where ``backend.node``
is not importable and once where it is.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "docker" / "entrypoint.sh"
MARK = "# backend.node is the node app"


def _tail() -> str:
    text = SCRIPT.read_text()
    assert MARK in text, "the dispatch tail moved; update this test with it"
    return text[text.index(MARK):]


def _run(tmp_path: Path, pythonpath: str, tail: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = pythonpath
    return subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + tail], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=60,
    )


def test_no_stand_in_is_left_to_answer_the_healthcheck():
    assert "placeholder" not in SCRIPT.read_text()
    assert not (REPO / "docker" / "placeholder_app.py").exists()


def test_an_image_without_the_node_app_exits_non_zero_and_says_why(tmp_path):
    result = _run(tmp_path, str(tmp_path / "nothing-here"), _tail())
    assert result.returncode == 1
    assert "backend.node cannot be imported" in result.stderr


def test_an_image_with_the_node_app_execs_it(tmp_path):
    # Swap the final exec for a marker: the branch taken is what is pinned,
    # not a real node start.
    tail = _tail().replace("exec python3 -m backend.node", "echo would-exec-node")
    result = _run(tmp_path, str(REPO / "derate" / "core"), tail)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "would-exec-node"
