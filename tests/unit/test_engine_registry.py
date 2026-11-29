"""The engine package: faithful to the launcher's table, and independent of it.

Two different jobs, and the first one is temporary.

``control_plane/launch/engines/`` currently holds a COPY of ``deploy/flags.py``'s
``RUNTIMES``. That duplication is deliberate and short-lived -- the tree it is
being lifted out of is shared with other sessions, and a 700-line cut landing
in the middle of somebody else's edit loses work -- but a copy nothing checks
is exactly what this project's single-source rule exists to prevent. So the
copy is pinned, field for field, until ``flags.py`` delegates and the copy
stops existing.

The second job is permanent: this package may not import ``deploy`` and its
neighbours, and that is the whole reason it lives under ``launch/`` -- itself
kept free of those imports -- rather than in ``deploy/``.
"""

from __future__ import annotations

import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

from control_plane.deploy.flags import RUNTIMES, SUPPORTED_RUNTIMES
from control_plane.launch.engines import ENGINES, SUPPORTED, spec_for

_ROOT = Path(__file__).resolve().parents[2]

#: Packages the engine table must not drag in. ``deploy`` is the one that
#: matters -- its ``__init__`` pulls the manager, the sparkrun adapter and the
#: event bus -- and the other three are there so the rule cannot be satisfied
#: by routing through a neighbour.
_FORBIDDEN = (
    "control_plane.deploy",
    "control_plane.gateway",
    "control_plane.resolver",
    "control_plane.registry",
)


def test_the_two_tables_name_the_same_engines():
    assert set(SUPPORTED) == set(SUPPORTED_RUNTIMES)


@pytest.mark.parametrize("name", sorted(SUPPORTED))
@pytest.mark.parametrize("field", [f.name for f in dataclasses.fields(spec_for("vllm"))])
def test_every_field_of_the_copy_still_matches_the_original(name, field):
    """Field by field, not ``==``: the two dataclasses are different types.

    A parametrized assertion per field so a drift report names the field that
    drifted rather than printing two 40-field records side by side.
    """
    assert getattr(ENGINES[name], field) == getattr(RUNTIMES[name], field)


def test_the_lookup_refuses_an_unknown_engine_the_way_the_launcher_does():
    with pytest.raises(ValueError) as engines_said:
        spec_for("tensorrt")
    assert "unknown runtime 'tensorrt'" in str(engines_said.value)


def _leaked_after(statement: str) -> list[str]:
    """Run *statement* in a fresh interpreter; report forbidden modules loaded.

    A subprocess because ``sys.modules`` in this one is already full of
    everything the rest of the suite imported -- asking the question in-process
    would answer about pytest's imports, not about the package's.
    """
    probe = (
        "import sys; %s;"
        "print(':'.join(sorted(m for m in sys.modules"
        " if m.startswith(%r))))" % (statement, _FORBIDDEN)
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return [m for m in done.stdout.strip().split(":") if m]


def test_the_engine_package_does_not_import_the_launcher():
    """The firewall rule, enforced rather than documented."""
    leaked = _leaked_after("import control_plane.launch.engines")
    assert not leaked, (
        "control_plane.launch.engines pulled in %s. Nothing here may import "
        "the launcher: see the package docstring for what that costs." % leaked
    )


def test_the_launch_package_alone_does_not_import_the_launcher():
    """``launch/__init__`` runs before ``launch.engines`` does, so it is part
    of the same firewall: a heavy import there would defeat the one above."""
    leaked = _leaked_after("import control_plane.launch")
    assert not leaked, (
        "control_plane.launch pulled in %s. Keep launch/__init__.py free of "
        "deploy, gateway, resolver and registry imports." % leaked
    )


def test_the_launcher_protocol_does_not_import_the_launcher():
    """``protocol.py`` is where a convenient ``from control_plane.deploy...``
    would be tempting (it describes ``SparkrunAdapter``). Keep it honest."""
    leaked = _leaked_after("import control_plane.launch.protocol")
    assert not leaked, (
        "control_plane.launch.protocol pulled in %s. It describes the adapter "
        "without importing it." % leaked
    )
