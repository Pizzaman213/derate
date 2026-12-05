"""derate's own inference launcher: the engines it can run, how each one is
started, and the machinery that starts it on every node without ssh.

The package docstring is the only thing this module holds. Nothing is
re-exported from here on purpose: ``deploy/__init__.py`` eagerly imports the
manager, the event bus, the store and the stub, so ``from backend.models.deploy
import <one constant>`` drags the whole launcher into whatever asked, and nine
consumers defer their imports into function bodies to dodge that
(``contracts/derived.py`` names the cost). Consumers import submodules:

    from backend.models.Drate_infrince.engines import spec_for
    from backend.models.Drate_infrince import flags

``README.md`` beside this file is the layout table and the invariants the
launcher keeps; ``tests/Drate_infrince.py`` is the conformance harness that
checks every engine against them.
"""

from __future__ import annotations

__all__: list[str] = []
