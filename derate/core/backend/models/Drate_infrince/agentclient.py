"""The coordinator's side of the node agent's workload verbs.

One synchronous ``httpx.Client`` per :class:`AgentClient`, one call per verb,
and :func:`fan_out` to ask several nodes at once under one deadline. The
launcher runs on the deployment manager's worker threads, which is why this
is the synchronous client and not ``cluster/registry/client.py``'s async one.

Nothing here decides anything: a status code and a decoded body come back and
the launcher reads them. The one exception is reachability -- a node that
cannot be asked at all is an :class:`AgentError` naming the node, because
"unreachable" has to stay distinguishable from every answer a node can give.
"""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from backend.cluster.registry.net import valid_host

log = logging.getLogger(__name__)

#: How many nodes are asked at once. A launch across more than this many
#: queues the rest behind the first wave; the deadline is still one per phase.
AGENT_FANOUT_LIMIT = 32
#: The header every gated agent route reads.
TOKEN_HEADER = "X-Derate-Token"
#: A followed log stream is reopened (``tail=0``) after this long with no
#: line, so a ``close()`` from another thread is honoured within it rather than
#: leaving a reader blocked in ``recv`` for as long as the container lives.
STREAM_READ_TIMEOUT_S = 30.0
STREAM_JOIN_S = 5.0


@dataclass(frozen=True)
class NodeRef:
    """One node as the launcher addresses it."""

    node_id: str
    host: str
    agent_url: str
    token: str


class AgentError(RuntimeError):
    """A node that could not be asked, one that refused, or a registry that
    cannot name it. ``str()`` is ``<node_id>: <message>``.

    ``status`` is the HTTP status when the node answered with one the caller
    chose to raise on, else None; ``code`` is the agent's own refusal code.
    """

    def __init__(
        self,
        node_id: str,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(f"{node_id}: {message}")
        self.node_id = node_id
        self.message = message
        self.status = status
        self.code = code


def error_message(payload: Any) -> str:
    """The sentence in an agent's refusal body, whatever shape it took."""
    if isinstance(payload, dict):
        text = payload.get("message") or payload.get("detail") or payload.get("code")
        if isinstance(text, str) and text:
            return text
        return str(payload)
    return str(payload).strip()


#: What a caller says about a node whose agent answered a bare 404 to one of
#: the launcher's verbs (``is_old_build``). One sentence, prefixed with the
#: node id by whoever raises it.
OLD_BUILD = "runs a derate build without the launcher verbs; update it first"
#: How often a pull job is read while it runs.
PULL_POLL_S = 2.0


def is_old_build(status: int, payload: Any) -> bool:
    """A 404 from a route the agent does not have at all.

    An agent that has the verb refuses an unknown workload or job with a body
    carrying its own ``code``; a build from before the verbs answers
    FastAPI's bare ``{"detail": "Not Found"}``.
    """
    return status == 404 and not (isinstance(payload, dict) and payload.get("code"))


class LogStream:
    """A followed ``GET .../logs?follow=1``, pumping lines to a callback.

    One daemon thread moving lines out of the response. The server ends the
    stream when the rank leaves ``running``; a quiet stream is reopened with
    ``tail=0`` after :data:`STREAM_READ_TIMEOUT_S`, which is also the longest
    a ``close()`` can leave the thread behind.
    """

    def __init__(
        self,
        client: httpx.Client,
        ref: NodeRef,
        url: str,
        params: dict[str, Any],
        on_line: Callable[[str], None],
        *,
        connect_timeout_s: float,
    ) -> None:
        self._client = client
        self._ref = ref
        self._url = url
        self._params = dict(params)
        self._on_line = on_line
        self._timeout = httpx.Timeout(connect_timeout_s, read=STREAM_READ_TIMEOUT_S)
        self._closed = threading.Event()
        self._response: httpx.Response | None = None
        self._lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._pump, name=f"derate-log-stream-{ref.node_id}", daemon=True
        )
        self._thread.start()

    def _pump(self) -> None:
        params = dict(self._params)
        while not self._closed.is_set():
            try:
                with self._client.stream(
                    "GET",
                    self._url,
                    params=params,
                    headers={TOKEN_HEADER: self._ref.token},
                    timeout=self._timeout,
                ) as res:
                    with self._lock:
                        self._response = res
                    if res.status_code != 200:
                        return
                    for line in res.iter_lines():
                        if self._closed.is_set():
                            return
                        text = line.strip()
                        if not text:
                            continue
                        try:
                            self._on_line(text)
                        except Exception:  # noqa: BLE001 -- a callback never ends a stream
                            log.debug("log stream callback failed", exc_info=True)
                    return  # the server ended it: the rank is no longer running
            except httpx.ReadTimeout:
                params["tail"] = 0  # nothing was missed, so nothing is replayed
                continue
            except (httpx.HTTPError, httpx.StreamError):
                # StreamClosed is what the reader sees when close() got there
                # first; the rest is the node going away under a live follow.
                if not self._closed.is_set():
                    log.debug("log stream from %s ended", self._ref.node_id, exc_info=True)
                return
            finally:
                with self._lock:
                    self._response = None

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def close(self) -> None:
        """Stop following and wait briefly for the thread. Safe to call twice."""
        self._closed.set()
        with self._lock:
            res = self._response
        if res is not None:
            try:
                res.close()
            except Exception:  # noqa: BLE001 -- closing is best effort
                log.debug("could not close the log stream response", exc_info=True)
        self._thread.join(timeout=STREAM_JOIN_S)


class AgentClient:
    """Typed calls to one node's verbs, addressed by :class:`NodeRef`.

    ``registry`` answers ``agent_urls(include_local=True)``, ``agent_token``
    and ``get_node``; ``http`` is an ``httpx.Client`` or a test double with
    ``request`` and ``stream``.
    """

    def __init__(self, registry: Any, *, timeout_s: float = 10.0, http: Any = None) -> None:
        self.registry = registry
        self.timeout_s = timeout_s
        self._http = http if http is not None else httpx.Client(timeout=timeout_s)

    def close(self) -> None:
        self._http.close()

    # -- addressing ----------------------------------------------------------

    def refs(self, node_ids: Sequence[str]) -> list[NodeRef]:
        """One ref per node, in the plan's order. ``AgentError`` names the
        first node the registry cannot address."""
        registry = self.registry
        if registry is None:
            raise AgentError(node_ids[0] if node_ids else "?", "no registry to look the node up in")
        urls = registry.agent_urls(include_local=True)
        out: list[NodeRef] = []
        for node_id in node_ids:
            url = urls.get(node_id)
            if not url:
                raise AgentError(node_id, "has no agent URL in the registry")
            token = registry.agent_token(node_id)
            if not token:
                raise AgentError(node_id, "has no agent token in the registry")
            state = registry.get_node(node_id)
            host = state.profile.address if state is not None else ""
            if not valid_host(host):
                raise AgentError(node_id, f"has no usable address ({host!r})")
            out.append(NodeRef(node_id, host, url.rstrip("/"), token))
        return out

    def refs_for_hosts(self, hosts: Sequence[str]) -> list[NodeRef] | None:
        """Refs for the nodes whose addresses are *hosts*, in that order, or
        None when any host is not a member any more."""
        registry = self.registry
        if registry is None:
            return None
        by_host = {n.profile.address: n.profile.node_id for n in registry.list_nodes()}
        node_ids = [by_host.get(h) for h in hosts]
        if not hosts or any(n is None for n in node_ids):
            return None
        try:
            return self.refs([n for n in node_ids if n is not None])
        except AgentError:
            return None

    # -- verbs -----------------------------------------------------------------

    def get(
        self,
        ref: NodeRef,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        return self._request("GET", ref, path, params=params, timeout=timeout)

    def post(
        self, ref: NodeRef, path: str, body: Any, *, timeout: float | None = None
    ) -> tuple[int, Any]:
        return self._request("POST", ref, path, json=body, timeout=timeout)

    def delete(
        self,
        ref: NodeRef,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        return self._request("DELETE", ref, path, params=params, timeout=timeout)

    def stream(
        self,
        ref: NodeRef,
        path: str,
        params: dict[str, Any],
        on_line: Callable[[str], None],
        *,
        timeout: float | None = None,
    ) -> LogStream:
        return LogStream(
            self._http,
            ref,
            ref.agent_url + path,
            params,
            on_line,
            connect_timeout_s=timeout if timeout is not None else self.timeout_s,
        )

    # -- the verbs more than one caller composes ---------------------------------

    def images_present(self, ref: NodeRef, refs: Sequence[str], *, timeout: float | None = None) -> dict[str, dict]:
        """``GET /agent/images?refs=`` -- ``image -> {present, image_id,
        digest}``. ``AgentError`` when the node could not be asked, answered a
        bare 404 (``OLD_BUILD``) or anything but a 200 object."""
        status, payload = self.get(ref, "/agent/images", params={"refs": ",".join(refs)}, timeout=timeout)
        if is_old_build(status, payload):
            raise AgentError(ref.node_id, OLD_BUILD, status=status)
        if status != 200 or not isinstance(payload, dict):
            raise AgentError(
                ref.node_id, f"could not read its images: {error_message(payload)}", status=status
            )
        return payload

    def pull_image(
        self,
        ref: NodeRef,
        image: str,
        *,
        deadline: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        on_progress: Callable[[dict], None] | None = None,
        accept_local: bool = False,
    ) -> dict:
        """``POST /agent/images/pull`` and poll the job to its end; the final
        job dict. ``on_progress`` sees every read. ``AgentError`` names the
        node and docker's reason when the pull fails, the job is lost or the
        deadline passes.

        ``accept_local``: a tag that exists only on the node (the vllm-audio
        and tts images are built and tagged locally -- CLAUDE.md, "This box")
        answers ``denied`` to a pull; when set, a failed pull of a reference
        the node already holds is returned as ``{"state": "present"}`` rather
        than raised, because the copy there is what a launch would run.
        """
        status, body = self.post(ref, "/agent/images/pull", {"image": image})
        if is_old_build(status, body):
            raise AgentError(ref.node_id, OLD_BUILD, status=status)
        if status != 202 or not isinstance(body, dict) or not body.get("job_id"):
            raise AgentError(ref.node_id, f"refused to pull {image}: {error_message(body)}", status=status)
        job_id = str(body["job_id"])
        while True:
            status, job = self.get(ref, f"/agent/images/pull/{job_id}")
            if status != 200 or not isinstance(job, dict):
                raise AgentError(
                    ref.node_id, f"lost track of the pull of {image}: {error_message(job)}", status=status
                )
            if on_progress is not None:
                on_progress(job)
            state = job.get("state")
            if state == "done":
                return job
            if state == "error":
                reason = str(job.get("error") or "docker pull failed")
                if accept_local:
                    try:
                        held = self.images_present(ref, [image]).get(image) or {}
                    except AgentError:
                        held = {}
                    if held.get("present"):
                        log.info("%s: pull of %s refused (%s); using the local copy", ref.node_id, image, reason)
                        return {**job, "state": "present"}
                raise AgentError(ref.node_id, f"could not pull {image}: {reason}", code="pull_failed")
            if clock() >= deadline:
                raise AgentError(ref.node_id, f"was still pulling {image} when the deadline passed")
            sleep(min(PULL_POLL_S, max(0.05, deadline - clock())))

    def tail(
        self, ref: NodeRef, workload_id: str, rank: int, tail: int, *, timeout: float | None = None
    ) -> str | None:
        """The last *tail* lines of one rank's log, or None when the node
        could not be asked or did not answer 200 -- the caller is reporting a
        failure already and decides what an unreadable log is worth."""
        try:
            status, payload = self.get(
                ref, f"/agent/workloads/{workload_id}/logs",
                params={"rank": rank, "tail": tail}, timeout=timeout,
            )
        except AgentError:
            return None
        return payload if status == 200 and isinstance(payload, str) else None

    def _request(
        self,
        method: str,
        ref: NodeRef,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        try:
            res = self._http.request(
                method,
                ref.agent_url + path,
                params=params,
                json=json,
                headers={TOKEN_HEADER: ref.token},
                timeout=timeout if timeout is not None else self.timeout_s,
            )
        except httpx.HTTPError as exc:
            raise AgentError(ref.node_id, f"unreachable ({exc.__class__.__name__}: {exc})") from exc
        return res.status_code, _decode(res)


def _decode(res: httpx.Response) -> Any:
    if res.headers.get("content-type", "").split(";", 1)[0].strip() == "application/json":
        try:
            return res.json()
        except ValueError:
            pass
    return res.text


def _label(item: Any) -> str:
    """The node an item of a fan-out names: its own ``node_id``, or the first
    one inside a tuple such as ``(rank, ref)`` or ``(ref, start)``."""
    for candidate in (item, *(item if isinstance(item, (tuple, list)) else ())):
        node_id = getattr(candidate, "node_id", None)
        if node_id is not None:
            return str(node_id)
    return str(item)


def fan_out(
    items: Iterable[Any],
    fn: Callable[[Any], Any],
    *,
    deadline: float,
    limit: int = AGENT_FANOUT_LIMIT,
    clock: Callable[[], float] = time.monotonic,
) -> list[Any]:
    """``fn(item)`` for every item at once; one result or exception per item,
    in order. An item still running at *deadline* is an :class:`AgentError`
    and is left to finish on its own thread -- nothing waits for it."""
    items = list(items)
    if not items:
        return []
    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, min(len(items), limit)), thread_name_prefix="derate-fanout"
    )
    futures = [pool.submit(fn, item) for item in items]
    out: list[Any] = []
    try:
        for item, future in zip(items, futures):
            remaining = deadline - clock()
            try:
                out.append(future.result(timeout=max(0.0, remaining)))
            except concurrent.futures.TimeoutError:
                out.append(AgentError(_label(item), "did not answer before the deadline"))
            except Exception as exc:  # noqa: BLE001 -- one node's failure is one row
                out.append(exc)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out
