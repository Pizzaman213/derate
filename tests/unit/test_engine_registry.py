"""The engine package: the only engine table, and independent of the launcher.

``derate/core/backend/models/Drate_infrince/engines/`` used to hold a COPY of
``deploy/flags.py::RUNTIMES``, pinned here field by field until ``flags.py``
delegated. It delegates now -- ``flags.py`` imports ``ENGINES``/``spec_for``
from this package and holds no table of its own -- so what is left to enforce
is the permanent job: this package may not import the launcher, which is the
whole reason it is a sibling of ``deploy/`` rather than ``deploy/engines/``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from backend.models.Drate_infrince.engines import ENGINES, SUPPORTED, spec_for

_ROOT = Path(__file__).resolve().parents[2]

#: Packages the engine table must not drag in. ``deploy`` is the one that
#: matters -- its ``__init__`` pulls the manager, the launcher and the
#: event bus -- and the other three are there so the rule cannot be satisfied
#: by routing through a neighbour.
_FORBIDDEN = (
    "backend.models.deploy",
    "backend.serving.gateway",
    "backend.models.resolver",
    "backend.cluster.registry",
)


def test_every_engine_in_the_table_is_a_subpackage_named_after_itself():
    for name, spec in ENGINES.items():
        assert spec.name == name
        assert (
            _ROOT / "derate/core/backend/models/Drate_infrince/engines" / name / "__init__.py"
        ).is_file(), name
    assert SUPPORTED == tuple(ENGINES)


def test_the_lookup_refuses_an_unknown_engine_the_way_the_launcher_does():
    with pytest.raises(ValueError) as engines_said:
        spec_for("tensorrt")
    assert "unknown runtime 'tensorrt'" in str(engines_said.value)


def test_the_engine_package_does_not_import_the_launcher():
    """The firewall rule, enforced rather than documented.

    A subprocess because ``sys.modules`` in this one is already full of
    everything the rest of the suite imported -- asking the question in-process
    would answer about pytest's imports, not about this package's.
    """
    probe = (
        "import sys, backend.models.Drate_infrince.engines;"
        "print(':'.join(sorted(m for m in sys.modules"
        " if m.startswith(%r))))" % (_FORBIDDEN,)
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    leaked = [m for m in done.stdout.strip().split(":") if m]
    assert not leaked, (
        "backend.models.Drate_infrince.engines pulled in %s. Nothing here may import the "
        "launcher: see the package docstring for what that costs." % leaked
    )
