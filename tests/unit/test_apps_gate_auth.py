"""App credential persistence, isolation and races against real SQLite/Argon2id."""
from __future__ import annotations

import dataclasses
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from argon2 import PasswordHasher, Type

from backend.access.auth.app_gate_auth import AppGateAuth
from backend.access.auth.auth_primitives import USERNAME_MAX_LEN, hash_cookie
from backend.access.auth.login_policy import capped_backoff
from backend.contracts.auth import (
    LOGIN_DELAY_MAX_S, LOGIN_INFLIGHT_PER_IP, LOGIN_LOCK_BASE_S, LOGIN_LOCK_MAX_S,
    LOGIN_LOCK_THRESHOLD, LOGIN_LOCK_WINDOW_S, LOGIN_PASSWORD_MAX_LEN, PASSWORD_MIN_LEN,
    SESSION_IDLE_S, SESSION_MAX_S, VERIFY_INFLIGHT_MAX,
    AuthUnavailable, InvalidCredentials, LoginLocked,
)

PW = "generated-browser-password-xx"
NEW_PW = "different-browser-password-yy"
IP = "192.0.2.10"


class ObservedArgon2:
    """Real Argon2 with a deterministic verification barrier, never a fake match."""

    def __init__(self, *, time_cost=1):
        self.real = PasswordHasher(time_cost=time_cost, memory_cost=32, parallelism=1, type=Type.ID)
        self.condition = threading.Condition()
        self.release = threading.Event()
        self.release.set()
        self.started = 0
        self.active = 0
        self.peak = 0
        self.inputs = []

    def hash(self, password):
        return self.real.hash(password)

    def check_needs_rehash(self, value):
        return self.real.check_needs_rehash(value)

    def verify(self, value, password):
        with self.condition:
            self.started += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.inputs.append((value, password))
            self.condition.notify_all()
        try:
            assert self.release.wait(10), "test did not release Argon2 barrier"
            return self.real.verify(value, password)
        finally:
            with self.condition:
                self.active -= 1

    def wait_started(self, total):
        with self.condition:
            assert self.condition.wait_for(lambda: self.started >= total, 10)


@pytest.fixture
def auth_env(tmp_path):
    now = [1_800_000_000.0]
    hasher = ObservedArgon2()
    auth = AppGateAuth(tmp_path / "app-auth.sqlite", clock=lambda: now[0], hasher=hasher)
    try:
        yield auth, now, hasher
    finally:
        hasher.release.set()
        auth.close()


def _login(auth, *, app="cadam", password=PW, username="derate", ip=IP):
    return auth.login(app, username, password, ip)


def _failure(auth, *, app="cadam", username="derate", ip=IP):
    with pytest.raises(InvalidCredentials, match="invalid username or password"):
        _login(auth, app=app, username=username, password="wrong-password-zz", ip=ip)


def test_private_durable_hashes_and_app_only_sessions(auth_env, tmp_path):
    auth, now, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    auth.set_password("bench", "derate", PW)
    session, token = _login(auth)
    assert session.session_id == hash_cookie(token)
    assert len(session.session_id) == 64
    assert session.csrf and session.csrf != token
    assert session.app_id == "cadam"
    assert auth.session("bench", token) is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        session.generation = 999
    path = tmp_path / "app-auth.sqlite"
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        stored = conn.execute("SELECT password_hash FROM credentials WHERE app_id='cadam'").fetchone()[0]
        assert stored.startswith("$argon2id$")
        assert hasher.real.verify(stored, PW)
        assert conn.execute("SELECT sid_hash FROM sessions").fetchone()[0] == session.session_id
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='admins'").fetchall()
    for file in tmp_path.iterdir():
        assert file.stat().st_mode & 0o777 == 0o600
        assert PW.encode() not in file.read_bytes()
        assert token.encode() not in file.read_bytes()
    auth.close()
    reopened = AppGateAuth(path, clock=lambda: now[0], hasher=hasher)
    try:
        assert reopened.has_credentials("cadam")
        assert reopened.session("cadam", token, touch=False) == session
        assert _login(reopened)[0].identity == session.identity
    finally:
        reopened.close()


def test_password_reset_logout_remove_and_reinstall_revoke(auth_env):
    auth, _, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    first, token = _login(auth)
    auth.set_password("cadam", "derate", NEW_PW)
    assert auth.session("cadam", token) is None
    with pytest.raises(InvalidCredentials):
        _login(auth, password=PW)
    second, token2 = _login(auth, password=NEW_PW)
    assert second.identity == first.identity
    assert second.generation == first.generation + 1
    auth.logout("bench", token2)
    assert auth.session("cadam", token2) == second
    auth.logout("cadam", token2)
    assert auth.session("cadam", token2) is None
    _, token3 = _login(auth, password=NEW_PW)
    auth.remove_app("cadam")
    assert not auth.has_credentials("cadam")
    assert auth.session("cadam", token3) is None
    auth.set_password("cadam", "derate", PW)
    third, _ = _login(auth)
    assert third.identity != first.identity
    assert third.generation == 1
    assert auth.session("cadam", token) is None
    assert auth.session("cadam", token3) is None


@pytest.mark.parametrize("touch", [False, True])
def test_idle_expiry_and_non_touching_registry_checks(auth_env, touch):
    auth, now, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    original, token = _login(auth)
    now[0] += SESSION_IDLE_S - 1
    checked = auth.session("cadam", token, touch=touch)
    assert checked is not None
    assert checked.last_seen_at == (now[0] if touch else original.last_seen_at)
    now[0] += 1
    assert (auth.session("cadam", token, touch=False) is not None) is touch


def test_absolute_expiry_survives_regular_activity(auth_env):
    auth, now, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    initial, token = _login(auth)
    while now[0] + SESSION_IDLE_S / 2 < initial.expires_at:
        now[0] += SESSION_IDLE_S / 2
        assert auth.session("cadam", token) is not None
    now[0] = initial.expires_at
    assert auth.session("cadam", token) is None


def test_revocations_are_committed_and_notified_under_admission_lock(auth_env, tmp_path):
    auth, now, _ = auth_env
    observed = []

    def callback(app, sid):
        assert auth.admission_lock._is_owned()
        with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
            query = "SELECT COUNT(*) FROM sessions WHERE app_id=?"
            args = (app,)
            if sid is not None:
                query += " AND sid_hash=?"
                args += (sid,)
            assert conn.execute(query, args).fetchone()[0] == 0
        observed.append((app, sid))

    unsubscribe = auth.subscribe_revocations(callback)
    auth.set_password("cadam", "derate", PW)
    assert observed.pop() == ("cadam", None)
    one, token = _login(auth)
    auth.logout("cadam", token)
    assert observed.pop() == ("cadam", one.session_id)
    two, token = _login(auth)
    now[0] += SESSION_IDLE_S
    assert auth.session("cadam", token, touch=False) is None
    assert observed.pop() == ("cadam", two.session_id)
    auth.set_password("cadam", "derate", NEW_PW)
    assert observed.pop() == ("cadam", None)
    auth.remove_app("cadam")
    assert observed.pop() == ("cadam", None)
    unsubscribe()
    unsubscribe()
    auth.set_password("cadam", "derate", PW)
    assert observed == []


@pytest.mark.parametrize("action", ["reset", "remove", "reinstall"])
def test_verify_cannot_issue_from_pre_revocation_snapshot(auth_env, action):
    auth, _, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    before, _ = _login(auth)
    hasher.release.clear()
    started = hasher.started
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_login, auth)
        hasher.wait_started(started + 1)
        try:
            if action == "reset":
                auth.set_password("cadam", "derate", NEW_PW)
            else:
                auth.remove_app("cadam")
                if action == "reinstall":
                    auth.set_password("cadam", "derate", PW)
        finally:
            hasher.release.set()
        with pytest.raises(InvalidCredentials):
            future.result(timeout=10)
    if action != "remove":
        after, _ = _login(auth, password=NEW_PW if action == "reset" else PW)
        assert after.identity == before.identity if action == "reset" else after.identity != before.identity


def test_rehash_is_conditional_and_does_not_overwrite_reset(auth_env, tmp_path):
    auth, now, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    auth.close()
    stronger = ObservedArgon2(time_cost=2)
    auth = AppGateAuth(tmp_path / "app-auth.sqlite", clock=lambda: now[0], hasher=stronger)
    try:
        stronger.release.clear()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(_login, auth)
            stronger.wait_started(1)
            try:
                auth.set_password("cadam", "derate", NEW_PW)
            finally:
                stronger.release.set()
            with pytest.raises(InvalidCredentials):
                pending.result(timeout=10)
        with pytest.raises(InvalidCredentials):
            _login(auth, password=PW)
        assert _login(auth, password=NEW_PW)[0].generation == 2
    finally:
        stronger.release.set()
        auth.close()


def test_successful_rehash_preserves_identity_and_generation(auth_env, tmp_path):
    auth, now, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    initial, token = _login(auth)
    auth.close()
    stronger = ObservedArgon2(time_cost=2)
    reopened = AppGateAuth(tmp_path / "app-auth.sqlite", clock=lambda: now[0], hasher=stronger)
    try:
        current, _ = _login(reopened)
        assert (current.identity, current.generation) == (initial.identity, initial.generation)
        assert reopened.session("cadam", token) == initial
        with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
            value = conn.execute("SELECT password_hash FROM credentials").fetchone()[0]
        assert not stronger.real.check_needs_rehash(value)
    finally:
        reopened.close()


def test_wrong_unknown_and_bounded_invalid_inputs_do_one_real_dummy_verify(auth_env, tmp_path):
    auth, _, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    _failure(auth, username="someone-else")
    unknown_hash = hasher.inputs[-1][0]
    _failure(auth, app="absent")
    assert hasher.inputs[-1][0] == unknown_hash
    _failure(auth)
    assert hasher.inputs[-1][0] != unknown_hash
    for username, password in [
        ("", PW), ("x" * (USERNAME_MAX_LEN + 1), PW), ("\ud800", PW),
        ("derate", "x" * (LOGIN_PASSWORD_MAX_LEN + 1)), ("derate", None),
    ]:
        previous = hasher.started
        with pytest.raises(InvalidCredentials, match="invalid username or password"):
            auth.login("cadam", username, password, IP)
        assert hasher.started == previous + 1
        assert hasher.inputs[-1][0] == unknown_hash
        assert len(hasher.inputs[-1][1]) <= LOGIN_PASSWORD_MAX_LEN
    with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 3


@pytest.mark.parametrize("password", ["x" * (PASSWORD_MIN_LEN - 1), "x" * (LOGIN_PASSWORD_MAX_LEN + 1), "\ud800"])
def test_set_password_validates_before_persisting(auth_env, password):
    auth, _, _ = auth_env
    with pytest.raises(ValueError):
        auth.set_password("cadam", "derate", password)
    assert not auth.has_credentials("cadam")


def test_pair_lock_backoff_is_app_scoped_and_does_not_extend(auth_env, monkeypatch):
    auth, now, hasher = auth_env
    sleeps = []
    monkeypatch.setattr("backend.access.auth.app_gate_auth.time.sleep", sleeps.append)
    auth.set_password("cadam", "derate", PW)
    auth.set_password("bench", "derate", PW)
    for _ in range(LOGIN_LOCK_THRESHOLD):
        _failure(auth)
    started = hasher.started
    with pytest.raises(LoginLocked) as locked:
        _login(auth)
    assert locked.value.retry_after_s == LOGIN_LOCK_BASE_S
    assert hasher.started == started
    assert _login(auth, app="bench")[0].app_id == "bench"
    assert sleeps == [1.0]  # IP delay spans apps, pair refusal does not.
    now[0] += LOGIN_LOCK_BASE_S - 1
    with pytest.raises(LoginLocked) as locked:
        _login(auth)
    assert locked.value.retry_after_s == 1
    now[0] += 2
    _failure(auth)
    with pytest.raises(LoginLocked) as locked:
        _login(auth)
    assert locked.value.retry_after_s == 2 * LOGIN_LOCK_BASE_S
    now[0] += LOGIN_LOCK_WINDOW_S + 1
    assert _login(auth)[0].app_id == "cadam"


def test_failure_reservation_precedes_argon2_under_concurrency(auth_env):
    auth, _, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    for _ in range(LOGIN_LOCK_THRESHOLD - 1):
        _failure(auth)
    hasher.release.clear()
    started = hasher.started
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_login, auth, password="wrong-password-zz")
        hasher.wait_started(started + 1)
        try:
            with pytest.raises(LoginLocked):
                _login(auth)
            assert hasher.started == started + 1
        finally:
            hasher.release.set()
        with pytest.raises(InvalidCredentials):
            pending.result(timeout=10)


@pytest.mark.parametrize("scope", ["ip", "global"])
def test_hash_admission_is_bounded_across_apps_and_auth_instances(auth_env, tmp_path, scope):
    first, now, hasher = auth_env
    other = AppGateAuth(tmp_path / "other.sqlite", clock=lambda: now[0], hasher=hasher)
    for auth in (first, other):
        auth.set_password("cadam", "derate", PW)
        auth.set_password("bench", "derate", PW)
    limit = LOGIN_INFLIGHT_PER_IP if scope == "ip" else VERIFY_INFLIGHT_MAX
    hasher.release.clear()
    try:
        with ThreadPoolExecutor(max_workers=limit) as pool:
            pending = [
                pool.submit(_login, (first, other)[i % 2], app=("cadam", "bench")[i % 2],
                            ip=IP if scope == "ip" else f"192.0.2.{i + 1}")
                for i in range(limit)
            ]
            hasher.wait_started(limit)
            try:
                with pytest.raises(LoginLocked) as overloaded:
                    _login(other, app="bench", ip=IP if scope == "ip" else "198.51.100.1")
                assert overloaded.value.retry_after_s == 1
                assert hasher.started == limit
                assert hasher.peak == limit
            finally:
                hasher.release.set()
            for future in pending:
                assert future.result(timeout=10)[0].app_id in {"cadam", "bench"}
        assert _login(other)[0].app_id == "cadam"
    finally:
        hasher.release.set()
        other.close()


def test_stale_attempts_and_idle_sessions_are_pruned_with_revocations(auth_env, tmp_path):
    auth, now, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    stale, token = _login(auth)
    _failure(auth, username="unknown")
    revoked = []
    auth.subscribe_revocations(lambda app, sid: revoked.append((app, sid)))
    now[0] += SESSION_IDLE_S
    assert _login(auth)[0].session_id != stale.session_id
    assert ("cadam", stale.session_id) in revoked
    assert auth.session("cadam", token) is None
    with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_unknown_schema_refused_without_wiping_or_mutating(auth_env, tmp_path):
    auth, _, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    auth.close()
    path = tmp_path / "app-auth.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    original = path.read_bytes()
    with pytest.raises(AuthUnavailable, match="schema v99"):
        AppGateAuth(path, hasher=hasher)
    assert path.read_bytes() == original
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM credentials").fetchone()[0] == 1


@pytest.mark.parametrize("kind", ["garbage", "empty", "foreign", "directory", "incomplete"])
def test_corrupt_unreadable_and_unrecognized_stores_fail_closed(tmp_path, kind):
    path = tmp_path / "app-auth.sqlite"
    if kind == "directory":
        path.mkdir()
    elif kind == "garbage":
        path.write_bytes(b"this is not SQLite")
    elif kind == "empty":
        path.touch()
    else:
        with sqlite3.connect(path) as conn:
            if kind == "foreign":
                conn.execute("CREATE TABLE unrelated (value TEXT)")
            else:
                conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("INSERT INTO meta VALUES('schema_version', '1')")
    before = path.read_bytes() if path.is_file() else None
    with pytest.raises(AuthUnavailable):
        AppGateAuth(path, hasher=ObservedArgon2())
    if before is not None:
        assert path.read_bytes() == before


def test_post_open_storage_failure_is_not_missing_credentials(auth_env, tmp_path):
    auth, _, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
        conn.execute("DROP TABLE credentials")
    with pytest.raises(AuthUnavailable):
        auth.has_credentials("cadam")
    with pytest.raises(AuthUnavailable):
        _login(auth)
    with pytest.raises(AuthUnavailable):
        auth.close()


def test_backoff_caps_before_constructing_large_integers():
    assert capped_backoff(LOGIN_LOCK_THRESHOLD, LOGIN_LOCK_MAX_S) == LOGIN_LOCK_BASE_S
    assert capped_backoff(10**1000, LOGIN_LOCK_MAX_S) == LOGIN_LOCK_MAX_S
    assert capped_backoff(10**1000, LOGIN_DELAY_MAX_S, base=1) == LOGIN_DELAY_MAX_S


@pytest.mark.parametrize("field", ["identity", "generation", "password_hash"])
def test_final_issue_compares_each_verified_snapshot_field(auth_env, tmp_path, field):
    auth, _, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    replacement = {
        "identity": "a-separate-installation-identity",
        "generation": 2,
        "password_hash": hasher.real.hash(NEW_PW),
    }[field]
    hasher.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_login, auth)
        hasher.wait_started(1)
        try:
            with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
                conn.execute(f"UPDATE credentials SET {field}=? WHERE app_id='cadam'", (replacement,))
        finally:
            hasher.release.set()
        with pytest.raises(InvalidCredentials):
            pending.result(timeout=10)
    with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_reset_rolls_back_hash_generation_and_sessions_together(auth_env, tmp_path):
    auth, _, _ = auth_env
    auth.set_password("cadam", "derate", PW)
    original, token = _login(auth)
    callbacks = []
    auth.subscribe_revocations(lambda app, sid: callbacks.append((app, sid)))
    with sqlite3.connect(tmp_path / "app-auth.sqlite") as conn:
        conn.execute("CREATE TRIGGER refuse_delete BEFORE DELETE ON sessions"
                     " BEGIN SELECT RAISE(ABORT, 'storage failure fixture'); END")
    with pytest.raises(AuthUnavailable):
        auth.set_password("cadam", "derate", NEW_PW)
    assert callbacks == []
    assert auth.session("cadam", token) == original
    assert _login(auth)[0].generation == original.generation
    with pytest.raises(InvalidCredentials):
        _login(auth, password=NEW_PW)


def test_app_auth_never_resolves_admin_cookie(auth_env, tmp_path):
    from backend.access.auth.service import AuthService

    auth, now, hasher = auth_env
    auth.set_password("cadam", "derate", PW)
    admin = AuthService.open(tmp_path / "auth.db", clock=lambda: now[0], hasher=hasher)
    try:
        admin.create_admin("operator", "a-separate-admin-password", created_by=None, ip=None)
        _, cookie = admin.login("operator", "a-separate-admin-password", ip=IP)
        assert auth.session("cadam", cookie) is None
        _, app_token = _login(auth)
        assert admin.session(app_token) is None
    finally:
        admin.close()


def test_private_permission_failure_refuses_before_creating_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.access.auth.app_gate_store.private_sqlite", lambda path: False)
    with pytest.raises(AuthUnavailable, match="private file permissions"):
        AppGateAuth(tmp_path / "app-auth.sqlite", hasher=ObservedArgon2())
