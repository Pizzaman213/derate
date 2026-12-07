"""App-scoped SQL over the shared login policy.

Pair refusal never crosses app identities; address delay spans apps. Spread
username failures delay instead of allowing a stranger to lock another user out.
"""
from __future__ import annotations

import sqlite3

from backend.contracts.auth import (
    LOGIN_DELAY_MAX_S, LOGIN_LOCK_THRESHOLD, LOGIN_LOCK_WINDOW_S,
)

from .login_policy import capped_backoff, login_lock_state


def attempt_policy(
    conn: sqlite3.Connection, app_id: str, username: str, ip: str, now: float,
) -> tuple[float, float]:
    """Pair refusal and bounded IP/name delay, from one transactional snapshot."""
    rows = conn.execute(
        "SELECT ip, COUNT(*) AS n, MAX(ts) AS last FROM login_attempts"
        " WHERE ok=0 AND ts>? AND app_id=? AND username=? GROUP BY ip",
        (now - LOGIN_LOCK_WINDOW_S, app_id, username),
    ).fetchall()
    pair, held, _ = login_lock_state(rows, ip, now)
    delay = min(held, LOGIN_DELAY_MAX_S)
    n = conn.execute(
        "SELECT COUNT(*) FROM login_attempts WHERE ok=0 AND ts>? AND ip=?",
        (now - LOGIN_LOCK_WINDOW_S, ip),
    ).fetchone()[0]
    if n >= LOGIN_LOCK_THRESHOLD:
        delay += capped_backoff(n, LOGIN_DELAY_MAX_S, base=1)
    return pair, delay
