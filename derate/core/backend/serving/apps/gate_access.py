"""Lazy app-only auth ownership, separate from coordinator administrator stores."""
from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from backend.contracts.auth import AuthUnavailable

from .errors import AppError
from .gate_config import GateConfig, GateTarget

log = logging.getLogger(__name__)


class AppGateAccess:
    def __init__(self, config: GateConfig, path: Path) -> None:
        self.config = config
        self.path = path
        self._lock = threading.RLock()
        self._auth = None
        self._sessions = None
        self._closed = False

    @property
    def auth(self):
        from backend.access.auth.app_gate_auth import AppGateAuth

        with self._lock:
            if self._closed:
                raise AuthUnavailable("app authentication is closed")
            if self._auth is None:
                self._auth = AppGateAuth(self.path)
            return self._auth

    @property
    def sessions(self):
        from .gate_sessions import GateSessions

        with self._lock:
            if self._closed:
                raise AuthUnavailable("app authentication is closed")
            if self._sessions is None:
                self._sessions = GateSessions(self.auth)
            return self._sessions

    def require_credentials(self, spec: GateTarget) -> None:
        self.config.require(spec.id, spec.ui_port)
        if not self.path.exists() or not self.auth.has_credentials(spec.id):
            raise AppError(
                "app_gate_unavailable",
                "This software has no app login credentials. Restart the standalone wrapper with valid credentials.",
                409,
            )

    @contextmanager
    def route_change(self, app_id: str | None = None) -> Iterator[None]:
        """Withdraw/replace routes and cancel transports under auth admission.

        Read lazy state under the access lock, then release it before taking
        admission_lock. Never reacquire the access lock while holding admission:
        first-time session construction takes access then admission in that order.
        With no auth yet, retain the access lock so initialization cannot race
        the route change. Callers only mutate their route map inside this scope.
        """
        with self._lock:
            auth = self._auth
            if auth is None:
                yield
                return
        with auth.admission_lock:
            try:
                yield
            finally:
                # Admission serializes publication and all registry membership.
                sessions = self._sessions
                if sessions is not None:
                    if app_id is None:
                        sessions.cancel_all()
                    else:
                        sessions.cancel_app(app_id)

    def sweep_sessions(self) -> None:
        """Sweep initialized transports without opening app authentication."""
        with self._lock:
            sessions = self._sessions
        if sessions is not None:
            sessions.sweep()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            sessions, auth = self._sessions, self._auth
        # Shutdown must not hold the lazy-owner lock while waiting for admission.
        if sessions is not None:
            sessions.close()
        if auth is not None:
            try:
                auth.close()
            except AuthUnavailable:
                # Streams are cancelled and the connection is closed in finally.
                log.error("App auth storage was unavailable during shutdown; protected access is closed.")
