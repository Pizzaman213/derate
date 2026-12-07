"""App transport revocation, against real app credentials and persisted sessions."""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from argon2 import PasswordHasher

from backend.access.auth.app_gate_auth import AppGateAuth
from backend.contracts.auth import AuthUnavailable, SESSION_IDLE_S, SESSION_MAX_S
from backend.serving.apps.gate_sessions import GateSessions


PASSWORD = "correct-horse-battery"


@pytest.fixture
def gate(tmp_path):
    now = SimpleNamespace(value=1_800_000_000.0)
    auth = AppGateAuth(
        tmp_path / "app-auth.sqlite", clock=lambda: now.value,
        hasher=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1),
    )
    sessions = GateSessions(auth)
    try:
        yield auth, sessions, now
    finally:
        sessions.close()
        auth.close()


def _login(auth, app_id="cadam"):
    if not auth.has_credentials(app_id):
        auth.set_password(app_id, "derate", PASSWORD)
    return auth.login(app_id, "derate", PASSWORD, "127.0.0.1")


def test_logout_between_precheck_and_admission_cannot_admit(gate):
    auth, sessions, _ = gate
    _, token = _login(auth)
    assert auth.session("cadam", token) is not None
    auth.logout("cadam", token)
    cancelled = []
    assert sessions.admit("cadam", token, lambda: cancelled.append(True)) is None
    assert cancelled == []


@pytest.mark.parametrize("lookup_number", [1, 2])
def test_reentrant_revoke_during_registration_leaves_no_transport(gate, monkeypatch, lookup_number):
    auth, sessions, _ = gate
    _, token = _login(auth)
    original = auth.session
    lookups = 0
    cancelled = []

    def revoke_in_lookup(app_id, candidate, *, touch=True):
        nonlocal lookups
        lookups += 1
        result = original(app_id, candidate, touch=touch)
        if lookups == lookup_number:
            auth.logout(app_id, candidate)
        return result

    monkeypatch.setattr(auth, "session", revoke_in_lookup)
    assert sessions.admit("cadam", token, lambda: cancelled.append(True)) is None
    sessions.cancel_all()
    assert cancelled == [True]
    assert original("cadam", token, touch=False) is None


def test_logout_waits_for_atomic_registration_then_cancels(gate, monkeypatch):
    auth, sessions, _ = gate
    _, token = _login(auth)
    original = auth.session
    checking = threading.Event()
    allow_admission = threading.Event()
    logout_started = threading.Event()
    cancelled = threading.Event()

    def paused_lookup(app_id, candidate, *, touch=True):
        result = original(app_id, candidate, touch=touch)
        checking.set()
        assert allow_admission.wait(5)
        return result

    def logout():
        logout_started.set()
        auth.logout("cadam", token)

    monkeypatch.setattr(auth, "session", paused_lookup)
    with ThreadPoolExecutor(max_workers=2) as pool:
        admission = pool.submit(sessions.admit, "cadam", token, cancelled.set)
        assert checking.wait(5)
        revocation = pool.submit(logout)
        assert logout_started.wait(5)
        allow_admission.set()
        lease = admission.result(timeout=5)
        revocation.result(timeout=5)
    assert lease is not None
    assert cancelled.is_set()
    lease.release()
    assert original("cadam", token, touch=False) is None


def test_reset_and_uninstall_reinstall_revoke_old_streams_and_tokens(gate):
    auth, sessions, _ = gate
    first, token = _login(auth)
    cancelled = []
    assert sessions.admit("cadam", token, lambda: cancelled.append("reset")) is not None
    auth.set_password("cadam", "derate", PASSWORD + "-new")
    assert cancelled == ["reset"]
    assert sessions.admit("cadam", token, lambda: cancelled.append("stale")) is None
    second, token2 = auth.login("cadam", "derate", PASSWORD + "-new", "127.0.0.1")
    assert second.generation > first.generation
    assert sessions.admit("cadam", token2, lambda: cancelled.append("remove")) is not None
    auth.remove_app("cadam")
    auth.set_password("cadam", "derate", PASSWORD)
    third, token3 = _login(auth)
    assert third.identity != first.identity
    assert cancelled == ["reset", "remove"]
    assert sessions.admit("cadam", token2, lambda: cancelled.append("stale")) is None
    assert sessions.admit("cadam", token3, lambda: cancelled.append("new")) is not None


def test_sweep_never_keeps_an_idle_session_alive(gate):
    auth, sessions, now = gate
    initial, token = _login(auth)
    cancelled = []
    assert sessions.admit("cadam", token, lambda: cancelled.append(True)) is not None
    now.value += SESSION_IDLE_S / 2
    sessions.sweep()
    assert cancelled == []
    assert auth.session("cadam", token, touch=False).last_seen_at == initial.last_seen_at
    now.value += SESSION_IDLE_S / 2 + 1
    sessions.sweep()
    assert cancelled == [True]
    assert auth.session("cadam", token, touch=False) is None
    sessions.sweep()
    assert cancelled == [True]


def test_absolute_expiry_cancels_even_with_recent_browser_activity(gate):
    auth, sessions, now = gate
    initial, token = _login(auth)
    cancelled = []
    assert sessions.admit("cadam", token, lambda: cancelled.append(True)) is not None
    while now.value + SESSION_IDLE_S / 2 < initial.created_at + SESSION_MAX_S:
        now.value += SESSION_IDLE_S / 2
        assert auth.session("cadam", token) is not None
        sessions.sweep()
        assert cancelled == []
    now.value = initial.created_at + SESSION_MAX_S + 1
    sessions.sweep()
    assert cancelled == [True]


@pytest.mark.parametrize("failure", [AuthUnavailable(), sqlite3.DatabaseError("corrupt"), OSError("unreadable")])
def test_sweep_storage_failure_closes_every_apps_access(gate, monkeypatch, failure):
    auth, sessions, _ = gate
    cancelled = []
    for app_id in ("cadam", "bench"):
        _, token = _login(auth, app_id)
        assert sessions.admit(app_id, token, lambda app_id=app_id: cancelled.append(app_id)) is not None

    def unavailable(*args, **kwargs):
        raise failure

    monkeypatch.setattr(auth, "session", unavailable)
    sessions.sweep()
    assert sorted(cancelled) == ["bench", "cadam"]
    sessions.cancel_all()
    assert len(cancelled) == 2


def test_admission_storage_failure_refuses_and_cancels_existing_streams(gate, monkeypatch):
    auth, sessions, _ = gate
    _, token = _login(auth)
    cancelled = []
    assert sessions.admit("cadam", token, lambda: cancelled.append(True)) is not None

    def unavailable(*args, **kwargs):
        raise sqlite3.DatabaseError("unreadable")

    monkeypatch.setattr(auth, "session", unavailable)
    with pytest.raises(AuthUnavailable):
        sessions.admit("cadam", token, lambda: cancelled.append(False))
    assert cancelled == [True]


def test_session_and_app_revocations_are_isolated(gate):
    auth, sessions, _ = gate
    _, first = _login(auth)
    _, second = _login(auth)
    _, other = _login(auth, "bench")
    cancelled = []
    for app_id, token, label in (("cadam", first, "first"), ("cadam", second, "second"), ("bench", other, "other")):
        assert sessions.admit(app_id, token, lambda label=label: cancelled.append(label)) is not None
    assert sessions.admit("bench", first, lambda: cancelled.append("replay")) is None
    auth.logout("cadam", first)
    assert cancelled == ["first"]
    auth.set_password("cadam", "derate", PASSWORD + "-new")
    assert cancelled == ["first", "second"]
    assert auth.session("bench", other, touch=False) is not None
    sessions.cancel_app("bench")
    assert cancelled == ["first", "second", "other"]


def test_sweep_missing_session_only_cancels_its_matching_transports(gate, monkeypatch):
    auth, sessions, _ = gate
    _, first = _login(auth)
    _, second = _login(auth)
    _, other = _login(auth, "bench")
    cancelled = []
    for app_id, token, label in (
        ("cadam", first, "first"), ("cadam", second, "second"), ("bench", other, "other"),
    ):
        assert sessions.admit(app_id, token, lambda label=label: cancelled.append(label)) is not None
    original = auth.session

    def lookup(app_id, token, *, touch=True):
        if app_id == "cadam" and token == first:
            return None
        return original(app_id, token, touch=touch)

    monkeypatch.setattr(auth, "session", lookup)
    sessions.sweep()
    assert cancelled == ["first"]
    sessions.sweep()
    assert cancelled == ["first"]
    sessions.cancel_all()
    assert sorted(cancelled) == ["first", "other", "second"]


def test_cancel_app_closes_recreation_transports_but_preserves_credentials(gate):
    auth, sessions, _ = gate
    _, token = _login(auth)
    cancelled = []
    lease = sessions.admit("cadam", token, lambda: cancelled.append("old"))
    assert lease is not None
    sessions.cancel_app("cadam")
    lease.release()
    assert cancelled == ["old"]
    assert auth.has_credentials("cadam")
    assert auth.session("cadam", token, touch=False) is not None
    assert sessions.admit("cadam", token, lambda: cancelled.append("new")) is not None
    sessions.cancel_all()
    assert cancelled == ["old", "new"]
    assert auth.session("cadam", token, touch=False) is not None


def test_release_is_idempotent_and_context_manager_does_not_cancel(gate):
    auth, sessions, _ = gate
    _, token = _login(auth)
    cancelled = []
    lease = sessions.admit("cadam", token, lambda: cancelled.append(True))
    assert lease is not None
    with lease as entered:
        assert entered is lease
    lease.release()
    auth.logout("cadam", token)
    sessions.cancel_all()
    assert cancelled == []


def test_callback_failure_or_reentrant_release_cannot_block_other_cancellations(gate):
    auth, sessions, _ = gate
    _, token = _login(auth)
    cancelled = []

    def broken():
        raise RuntimeError("closed event loop")

    assert sessions.admit("cadam", token, broken) is not None
    lease = sessions.admit("cadam", token, lambda: (lease.release(), cancelled.append(True)))
    assert lease is not None
    auth.logout("cadam", token)
    assert cancelled == [True]


def test_close_unsubscribes_once_cancels_and_prevents_admission(gate, monkeypatch):
    auth, original, _ = gate
    original.close()
    subscribe = auth.subscribe_revocations
    unsubscribed = []

    def tracked(callback):
        unsubscribe = subscribe(callback)

        def remove():
            unsubscribe()
            unsubscribed.append(True)

        return remove

    monkeypatch.setattr(auth, "subscribe_revocations", tracked)
    sessions = GateSessions(auth)
    _, token = _login(auth)
    cancelled = []
    assert sessions.admit("cadam", token, lambda: cancelled.append(True)) is not None
    sessions.close()
    sessions.close()
    assert cancelled == [True]
    assert unsubscribed == [True]
    assert sessions.admit("cadam", token, lambda: cancelled.append(False)) is None
    assert auth.session("cadam", token, touch=False) is not None
    auth.logout("cadam", token)
    assert cancelled == [True]


def test_sweep_deduplicates_sessions_and_excludes_new_admissions(gate, monkeypatch):
    auth, sessions, _ = gate
    _, token = _login(auth)
    _, other = _login(auth, "bench")
    for _ in range(3):
        assert sessions.admit("cadam", token, lambda: None) is not None
    original = auth.session
    calls = []

    def lookup(app_id, candidate, *, touch=True):
        calls.append((app_id, touch))
        result = original(app_id, candidate, touch=touch)
        if app_id == "cadam":
            # Register through the unwrapped lookup to distinguish admission's
            # own checks from this invocation's finite expiry snapshot.
            monkeypatch.setattr(auth, "session", original)
            assert sessions.admit("bench", other, lambda: None) is not None
            monkeypatch.setattr(auth, "session", lookup)
        return result

    monkeypatch.setattr(auth, "session", lookup)
    sessions.sweep()
    assert calls == [("cadam", False)]
    sessions.sweep()
    assert calls == [("cadam", False), ("cadam", False), ("bench", False)]
