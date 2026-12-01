"""`backend` lives under the `derate/core/` source root, not at the repo root.

pytest finds it through pyproject's `pythonpath`, but that only edits this
process's `sys.path`. The sweeps (`python3 -m tests.model_sweep`, ...) and the
many tests that spawn `python3 -c "import backend..."` need it too, so both are
done here, once: `sys.path` for this interpreter, `PYTHONPATH` for every child.
"""
import os
import sys
from pathlib import Path

_CORE = str(Path(__file__).resolve().parents[1] / "derate" / "core")
if _CORE not in sys.path:
    sys.path.insert(0, _CORE)
_inherited = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
if _CORE not in _inherited:
    os.environ["PYTHONPATH"] = os.pathsep.join([_CORE, *_inherited])
