"""What each app has used, for the Cluster tab's app blocks.

An app calls `/v1` with a key of its own, so its usage IS that key's usage:
one grouped query over the telemetry archive's rollups answers every app at
once. The Cluster tab polls topology every few seconds, so the answer is kept
for ``TTL_S``; the rollups themselves lag about two minutes behind the
request, which the block says.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from backend.cluster.telemetry import query as tquery

WINDOW_S = 24 * 3600
#: "Recent" is the current hour bucket and the one before it -- what the
#: hourly rollups can say without splitting an hour at the clock's roll.
RECENT_S = 2 * 3600
TTL_S = 30.0


def _empty() -> dict:
    return {"window_s": WINDOW_S, "requests": 0, "tokens_in": 0, "tokens_out": 0,
            "recent_s": RECENT_S, "recent_tokens": 0, "recent_requests": 0}


class AppUsage:
    def __init__(self, archive: Callable[[], object], clock: Callable[[], float] = time.time) -> None:
        self._archive = archive
        self._clock = clock
        self._lock = threading.Lock()
        self._cached: tuple[float, tuple[str, ...], dict] | None = None

    def for_keys(self, key_ids: list[str]) -> dict[str, dict]:
        """``{key_id: usage}``; every id present, zeros when it sent nothing,
        and ``{}`` when there is no archive to ask (telemetry off)."""
        ids = tuple(sorted(set(key_ids)))
        now = self._clock()
        with self._lock:
            if self._cached and self._cached[1] == ids and now - self._cached[0] < TTL_S:
                return self._cached[2]
        archive = self._archive()
        if archive is None or not ids:
            return {}
        out = {i: _empty() for i in ids}
        result = tquery.usage(
            archive, start=now - WINDOW_S, end=now, bucket="1h", group_by=["key_id"], key_ids=list(ids)
        )
        for row in result.get("rows", []):
            acc = out.get(row["group"].get("key_id"))
            if acc is None:
                continue
            tin, tout, reqs = row.get("tokens_in") or 0, row.get("tokens_out") or 0, row.get("requests") or 0
            acc["requests"] += reqs
            acc["tokens_in"] += tin
            acc["tokens_out"] += tout
            if (row.get("bucket") or 0) >= (now // 3600) * 3600 - 3600:
                acc["recent_tokens"] += tin + tout
                acc["recent_requests"] += reqs
        with self._lock:
            self._cached = (now, ids, out)
        return out
