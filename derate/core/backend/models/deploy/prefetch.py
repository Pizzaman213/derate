"""Weight prefetch: download a model without launching it, pausably.

The download itself runs in the coordinator node's OWN agent --
``Drate_infrince/weightjobs.py::WeightJobs`` behind ``/agent/weights``, the
same machinery every node uses when a launch prepares it -- and this module
is the gateway's client of that agent. Downloading into the agent's cache is
what makes the next launch's download a no-op: the hub library skips complete
blobs, and the agent measures the folder it downloads into, so there is no
second directory to check against.

Every method keeps the shape ``/api/downloads`` and ``/api/activity`` read: a
job dict, None for an unknown job, a bool for cancel, a list for the activity
rows. A node that cannot be asked is a ``ValueError`` from ``start`` (the
gateway's 400 path answers with the sentence) and an empty ``list()``.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from backend.models.Drate_infrince.agentclient import AgentClient, AgentError, NodeRef, error_message

log = logging.getLogger(__name__)

UNREACHABLE = "the coordinator's own node agent could not be asked"


class Prefetcher:
    """A client of ``/agent/weights`` on the coordinator's own node."""

    def __init__(self, registry: Any = None, *, client: AgentClient | None = None) -> None:
        self._registry = registry
        self._client = client if client is not None else AgentClient(registry)

    def _ref(self) -> NodeRef | None:
        local = getattr(self._registry, "local_node_id", None) if self._registry is not None else None
        if not local:
            return None
        try:
            return self._client.refs([local])[0]
        except AgentError as exc:
            log.debug("%s: %s", UNREACHABLE, exc)
            return None

    # -- public --------------------------------------------------------------

    def start(
        self,
        repo_id: str,
        *,
        revision: str | None = None,
        patterns: tuple[str, ...] | list[str] = (),
        total_bytes: int | None = None,
    ) -> dict:
        ref = self._ref()
        if ref is None:
            raise ValueError(f"{UNREACHABLE}: this coordinator has no node agent in its registry.")
        body = {
            "repo": repo_id,
            "revision": revision,
            "patterns": list(patterns),
            "total_bytes": total_bytes,
        }
        try:
            status, payload = self._client.post(ref, "/agent/weights", body)
        except AgentError as exc:
            raise ValueError(f"{UNREACHABLE}: {exc.message}") from exc
        if status in (200, 202) and isinstance(payload, dict):
            return {k: v for k, v in payload.items() if k != "job_id"}
        raise ValueError(error_message(payload))

    def pause(self, download_id: str) -> dict | None:
        return self._op(download_id, "pause")

    def resume(self, download_id: str) -> dict | None:
        return self._op(download_id, "resume")

    def _op(self, download_id: str, op: str) -> dict | None:
        ref = self._ref()
        if ref is None:
            return None
        try:
            status, payload = self._client.post(ref, f"/agent/weights/{download_id}/{op}", None)
        except AgentError as exc:
            log.debug("%s: %s", UNREACHABLE, exc)
            return None
        return payload if status == 200 and isinstance(payload, dict) else None

    def cancel(self, download_id: str) -> bool:
        """Stop and forget. Never deletes blobs: that is Delete from disk."""
        ref = self._ref()
        if ref is None:
            return False
        try:
            status, _ = self._client.delete(ref, f"/agent/weights/{download_id}")
        except AgentError as exc:
            log.debug("%s: %s", UNREACHABLE, exc)
            return False
        return status == 200

    def get(self, download_id: str) -> dict | None:
        ref = self._ref()
        if ref is None:
            return None
        try:
            status, payload = self._client.get(ref, f"/agent/weights/{download_id}")
        except AgentError as exc:
            log.debug("%s: %s", UNREACHABLE, exc)
            return None
        return payload if status == 200 and isinstance(payload, dict) else None

    def list(self) -> list[dict]:
        ref = self._ref()
        if ref is None:
            return []
        try:
            status, payload = self._client.get(ref, "/agent/weights")
        except AgentError as exc:
            log.debug("%s: %s", UNREACHABLE, exc)
            return []
        if status != 200 or not isinstance(payload, dict):
            return []
        jobs = payload.get("jobs")
        return [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []

    def shutdown(self) -> None:
        self._client.close()


_DEFAULT: Prefetcher | None = None
_DEFAULT_LOCK = threading.Lock()


def configure(registry: Any) -> Prefetcher:
    """Build the coordinator's one client over *registry*, replacing any
    previous one. Called from the gateway's lifespan once ``deps.registry``
    is known."""
    global _DEFAULT
    with _DEFAULT_LOCK:
        previous, _DEFAULT = _DEFAULT, Prefetcher(registry)
    if previous is not None:
        previous.shutdown()
    return _DEFAULT


def default() -> Prefetcher:
    """The coordinator's one client. Unconfigured, it has no agent to ask:
    ``start`` raises and ``list`` is empty."""
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = Prefetcher(None)
        return _DEFAULT


def shutdown_default() -> None:
    if _DEFAULT is not None:
        _DEFAULT.shutdown()
