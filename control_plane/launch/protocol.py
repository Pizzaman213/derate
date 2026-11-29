"""The seam between the deployment manager and whatever starts containers.

Today the only implementation is ``deploy/sparkrun.py::SparkrunAdapter``, which
``DeploymentManager`` constructs directly. This describes that adapter's public
surface -- the calls the manager makes on it (``launch``, ``stop``,
``is_running``, ``logs``, ``log_snapshot``, ``recipe_for``, ``render_command``,
``base_port``, ``require``) and the few it reaches for optionally -- so a second
implementation (the native launcher) has something to be checked against. It
describes the existing adapter; it does not change it.

Standard library only, for the import rule in ``README.md``. Types that live in
``deploy`` or ``contracts`` appear as ``Any`` for that reason, not because they
are unknown.

``launch``, ``recipe_for`` and ``render_command`` are declared loosely on
purpose: the adapter's signature carries
about twenty keyword options that move with the planner, and restating them
here would be a second copy to keep in step. The tri-state ``is_running`` is
the part that must not be lost: ``None`` means "could not be asked", which is
absence of evidence and never "not running".
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LogFollower(Protocol):
    """A live log subscription. ``stream_logs`` returns one, or ``None``.

    ``alive`` is a PROPERTY, as on ``deploy/sparkrun.py::LogStream``: the
    manager reads ``stream.alive`` without calling it. Declared as a method, a
    second implementation would hand back a bound method -- always truthy -- and
    ``not stream.alive`` would never fire.
    """

    @property
    def alive(self) -> bool: ...

    def close(self) -> None: ...


@runtime_checkable
class LauncherAdapter(Protocol):
    #: The first port a launch tries. An attribute, not a method: the manager
    #: reads ``adapter.base_port``.
    base_port: int

    def available(self) -> bool: ...

    def require(self) -> None: ...

    def preflight(self) -> None: ...

    def version(self) -> str | None: ...

    def hosts_for(self, node_ids: Sequence[str]) -> list[str]: ...

    def launch(self, *args: Any, **kwargs: Any) -> Any: ...

    def recipe_for(self, *args: Any, **kwargs: Any) -> Any: ...

    def render_command(self, *args: Any, **kwargs: Any) -> Any: ...

    def stop(
        self, cluster_id: str, *, hosts: Sequence[str] | None = None
    ) -> tuple[bool, str]: ...

    def check_job(
        self,
        cluster_id: str,
        *,
        hosts: Sequence[str] | None = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]: ...

    def is_running(
        self,
        cluster_id: str,
        *,
        hosts: Sequence[str] | None = None,
        timeout: float = 60.0,
    ) -> bool | None: ...

    def logs(
        self,
        cluster_id: str,
        *,
        hosts: Sequence[str] | None = None,
        tail: int = 200,
        timeout: float = 30.0,
    ) -> str: ...

    def log_snapshot(
        self,
        cluster_id: str,
        *,
        hosts: Sequence[str] | None = None,
        tail: int = 200,
        timeout: float = 10.0,
    ) -> str: ...

    def stream_logs(
        self,
        cluster_id: str,
        *,
        hosts: Sequence[str] | None = None,
        tail: int = 60,
        on_line: Callable[[str], None],
    ) -> LogFollower | None: ...
