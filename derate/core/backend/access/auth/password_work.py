"""Non-queuing password-work slots shared by admin and app auth policies."""
from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from backend.contracts.auth import LOGIN_INFLIGHT_PER_IP, VERIFY_INFLIGHT_MAX, LoginLocked


class VerifySlots:
    """Bound Argon2 work before it can fill the shared worker pool.

    A service owns one instance across all of its identities. ``None`` reserves
    global capacity for password creation, which has no anonymous client IP.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total = 0
        self._per_ip: dict[str, int] = {}

    def take(self, ip: str | None) -> bool:
        with self._lock:
            held = self._per_ip.get(ip, 0) if ip is not None else 0
            if held >= LOGIN_INFLIGHT_PER_IP or self._total >= VERIFY_INFLIGHT_MAX:
                return False
            if ip is not None:
                self._per_ip[ip] = held + 1
            self._total += 1
            return True

    def give(self, ip: str | None) -> None:
        with self._lock:
            self._total -= 1
            if ip is not None:
                held = self._per_ip.get(ip, 0) - 1
                if held <= 0:
                    self._per_ip.pop(ip, None)
                else:
                    self._per_ip[ip] = held

    @contextmanager
    def hold(self, ip: str | None = None) -> Iterator[None]:
        if not self.take(ip):
            raise LoginLocked(1)
        try:
            yield
        finally:
            self.give(ip)
