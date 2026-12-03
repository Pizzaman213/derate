"""An app's job record and the two seams the manager runs jobs through.

Split out of ``manager.py`` (which is at its line budget) unchanged: the
``Job`` the card reads its busy state and its last error from, the loopback
readiness probe, and the thread a job runs on. Tests replace the last two.
"""

from __future__ import annotations

import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable


@dataclass
class Job:
    action: str
    running: bool
    step: str
    message: str
    started_at: float
    error: str | None = None
    finished_at: float | None = None

    def payload(self) -> dict:
        return {
            "action": self.action,
            "running": self.running,
            "step": self.step,
            "message": self.message,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def http_ready(url: str, statuses: tuple[int, ...]) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:  # noqa: S310 -- loopback only
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (OSError, ValueError):
        return False
    return not statuses or code in statuses


def spawn_thread(target: Callable[[], None], name: str) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()
