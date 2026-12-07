"""App-only generated credentials and revocable opaque sessions.

All methods are synchronous: callers must use a worker thread, never hash on
an event loop. Construction is lazy at the protected-app integration boundary.
Revocations commit under admission_lock, then notify stream registries before
releasing it. Argon2 never holds that lock or a SQLite transaction.
"""
from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from backend.contracts.auth import (
    LOGIN_LOCK_WINDOW_S, LOGIN_PASSWORD_MAX_LEN, PASSWORD_MIN_LEN,
    SESSION_IDLE_S, SESSION_MAX_S, AuthUnavailable, InvalidCredentials, LoginLocked,
)
from backend.core.paths import data_dir

from .app_gate_policy import attempt_policy
from .app_gate_store import AppGateStore
from .auth_primitives import TOUCH_INTERVAL_S, USERNAME_MAX_LEN, hash_cookie, valid_username
from .password_work import VerifySlots

log = logging.getLogger(__name__)
Revocation = Callable[[str, str | None], None]
_password_slots = VerifySlots()


@dataclass(frozen=True)
class AppGateSession:
    app_id: str
    identity: str
    generation: int
    session_id: str
    username: str
    created_at: float
    last_seen_at: float
    expires_at: float
    csrf: str


def _session(row: sqlite3.Row) -> AppGateSession:
    return AppGateSession(
        app_id=row["app_id"], identity=row["identity"], generation=row["generation"],
        session_id=row["sid_hash"], username=row["username"], created_at=row["created_at"],
        last_seen_at=row["last_seen_at"], expires_at=row["expires_at"], csrf=row["csrf"],
    )


def _bounded_text(value: object, maximum: int) -> bool:
    if not isinstance(value, str) or not value or len(value) > maximum:
        return False
    try:
        value.encode("utf-8")
        return True
    except UnicodeError:
        return False


class AppGateAuth:
    def __init__(
        self, path: Path | None = None, *, clock: Callable[[], float] = time.time,
        hasher: PasswordHasher | None = None,
    ) -> None:
        self.admission_lock = threading.RLock()
        self._store = AppGateStore(path if path is not None else data_dir() / "app-auth.sqlite")
        self._clock = clock
        self._ph = hasher if hasher is not None else PasswordHasher(type=Type.ID)
        self._callbacks: list[Revocation] = []
        self._closed = False
        try:
            with _password_slots.hold():
                self._dummy_hash = self._ph.hash(secrets.token_urlsafe(32))
        except BaseException:
            self._store.close()
            raise

    def subscribe_revocations(self, callback: Revocation) -> Callable[[], None]:
        with self.admission_lock:
            self._callbacks.append(callback)

        def unsubscribe() -> None:
            with self.admission_lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)
        return unsubscribe

    def _notify(self, revoked: list[tuple[str, str | None]]) -> None:
        """Caller holds admission_lock; a subscriber failure cannot skip the rest."""
        failed = False
        for app_id, session_id in revoked:
            for callback in tuple(self._callbacks):
                try:
                    callback(app_id, session_id)
                except Exception:
                    failed = True
                    log.exception("app session cancellation callback failed")
        if failed:
            raise AuthUnavailable("app session cancellation failed; protected access is unavailable")

    def _prune(self, conn: sqlite3.Connection, now: float) -> list[tuple[str, str | None]]:
        conn.execute("DELETE FROM login_attempts WHERE ts<=?", (now - LOGIN_LOCK_WINDOW_S,))
        rows = conn.execute(
            "DELETE FROM sessions WHERE expires_at<=? OR last_seen_at<=? RETURNING app_id, sid_hash",
            (now, now - SESSION_IDLE_S),
        ).fetchall()
        return [(row["app_id"], row["sid_hash"]) for row in rows]

    def set_password(self, app_id: str, username: str, password: str) -> None:
        if not _bounded_text(app_id, USERNAME_MAX_LEN):
            raise ValueError("app id must be a bounded nonempty string")
        if not _bounded_text(username, USERNAME_MAX_LEN):
            raise ValueError("username must be a bounded nonempty string")
        username = valid_username(username)
        if not _bounded_text(password, LOGIN_PASSWORD_MAX_LEN) or len(password) < PASSWORD_MIN_LEN:
            raise ValueError(f"password must be {PASSWORD_MIN_LEN} to {LOGIN_PASSWORD_MAX_LEN} characters")
        with _password_slots.hold():
            password_hash = self._ph.hash(password)
        now = self._clock()
        with self.admission_lock:
            with self._store.db(write=True) as conn:
                row = conn.execute("SELECT identity FROM credentials WHERE app_id=?", (app_id,)).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO credentials VALUES(?, ?, 1, ?, ?, ?)",
                        (app_id, secrets.token_hex(32), username, password_hash, now),
                    )
                else:
                    conn.execute(
                        "UPDATE credentials SET username=?, password_hash=?, generation=generation+1"
                        " WHERE app_id=?", (username, password_hash, app_id),
                    )
                conn.execute("DELETE FROM sessions WHERE app_id=?", (app_id,))
            self._notify([(app_id, None)])

    def has_credentials(self, app_id: str) -> bool:
        with self.admission_lock, self._store.db() as conn:
            return conn.execute("SELECT 1 FROM credentials WHERE app_id=?", (app_id,)).fetchone() is not None

    def _verify(self, stored: str | None, password: str) -> bool:
        try:
            return self._ph.verify(stored if stored is not None else self._dummy_hash, password)
        except VerifyMismatchError:
            return False
        except (InvalidHashError, VerificationError) as exc:
            raise AuthUnavailable("app auth password hash could not be verified") from exc

    def _reserve(
        self, app_id: str, username: str, ip: str,
    ) -> tuple[sqlite3.Row | None, int, float]:
        now = self._clock()
        with self.admission_lock:
            with self._store.db(write=True) as conn:
                revoked = self._prune(conn, now)
                row = conn.execute(
                    "SELECT * FROM credentials WHERE app_id=? AND username=?", (app_id, username),
                ).fetchone()
                remaining, delay = attempt_policy(conn, app_id, username.casefold(), ip, now)
                attempt = 0
                if remaining <= 0:
                    attempt = conn.execute(
                        "INSERT INTO login_attempts(app_id, username, ip, ts, ok) VALUES(?, ?, ?, ?, 0)",
                        (app_id, username.casefold(), ip, now),
                    ).lastrowid
            self._notify(revoked)
        if remaining > 0:
            raise LoginLocked(remaining)
        return row, attempt, delay

    def login(
        self, app_id: str, username: str, password: str, client_ip: str | None,
    ) -> tuple[AppGateSession, str]:
        # Only socket-peer IPs belong here. Forwarding headers are not an input.
        ip = client_ip or "-"
        with _password_slots.hold(ip):
            if not (
                _bounded_text(app_id, USERNAME_MAX_LEN)
                and _bounded_text(username, USERNAME_MAX_LEN)
                and _bounded_text(password, LOGIN_PASSWORD_MAX_LEN)
                and username.strip()
            ):
                self._verify(None, "")
                raise InvalidCredentials()
            name = username.strip()
            row, attempt, delay = self._reserve(app_id, name, ip)
            if delay:
                time.sleep(delay)
            stored = row["password_hash"] if row is not None else None
            verified = self._verify(stored, password)
            if not verified or row is None:
                raise InvalidCredentials()
            rehash = self._ph.hash(password) if self._ph.check_needs_rehash(stored) else None
            return self._issue(app_id, row, attempt, rehash)

    def _issue(
        self, app_id: str, snapshot: sqlite3.Row, attempt: int, rehash: str | None,
    ) -> tuple[AppGateSession, str]:
        now = self._clock()
        token = secrets.token_urlsafe(32)
        session = AppGateSession(
            app_id=app_id, identity=snapshot["identity"], generation=snapshot["generation"],
            session_id=hash_cookie(token), username=snapshot["username"], created_at=now,
            last_seen_at=now, expires_at=now + SESSION_MAX_S, csrf=secrets.token_urlsafe(32),
        )
        with self.admission_lock, self._store.db(write=True) as conn:
            current = conn.execute(
                "SELECT identity, generation, password_hash FROM credentials WHERE app_id=?", (app_id,),
            ).fetchone()
            keys = ("identity", "generation", "password_hash")
            if current is None or any(current[key] != snapshot[key] for key in keys):
                raise InvalidCredentials()
            if rehash is not None:
                changed = conn.execute(
                    "UPDATE credentials SET password_hash=? WHERE app_id=? AND identity=?"
                    " AND generation=? AND password_hash=?",
                    (rehash, app_id, snapshot["identity"], snapshot["generation"], snapshot["password_hash"]),
                )
                if changed.rowcount != 1:
                    raise InvalidCredentials()
            conn.execute("UPDATE login_attempts SET ok=1 WHERE id=?", (attempt,))
            conn.execute(
                "INSERT INTO sessions VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session.session_id, app_id, session.identity, session.generation, session.username,
                 now, now, session.expires_at, session.csrf),
            )
        return session, token

    def session(self, app_id: str, token: str, *, touch: bool = True) -> AppGateSession | None:
        if not _bounded_text(token, LOGIN_PASSWORD_MAX_LEN):
            return None
        sid = hash_cookie(token)
        now = self._clock()
        revoked = []
        result = None
        with self.admission_lock:
            with self._store.db(write=True) as conn:
                row = conn.execute(
                    "SELECT s.*, c.identity AS current_identity, c.generation AS current_generation"
                    " FROM sessions s LEFT JOIN credentials c ON c.app_id=s.app_id"
                    " WHERE s.app_id=? AND s.sid_hash=?", (app_id, sid),
                ).fetchone()
                if row is not None:
                    if (now >= row["expires_at"] or now - row["last_seen_at"] >= SESSION_IDLE_S
                            or row["identity"] != row["current_identity"]
                            or row["generation"] != row["current_generation"]):
                        conn.execute("DELETE FROM sessions WHERE app_id=? AND sid_hash=?", (app_id, sid))
                        revoked.append((app_id, sid))
                    else:
                        if touch and now - row["last_seen_at"] >= TOUCH_INTERVAL_S:
                            conn.execute("UPDATE sessions SET last_seen_at=? WHERE sid_hash=?", (now, sid))
                            row = conn.execute("SELECT * FROM sessions WHERE sid_hash=?", (sid,)).fetchone()
                        result = _session(row)
            self._notify(revoked)
        return result

    def logout(self, app_id: str, token: str) -> None:
        if not _bounded_text(token, LOGIN_PASSWORD_MAX_LEN):
            return
        sid = hash_cookie(token)
        with self.admission_lock:
            with self._store.db(write=True) as conn:
                conn.execute("DELETE FROM sessions WHERE app_id=? AND sid_hash=?", (app_id, sid))
            # Notify even if already absent: no registry may admit an old snapshot.
            self._notify([(app_id, sid)])

    def remove_app(self, app_id: str) -> None:
        with self.admission_lock:
            with self._store.db(write=True) as conn:
                conn.execute("DELETE FROM sessions WHERE app_id=?", (app_id,))
                conn.execute("DELETE FROM credentials WHERE app_id=?", (app_id,))
                conn.execute("DELETE FROM login_attempts WHERE app_id=?", (app_id,))
            self._notify([(app_id, None)])

    def close(self) -> None:
        with self.admission_lock:
            if self._closed:
                return
            try:
                with self._store.db() as conn:
                    apps = conn.execute("SELECT app_id FROM credentials").fetchall()
                self._notify([(row["app_id"], None) for row in apps])
            finally:
                self._store.close()
                self._closed = True
