"""Pinning an engine release: pull it everywhere, prove it, then write it.

`verify_image` is the proof, for one image on one node, and it is the same
function whether an operator runs it ahead of time (``python3 -m
tests.Drate_infrince --image REF``, through ``POST /api/engines/{e}/verify``)
or the pin job runs it: the node's agent starts the image, reads its version
and model registry (`resolver/imageprobe.SCRIPTS`), and -- for an engine that
publishes its argparse table (`engines/vllm.FLAG_PROBE`) -- holds that table to
every flag the renderer can emit (`engines/<name>/command.RENDERED_FLAGS`).
A flag the image does not know is a refusal naming it, and the pin is not
written. That is the whole point of pinning rather than pointing an env var
at a tag: the image is proved against THIS build's command line before a
launch ever depends on it.

`PinJob` is the operator's click: one per engine at a time, on a daemon
thread, reporting each node's pull as it goes (`as_dict` is the ``job``
object `GET /api/engines` shows). Pull on every healthy node the row is
built for; verify on one node per platform; write the pin; prune the
compile caches of the versions no longer current or previous. A node the row
is not built for is listed as skipped, and the job succeeds if at least one
node matched -- the pin records the platform keys it was proved on, and
`images.image_source` serves it only to those.

Rollback is the same job over the previous pin's row: pulled again (a no-op
when the bytes are still there), verified again, written as current, so the
two swap and the record says what was actually checked.
"""

from __future__ import annotations

import datetime
import importlib
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.models.resolver import imageprobe, support

from . import catalog
from .agentclient import OLD_BUILD, AgentClient, AgentError, NodeRef, error_message, fan_out, is_old_build
from .command import engine_module
from .engines import SUPPORTED, spec_for
from .engines.flagcatalog import flag_refusal, parse_probe_output
from .pins import EnginePinStore, Pin
from .platform import Platform, derive

log = logging.getLogger(__name__)

#: One probe's ceiling, and `workloads_api.PROBE_TIMEOUT_MAX_S` is the agent's.
PROBE_TIMEOUT_S = 600.0
#: A 24 GB image over a slow link; the deadline for the whole pull phase.
PULL_TIMEOUT_S = 3600.0
#: How long a finished job stays readable behind ``GET /api/engines``.
JOB_LINGER_S = 3600.0
#: What ``llama-server --version`` prints: ``version: 7392 (abc123)``.
VERSION_LINE_RE = re.compile(r"version:\s*(\S+)")


@dataclass(frozen=True)
class Verified:
    """What `verify_image` proved."""

    engine_version: str
    #: How many architectures the image's registry lists; 0 for an engine
    #: with no image probe (llamacpp reads a GGUF, not a registry).
    architectures: int
    #: Distinct flags held to the image's own parser; 0 when the engine
    #: publishes no flag probe.
    flags_checked: int
    image_id: str | None
    digest: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "engine_version": self.engine_version,
            "architectures": self.architectures,
            "flags_checked": self.flags_checked,
            "image_id": self.image_id,
            "digest": self.digest,
        }


class PinBusy(RuntimeError):
    """A pin job for this engine is already running."""


class Refusal(str):
    """A sentence saying why an image is not usable. Its own type so the
    helpers below can hand back either a probe's output or the reason there
    is none, both of which are text."""


# -- verify ---------------------------------------------------------------------


def verify_image(
    engine: str,
    image: str,
    *,
    node: NodeRef,
    client: AgentClient,
    timeout_s: float = PROBE_TIMEOUT_S,
) -> Verified | str:
    """Prove *image* is a usable *engine* release on *node*; a string is the
    refusal, verbatim, naming what to change. The image must already be on
    the node -- this never pulls."""
    try:
        spec = spec_for(engine)
    except ValueError as exc:
        return str(exc)
    try:
        presence = client.images_present(node, [image], timeout=30.0)
    except AgentError as exc:
        return str(exc)
    entry = presence.get(image)
    if not isinstance(entry, dict) or not entry.get("present"):
        return (
            f"{image} is not on {node.node_id}; pull it there first "
            f"(POST /api/engines/{engine}/pin pulls before it verifies)"
        )
    image_id, digest = entry.get("image_id"), entry.get("digest")

    # 1. Version, and the model registry where the engine has one.
    architectures = 0
    script = imageprobe.SCRIPTS.get(engine)
    if script is not None:
        out = _probe(client, node, image, script=script, gpus=engine in imageprobe.NEEDS_GPU, timeout_s=timeout_s)
        if isinstance(out, Refusal):
            return str(out)
        found = imageprobe.parse(engine, image, str(image_id or ""), out[0])
        if found is None:
            return (
                f"{image} printed no {imageprobe.MARKER} line on {node.node_id}, so it is "
                f"not a {engine} image this build can read; its output began: {_head(out[0] or out[1])}"
            )
        support.record_probe(found)
        version, architectures = found.version, len(found.architectures)
    elif spec.version_probe is not None:
        out = _probe(client, node, image, script=spec.version_probe, gpus=False, timeout_s=timeout_s)
        if isinstance(out, Refusal):
            return str(out)
        version = _last_line(out[0])
    else:
        out = _probe(
            client, node, image, entrypoint=spec.binary[0], args=["--version"],
            gpus=False, timeout_s=timeout_s,
        )
        if isinstance(out, Refusal):
            return str(out)
        match = VERSION_LINE_RE.search(out[0] + "\n" + out[1])
        version = match.group(1) if match else ""
    if not version:
        return f"{image} did not print a version on {node.node_id} (ran {spec.binary[0]} --version)"

    # 2. The flags this build renders, against the image's own parser.
    flags_checked = 0
    module = importlib.import_module(f"backend.models.Drate_infrince.engines.{engine}")
    flag_probe = getattr(module, "FLAG_PROBE", None)
    if flag_probe:
        out = _probe(
            client, node, image, script=flag_probe,
            gpus=bool(getattr(module, "FLAG_PROBE_NEEDS_GPU", False)), timeout_s=timeout_s,
        )
        if isinstance(out, Refusal):
            return str(out)
        catalogue = parse_probe_output(out[0]) or parse_probe_output(out[1])
        if catalogue is None:
            return (
                f"{image} printed no flag catalogue on {node.node_id}; the probe's output "
                f"began: {_head(out[0] or out[1])}"
            )
        tokens = tuple(engine_module(engine).RENDERED_FLAGS)
        refusal = flag_refusal(catalogue, tokens, runtime=engine)
        if refusal:
            return refusal
        flags_checked = len(set(tokens))
    return Verified(version, architectures, flags_checked, image_id, digest)


def _call(client: AgentClient, node: NodeRef, method: str, path: str, **kw) -> Any:
    """One agent call; the body on 200, else a `Refusal` saying why not."""
    try:
        status, body = (
            client.get(node, path, **kw) if method == "GET" else client.post(node, path, **kw)
        )
    except AgentError as exc:
        return Refusal(str(exc))
    if is_old_build(status, body):
        return Refusal(f"{node.node_id} {OLD_BUILD}")
    if status != 200:
        return Refusal(f"{node.node_id} answered {status} to {method} {path}: {error_message(body)}")
    return body


def _probe(
    client: AgentClient,
    node: NodeRef,
    image: str,
    *,
    gpus: bool,
    timeout_s: float,
    script: str | None = None,
    entrypoint: str | None = None,
    args: list[str] | None = None,
) -> tuple[str, str] | Refusal:
    """``(stdout, stderr)`` of the probe, or a `Refusal` when it could not
    run or exited non-zero."""
    body: dict[str, Any] = {"image": image, "gpus": gpus, "timeout_s": timeout_s}
    if entrypoint is not None:
        body["entrypoint"], body["args"] = entrypoint, list(args or [])
    else:
        body["script"] = script
    answer = _call(client, node, "POST", "/agent/images/probe", body=body, timeout=timeout_s + 30.0)
    if isinstance(answer, Refusal):
        return answer
    code = answer.get("returncode") if isinstance(answer, dict) else None
    stdout, stderr = str(answer.get("stdout") or ""), str(answer.get("stderr") or "")
    if code != 0:
        what = entrypoint or "the probe"
        return Refusal(
            f"{what} exited {code} inside {image} on {node.node_id}: "
            f"{_tail(stderr) or _tail(stdout) or 'no output'}"
        )
    return stdout, stderr


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _head(text: str, n: int = 200) -> str:
    return repr(text.strip()[:n]) if text.strip() else "(nothing)"


def _tail(text: str, n: int = 400) -> str:
    return text.strip()[-n:]


# -- the job ----------------------------------------------------------------------


def _iso(now: float | None = None) -> str:
    stamp = datetime.datetime.fromtimestamp(now, datetime.timezone.utc) if now else datetime.datetime.now(datetime.timezone.utc)
    return stamp.isoformat(timespec="seconds")


class PinJob:
    """Pull *row* on every matching node, verify it, write the pin."""

    def __init__(
        self,
        engine: str,
        row: catalog.ReleaseRow,
        *,
        registry: Any,
        client: AgentClient,
        pins: EnginePinStore,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.engine, self.row = engine, row
        self._registry, self._client, self._pins = registry, client, pins
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self.state = "running"
        self.step = "platforms"
        self.error: str | None = None
        self.per_node: dict[str, dict[str, Any]] = {}
        self.started_at = _iso()
        self.finished_at: str | None = None
        self.finished_mono: float | None = None
        self.pin: Pin | None = None
        self._thread: threading.Thread | None = None

    # -- reading ---------------------------------------------------------------

    @property
    def done(self) -> bool:
        return self.state != "running"

    def as_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "step": self.step,
                "row_id": self.row.id,
                "per_node": {n: dict(v) for n, v in self.per_node.items()},
                "error": self.error,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
            }

    def _set(self, **fields: Any) -> None:
        with self._lock:
            for key, value in fields.items():
                setattr(self, key, value)

    def _node(self, node_id: str, **fields: Any) -> None:
        with self._lock:
            entry = self.per_node.setdefault(
                node_id, {"state": "queued", "layers_done": None, "layers_total": None, "error": None}
            )
            entry.update(fields)

    def _finish(self, state: str, error: str | None = None) -> None:
        self._set(state=state, error=error, finished_at=_iso(), finished_mono=self._clock())

    # -- running ---------------------------------------------------------------

    def start(self) -> "PinJob":
        self._thread = threading.Thread(
            target=self.run, name=f"derate-pin-{self.engine}", daemon=True
        )
        self._thread.start()
        return self

    def run(self) -> None:
        """The whole job, synchronously; `start` runs it on a thread."""
        try:
            self._run()
        except Exception as exc:  # noqa: BLE001 -- a crashed job is a failed job, named
            log.exception("pin job for %s crashed", self.engine)
            self._finish("failed", f"{type(exc).__name__}: {exc}")

    def _run(self) -> None:
        row = self.row
        # (a) Which healthy nodes this row is built for.
        matched: dict[str, Platform] = {}
        for state in self._registry.healthy_nodes():
            profile = state.profile
            platform = derive(profile)
            if isinstance(platform, str):
                self._node(profile.node_id, state="skipped", error=platform)
            elif not row.matches(platform):
                self._node(profile.node_id, state="skipped", error=f"{row.id} is not built for {platform.key}")
            else:
                self._node(profile.node_id, state="queued")
                matched[profile.node_id] = platform
        if not matched:
            skipped = "; ".join(f"{n}: {v['error']}" for n, v in self.per_node.items())
            self._finish("failed", f"{row.id} matches none of the healthy nodes ({skipped or 'none are healthy'})")
            return
        try:
            refs = self._client.refs(list(matched))
        except AgentError as exc:
            self._finish("failed", str(exc))
            return

        # (b) Pull everywhere at once.
        self._set(step="pulling")
        outcomes = fan_out(refs, self._pull, deadline=self._clock() + PULL_TIMEOUT_S, clock=self._clock)
        failed = [(ref, out) for ref, out in zip(refs, outcomes) if isinstance(out, Exception)]
        if failed:
            for ref, out in failed:
                self._node(ref.node_id, state="error", error=str(out))
            self._finish("failed", "; ".join(str(out) for _, out in failed))
            return

        # (c) Verify on one node per platform.
        self._set(step="verifying")
        verified: dict[str, Verified] = {}
        seen_keys: set[str] = set()
        for ref in refs:
            key = matched[ref.node_id].key
            if key in seen_keys:
                continue
            seen_keys.add(key)
            self._node(ref.node_id, state="verifying")
            result = verify_image(self.engine, row.image, node=ref, client=self._client)
            if isinstance(result, str):
                self._node(ref.node_id, state="error", error=result)
                self._finish("failed", f"{ref.node_id}: {result}")
                return
            self._node(ref.node_id, state="verified")
            verified[key] = result
        versions = sorted({v.engine_version for v in verified.values()})
        if len(versions) > 1:
            self._finish(
                "failed",
                f"{row.image} reports different versions per platform ({', '.join(versions)}); "
                f"one row must be one release",
            )
            return
        first = next(iter(verified.values()))

        # (d) Write the pin, then prune the caches nobody will read again.
        self._set(step="writing")
        pin = Pin(
            id=row.id, image=row.image, digest=first.digest, engine_version=first.engine_version,
            platforms=tuple(sorted({matched[r.node_id].key for r in refs})), verified_at=_iso(),
            image_id=first.image_id,
        )
        self._pins.set_current(self.engine, pin)
        self.pin = pin
        current, previous = self._pins.get(self.engine)
        keep = [p.engine_version for p in (current, previous) if p is not None]
        self._set(step="pruning")
        pruned = fan_out(
            refs,
            lambda ref: self._client.post(
                ref, "/agent/images/prune-cache", {"engine": self.engine, "keep_versions": keep}
            ),
            deadline=self._clock() + 60.0, clock=self._clock,
        )
        for ref, answer in zip(refs, pruned):
            # What the node removed and what it could not: a root-owned cache
            # tree stays on disk and the operator should see it named here.
            if isinstance(answer, Exception):
                prune: dict[str, Any] = {"removed": [], "failed": {"*": str(answer)}}
            elif answer[0] == 200 and isinstance(answer[1], dict):
                prune = {"removed": answer[1].get("removed") or [], "failed": answer[1].get("failed") or {}}
            else:
                prune = {"removed": [], "failed": {"*": error_message(answer[1])}}
            self._node(ref.node_id, state="done", prune=prune)
        self._set(step="done")
        self._finish("done")

    def _pull(self, ref: NodeRef) -> None:
        self._node(ref.node_id, state="pulling")

        def on_progress(job: dict) -> None:
            self._node(ref.node_id, layers_done=job.get("layers_done"), layers_total=job.get("layers_total"))

        # A tag that lives only on this node (the vllm-audio and tts images
        # are built and tagged locally -- CLAUDE.md, "This box") answers
        # `denied` to a pull; the copy here is what a launch would run, so it
        # is what gets verified (`accept_local`).
        job = self._client.pull_image(
            ref, self.row.image, deadline=self._clock() + PULL_TIMEOUT_S,
            clock=self._clock, sleep=self._sleep, on_progress=on_progress, accept_local=True,
        )
        self._node(ref.node_id, state="present" if job.get("state") == "present" else "pulled")


class PinJobs:
    """One pin job per engine at a time, and the pre-pin verify.

    ``local_node_id`` is where a verify with no node named runs -- the
    coordinator's own agent, so the operator's check costs no network hop.
    ``spawn=False`` runs a job to completion on the caller's thread (tests).
    """

    def __init__(
        self,
        *,
        registry: Any,
        client: AgentClient,
        pins: EnginePinStore,
        local_node_id: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        spawn: bool = True,
    ) -> None:
        self.registry, self.client, self.pins = registry, client, pins
        self.local_node_id = local_node_id
        self._clock, self._sleep, self._spawn = clock, sleep, spawn
        self._lock = threading.Lock()
        self._jobs: dict[str, PinJob] = {}

    def current(self, engine: str) -> PinJob | None:
        """The running job, or the last finished one while it lingers."""
        with self._lock:
            job = self._jobs.get(engine)
            if job is not None and job.done and job.finished_mono is not None:
                if self._clock() - job.finished_mono > JOB_LINGER_S:
                    del self._jobs[engine]
                    return None
            return job

    def start(self, engine: str, row_id: str) -> PinJob:
        """Pin *row_id*. ``ValueError`` for an unknown engine, ``LookupError``
        for an unknown row, ``PinBusy`` while a job for *engine* runs."""
        if engine not in SUPPORTED:
            raise ValueError(f"unknown runtime {engine!r}; supported: {', '.join(SUPPORTED)}")
        rows, _ = catalog.load(engine)
        row = catalog.row(engine, row_id, rows=rows)
        if row is None:
            raise LookupError(
                f"{engine} has no release row {row_id!r}; it has: {', '.join(r.id for r in rows) or 'none'}"
            )
        return self._launch(engine, row)

    def rollback(self, engine: str) -> PinJob:
        """Re-pin the previous release. ``LookupError`` when there is none,
        or when its row has left the catalog."""
        if engine not in SUPPORTED:
            raise ValueError(f"unknown runtime {engine!r}; supported: {', '.join(SUPPORTED)}")
        _, previous = self.pins.get(engine)
        if previous is None:
            raise LookupError(f"{engine} has no previous pin to roll back to")
        row = catalog.row(engine, previous.id)
        if row is None:
            raise LookupError(
                f"the previous pin names release row {previous.id!r}, which is no longer in "
                f"{engine}'s catalog; add it back under data_dir()/engines/{engine}/releases.json"
            )
        return self._launch(engine, row)

    def _launch(self, engine: str, row: catalog.ReleaseRow) -> PinJob:
        with self._lock:
            running = self._jobs.get(engine)
            if running is not None and not running.done:
                raise PinBusy(f"a pin job for {engine} is already running ({running.row.id}, {running.step})")
            job = PinJob(
                engine, row, registry=self.registry, client=self.client, pins=self.pins,
                clock=self._clock, sleep=self._sleep,
            )
            self._jobs[engine] = job
        if self._spawn:
            job.start()
        else:
            job.run()
        return job

    def verify(
        self, engine: str, image: str, *, node_id: str | None = None, timeout_s: float = PROBE_TIMEOUT_S
    ) -> Verified | str:
        """`verify_image` on *node_id*'s agent, else the local node's, else
        the first healthy one. A string is the refusal."""
        chosen = node_id or self.local_node_id
        if chosen is None:
            healthy = self.registry.healthy_nodes() if self.registry is not None else []
            chosen = healthy[0].profile.node_id if healthy else None
        if chosen is None:
            return "no healthy node to verify on"
        try:
            ref = self.client.refs([chosen])[0]
        except AgentError as exc:
            return str(exc)
        return verify_image(engine, image, node=ref, client=self.client, timeout_s=timeout_s)


__all__ = ["JOB_LINGER_S", "PinBusy", "PinJob", "PinJobs", "Verified", "verify_image"]
