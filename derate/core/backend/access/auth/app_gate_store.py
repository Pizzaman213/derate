"""Private, fail-closed SQLite storage for app identities, never admin accounts."""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from backend.contracts.auth import AuthUnavailable
from backend.core.fsutil import private_sqlite

SCHEMA_VERSION = 1
_SCHEMA = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE credentials (app_id TEXT PRIMARY KEY, identity TEXT NOT NULL,"
    " generation INTEGER NOT NULL CHECK(generation>0), username TEXT NOT NULL,"
    " password_hash TEXT NOT NULL, created_at REAL NOT NULL)",
    "CREATE TABLE sessions (sid_hash TEXT PRIMARY KEY, app_id TEXT NOT NULL"
    " REFERENCES credentials(app_id) ON DELETE CASCADE, identity TEXT NOT NULL,"
    " generation INTEGER NOT NULL, username TEXT NOT NULL, created_at REAL NOT NULL,"
    " last_seen_at REAL NOT NULL, expires_at REAL NOT NULL, csrf TEXT NOT NULL)",
    "CREATE INDEX sessions_app ON sessions(app_id)",
    "CREATE INDEX sessions_expiry ON sessions(expires_at, last_seen_at)",
    "CREATE TABLE login_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " app_id TEXT NOT NULL, username TEXT NOT NULL, ip TEXT NOT NULL,"
    " ts REAL NOT NULL, ok INTEGER NOT NULL CHECK(ok IN (0,1)))",
    "CREATE INDEX attempts_pair ON login_attempts(app_id, username, ip, ts)",
    "CREATE INDEX attempts_ip ON login_attempts(ip, ts)",
    "CREATE INDEX attempts_expiry ON login_attempts(ts)",
)
_COLUMNS = {
    "meta": ("key", "value"),
    "credentials": ("app_id", "identity", "generation", "username", "password_hash", "created_at"),
    "sessions": ("sid_hash", "app_id", "identity", "generation", "username", "created_at",
                 "last_seen_at", "expires_at", "csrf"),
    "login_attempts": ("id", "app_id", "username", "ip", "ts", "ok"),
}


def _initialize(conn: sqlite3.Connection, *, fresh: bool) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        if not tables and fresh:
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute("INSERT INTO meta VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
        else:
            if tables != set(_COLUMNS):
                raise AuthUnavailable("app auth store has an unrecognized or incomplete schema")
            version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if version is None or version[0] != str(SCHEMA_VERSION):
                value = version[0] if version else "missing"
                raise AuthUnavailable(f"app auth store is schema v{value}; refusing to reset it")
            for table, expected in _COLUMNS.items():
                columns = tuple(r[1] for r in conn.execute(f"PRAGMA table_info({table})"))
                if columns != expected:
                    raise AuthUnavailable(f"app auth store has an invalid {table} schema")
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise AuthUnavailable("app auth store failed its integrity check")
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise AuthUnavailable("app auth store has invalid session references")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


class AppGateStore:
    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._closed = False
        conn = None
        try:
            fresh = not path.exists()
            if not fresh and path.is_file() and path.stat().st_size == 0:
                raise AuthUnavailable("app auth store is empty; refusing to initialize over existing state")
            if not private_sqlite(path):
                raise AuthUnavailable("app auth storage cannot enforce private file permissions")
            conn = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
            conn.execute("PRAGMA foreign_keys=ON")
            _initialize(conn, fresh=fresh)
            if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                raise AuthUnavailable("app auth storage requires SQLite WAL mode")
            conn.execute("PRAGMA synchronous=FULL")
            conn.row_factory = sqlite3.Row
        except (OSError, sqlite3.Error, AuthUnavailable) as exc:
            if conn is not None:
                conn.close()
            raise AuthUnavailable(f"app auth store at {path} could not be opened: {exc}") from exc
        self._conn = conn

    @contextmanager
    def db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                if self._closed:
                    raise AuthUnavailable("app auth store is closed")
                if write:
                    self._conn.execute("BEGIN IMMEDIATE")
                try:
                    yield self._conn
                    if write:
                        self._conn.execute("COMMIT")
                except BaseException:
                    if write and self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise
            except sqlite3.Error as exc:
                raise AuthUnavailable(f"app auth store failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
                self._closed = True
            except sqlite3.Error as exc:
                raise AuthUnavailable(f"app auth store could not close: {exc}") from exc
