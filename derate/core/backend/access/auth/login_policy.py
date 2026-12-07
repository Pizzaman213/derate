"""Pure lockout arithmetic shared by independent admin and app attempt stores."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from backend.contracts.auth import (
    LOGIN_LOCK_BASE_S, LOGIN_LOCK_MAX_S, LOGIN_LOCK_THRESHOLD, LOGIN_LOCK_USERNAME_MAX_S,
)


def capped_backoff(failures: int, cap: int, *, base: int = LOGIN_LOCK_BASE_S) -> float:
    """Never construct attacker-sized integers, even for a large attempt count."""
    exponent = min(max(0, failures - LOGIN_LOCK_THRESHOLD), cap.bit_length())
    return float(min(cap, base * (1 << exponent)))


def login_lock_state(
    rows: Iterable[sqlite3.Row], ip: str | None, now: float,
) -> tuple[float, float, int]:
    """Fold grouped failures into pair/name holds and this pair's failure count.

    Callers select their own identity scope inside their reservation transaction.
    Already-locked addresses never contribute to the name-only delay.
    """
    pair, failures = 0.0, 0
    spread_n, spread_last = 0, 0.0
    for row in rows:
        n, last = row["n"], row["last"]
        if row["ip"] == ip:
            failures = n
        if n >= LOGIN_LOCK_THRESHOLD:
            if row["ip"] == ip:
                hold = capped_backoff(n, LOGIN_LOCK_MAX_S)
                pair = max(pair, last + hold - now)
        else:
            spread_n += n
            spread_last = max(spread_last, last)
    username = 0.0
    if spread_n >= LOGIN_LOCK_THRESHOLD:
        hold = capped_backoff(spread_n, LOGIN_LOCK_USERNAME_MAX_S)
        username = spread_last + hold - now
    return max(0.0, pair), max(0.0, username), failures
