"""Starting an engine, and checking that it came up.

Deliberately empty of imports. ``control_plane.launch.engines`` is imported by
the fit gate's callers and by tests that must not drag the launcher in, and
importing a submodule runs this file first -- so anything heavy here would
defeat ``tests/unit/test_engine_registry.py``. See ``README.md``.
"""
