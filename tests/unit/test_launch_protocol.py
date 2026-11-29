"""``launch/protocol.py`` names what the manager calls on a launcher.

It describes ``SparkrunAdapter``, so the adapter has to satisfy it: a method
renamed on one side and not the other is exactly the drift a second launcher
would inherit. ``runtime_checkable`` checks presence of the methods, not their
signatures, which is all a structural check can honestly claim.
"""

from __future__ import annotations

import inspect

from control_plane.deploy.sparkrun import LogStream, SparkrunAdapter
from control_plane.launch.protocol import LauncherAdapter, LogFollower


def test_the_sparkrun_adapter_satisfies_the_launcher_protocol():
    assert isinstance(SparkrunAdapter(), LauncherAdapter)


#: Declared with ``*args, **kwargs`` on purpose: their real signatures carry
#: about twenty options that move with the planner. See protocol.py.
_LOOSE = {"launch", "recipe_for", "render_command"}


def test_every_precise_protocol_method_matches_the_adapter_parameter_for_parameter():
    """Name, kind (positional vs keyword-only) and default must all agree: a
    flipped ``timeout`` default or a keyword that became positional is drift a
    second launcher would inherit."""
    checked = 0
    for name, declared in inspect.getmembers(LauncherAdapter, inspect.isfunction):
        if name.startswith("_") or name in _LOOSE:
            continue
        want = inspect.signature(declared).parameters
        have = inspect.signature(getattr(SparkrunAdapter, name)).parameters
        for pname, wp in want.items():
            if pname == "self":
                continue
            assert pname in have, "%s: adapter has no %r" % (name, pname)
            hp = have[pname]
            assert (hp.kind, hp.default) == (wp.kind, wp.default), (
                "%s(%s): protocol says %s default=%r, adapter says %s default=%r"
                % (name, pname, wp.kind.name, wp.default, hp.kind.name, hp.default)
            )
        checked += 1
    assert checked >= 8  # guards against the loop silently matching nothing


def test_the_loose_methods_exist_on_the_adapter():
    for name in sorted(_LOOSE):
        assert callable(getattr(SparkrunAdapter, name, None)), name


def test_log_follower_alive_is_a_property_like_the_real_stream():
    """``runtime_checkable`` only checks the name exists, so a method here would
    pass isinstance and still break ``not stream.alive`` in the manager."""
    assert isinstance(LogStream.alive, property)
    assert isinstance(LogFollower.alive, property)


def test_base_port_is_an_int_attribute_not_a_method():
    assert isinstance(SparkrunAdapter().base_port, int)


def test_the_protocol_covers_every_adapter_call_the_deploy_package_makes():
    """The other direction from the tests above. Those prove the adapter is a
    superset of the protocol; this proves the protocol is a superset of what
    ``deploy/`` actually calls, so a native launcher that satisfies it cannot
    hit an ``AttributeError`` in the manager's preview or port-allocation path.
    """
    import re
    from pathlib import Path

    deploy = Path(__file__).resolve().parents[2] / "control_plane" / "deploy"
    used: dict[str, str] = {}
    for path in sorted(deploy.glob("*.py")):
        if path.name == "sparkrun.py":
            continue  # the implementation itself
        for name in re.findall(r"\b_?adapter\.([A-Za-z_]\w*)", path.read_text()):
            used.setdefault(name, path.name)
        # getattr(self.adapter, "preflight", None) style optional calls
        for name in re.findall(r"getattr\(\s*(?:self\.)?_?adapter\s*,\s*[\"'](\w+)[\"']", path.read_text()):
            used.setdefault(name, path.name)
    declared = {n for n in dir(LauncherAdapter) if not n.startswith("_")}
    declared |= set(getattr(LauncherAdapter, "__annotations__", {}))
    missing = {n: f for n, f in used.items() if n not in declared}
    assert not missing, (
        "deploy/ calls these adapter members and launch/protocol.py does not "
        "declare them: %s" % missing
    )
    assert {"launch", "stop", "base_port"} <= set(used), used  # the scan found something
