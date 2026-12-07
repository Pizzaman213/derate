"""Revocable app transports; callers own the event loop and expiry timer.

Call ``admit`` in a worker before opening a transport, and ``sweep`` at least
once every five seconds. Cancellation callbacks must be nonblocking: normally
``lambda: loop.call_soon_threadsafe(task.cancel)``. Auth revocations invoke
subscribers under the shared admission lock, so callbacks must never wait for
an event-loop task or another thread. There is no second registry lock to
invert against auth's lock, and no database work on the transport's frame path.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from types import TracebackType

from backend.access.auth.app_gate_auth import AppGateAuth, AppGateSession
from backend.contracts.auth import AuthUnavailable


class GateLease:
    """One admitted transport; release is idempotent and does not log out."""

    __slots__ = ("_registry", "_number", "session")

    def __init__(self, registry: GateSessions, number: int, session: AppGateSession):
        self._registry = registry
        self._number = number
        self.session = session

    def release(self) -> None:
        self._registry._release(self._number)

    def __enter__(self) -> GateLease:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None,
        exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        self.release()


@dataclass(frozen=True)
class _Transport:
    session: AppGateSession
    token: str = field(repr=False)
    cancel: Callable[[], None] = field(repr=False)


def _cancel(transports: list[_Transport]) -> None:
    for transport in transports:
        try:
            transport.cancel()
        except Exception:
            # A closed loop or broken callback must not leave other streams up.
            # Do not log exceptions here: caller closures can contain secrets.
            continue


class GateSessions:
    """In-memory transport membership, serialized with credential revocation."""

    def __init__(self, auth: AppGateAuth):
        self._auth = auth
        self._transports: dict[int, _Transport] = {}
        self._next_number = 0
        self._closed = False
        self._unsubscribe = auth.subscribe_revocations(self._revoked)

    def admit(self, app_id: str, token: str, cancel: Callable[[], None]) -> GateLease | None:
        """Revalidate and register atomically; never trust an earlier precheck.

        Store failures refuse admission and cancel every existing transport,
        because the shared store can no longer establish any session's validity.
        """
        try:
            with self._auth.admission_lock:
                if self._closed:
                    return None
                session = self._auth.session(app_id, token, touch=False)
                if self._closed or session is None:
                    return None
                self._next_number += 1
                number = self._next_number
                self._transports[number] = _Transport(session, token, cancel)
                # Also cover a reentrant revocation in session lookup/registration.
                # A callback may have removed this very entry before returning.
                current = self._auth.session(app_id, token, touch=False)
                if (
                    current is None
                    or (current.identity, current.generation, current.session_id)
                    != (session.identity, session.generation, session.session_id)
                ):
                    _cancel(self._take(app_id, session.session_id))
                    return None
                if number not in self._transports:
                    return None
                return GateLease(self, number, current)
        except Exception as exc:
            self.cancel_all()
            if isinstance(exc, AuthUnavailable):
                raise
            raise AuthUnavailable("app session admission could not read auth storage") from exc

    def _release(self, number: int) -> None:
        with self._auth.admission_lock:
            self._transports.pop(number, None)

    def _take(self, app_id: str | None = None, session_id: str | None = None) -> list[_Transport]:
        """Detach first, then cancel; every caller holds admission_lock."""
        numbers = [
            number for number, transport in self._transports.items()
            if (app_id is None or transport.session.app_id == app_id)
            and (session_id is None or transport.session.session_id == session_id)
        ]
        return [self._transports.pop(number) for number in numbers]

    def _revoked(self, app_id: str, session_id: str | None) -> None:
        with self._auth.admission_lock:
            transports = self._take(app_id, session_id)
        _cancel(transports)

    def cancel_app(self, app_id: str) -> None:
        """Close obsolete/stopped upstreams without changing their sessions."""
        with self._auth.admission_lock:
            transports = self._take(app_id)
        _cancel(transports)

    def cancel_all(self) -> None:
        with self._auth.admission_lock:
            transports = self._take()
        _cancel(transports)

    def sweep(self) -> None:
        """Check a finite invocation snapshot, once per distinct session.

        New admissions cannot extend this sweep. Reading without touching never
        extends idle expiry. Any storage failure closes all access, not merely
        the session whose lookup happened to encounter the failure.
        """
        with self._auth.admission_lock:
            snapshot = {
                (transport.session.app_id, transport.session.session_id): transport
                for transport in self._transports.values()
            }
        try:
            for (app_id, session_id), transport in snapshot.items():
                with self._auth.admission_lock:
                    session = self._auth.session(app_id, transport.token, touch=False)
                    if session is None or (
                        session.identity, session.generation, session.session_id
                    ) != (
                        transport.session.identity, transport.session.generation, session_id
                    ):
                        revoked = self._take(app_id, session_id)
                    else:
                        revoked = []
                _cancel(revoked)
        except Exception:
            self.cancel_all()

    def close(self) -> None:
        with self._auth.admission_lock:
            if self._closed:
                return
            self._closed = True
            self._unsubscribe()
            transports = self._take()
        _cancel(transports)
