"""Engine releases -> `/api/engines*`: the catalog, the pins, the pin job.

Registered above the ``StaticFiles`` mount like every router and gated by
``authz`` as any ``/api`` path. The GET composes, per engine, the release
rows (shipped and the operator's), which nodes hold each row's image, the
current and previous pin, the running or last job, the problems a person
should read, and the live deployments with the version each launched on;
the three POSTs start a pin job, start a rollback (the same job over the
previous row) or run the pre-pin verify synchronously.

Find versions (Settings -> Engines) is three more: ``GET .../versions`` reads
the engine's registry (`upstream.search`), ``POST .../releases {"tag"}``
writes that tag to the operator's catalog as a ``pin_only`` row -- looked up
in the registry again here, so only a published tag is ever written, never an
image somebody typed -- and ``DELETE .../releases/{id}`` removes one of the
operator's rows that is not the current or previous pin.

``present_on`` is one ``GET /agent/images?refs=`` fan-out over the healthy
nodes, cached for `PRESENCE_TTL_S`, so the screen's poll never asks a node
anything. Every agent call here is synchronous and runs under
``asyncio.to_thread``; nothing blocks the loop.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response

from backend.contracts import AuditAction
from backend.models.Drate_infrince import catalog, images, upstream
from backend.models.Drate_infrince.agentclient import AgentError, fan_out
from backend.models.Drate_infrince.command import IMAGE_REF_RE
from backend.models.Drate_infrince.engines import ENGINES, SUPPORTED
from backend.models.Drate_infrince.pinjob import PinBusy, PinJobs
from backend.models.Drate_infrince.platform import derive

from .auth_api import json_object
from .authz import audit_request
from .deps import GatewayContext
from .errors import error_response

#: How long one presence fan-out answers for.
PRESENCE_TTL_S = 60.0
PRESENCE_DEADLINE_S = 15.0
#: Terminal deployment states, which the per-engine list leaves out.
_TERMINAL = frozenset({"failed", "stopped"})


class Presence:
    """``image -> [node ids holding it]``, refreshed at most once per TTL."""

    def __init__(self, ttl_s: float = PRESENCE_TTL_S, clock=time.monotonic) -> None:
        self._ttl, self._clock = ttl_s, clock
        self._lock = threading.Lock()
        self._key: tuple = ()
        self._at = -float("inf")
        self._value: dict[str, list[str]] = {}

    def lookup(self, client: Any, refs: list, images_wanted: list[str]) -> dict[str, list[str]]:
        key = (tuple(r.node_id for r in refs), tuple(images_wanted))
        with self._lock:
            if key == self._key and self._clock() - self._at < self._ttl:
                return dict(self._value)
        value = self._fetch(client, refs, images_wanted) if refs and images_wanted else {}
        with self._lock:
            self._key, self._at, self._value = key, self._clock(), value
        return dict(value)

    def _fetch(self, client: Any, refs: list, images_wanted: list[str]) -> dict[str, list[str]]:
        answers = fan_out(
            refs,
            lambda ref: client.images_present(ref, images_wanted, timeout=PRESENCE_DEADLINE_S),
            deadline=self._clock() + PRESENCE_DEADLINE_S,
            clock=self._clock,
        )
        out: dict[str, list[str]] = {image: [] for image in images_wanted}
        for ref, answer in zip(refs, answers):
            if isinstance(answer, Exception):
                continue
            for image, entry in answer.items():
                if image in out and isinstance(entry, dict) and entry.get("present"):
                    out[image].append(ref.node_id)
        return out


def with_engine_versions(deployments: Any, payloads: list[dict]) -> list[dict]:
    """Add ``engine_version`` (from the manager's handles) to deployment
    payloads. ``handles`` is beyond ``DeploymentPort``, so a port without it
    -- the stubs -- answers None for every row rather than failing."""
    handles = getattr(deployments, "handles", None)
    table = handles() if callable(handles) else {}
    for payload in payloads:
        handle = table.get(payload.get("deployment_id")) or {}
        payload["engine_version"] = handle.get("engine_version")
    return payloads


def _nodes(registry: Any) -> list:
    try:
        return list(registry.healthy_nodes()) if registry is not None else []
    except Exception:  # noqa: BLE001 -- a registry that cannot answer is an empty estate here
        return []


def listing(ctx: GatewayContext, presence: Presence) -> dict[str, Any]:
    """The whole ``GET /api/engines`` body. Synchronous."""
    jobs: PinJobs | None = ctx.engines
    pins = jobs.pins if jobs is not None else None
    stored = pins.load() if pins is not None else {}
    store_problems = pins.problems if pins is not None else []
    states = _nodes(jobs.registry if jobs is not None else ctx.deps.registry)
    platforms = {s.profile.node_id: derive(s.profile) for s in states}
    nodes_out = [
        {
            "node_id": node_id,
            "platform": None if isinstance(p, str) else p.key,
            "refusal": p if isinstance(p, str) else None,
        }
        for node_id, p in platforms.items()
    ]
    rows_by_engine = {engine: catalog.load(engine) for engine in SUPPORTED}
    every_image = sorted({row.image for rows, _ in rows_by_engine.values() for row in rows})
    refs: list = []
    if jobs is not None and states:
        try:
            refs = jobs.client.refs([s.profile.node_id for s in states])
        except (AgentError, AttributeError):
            refs = []
    present = presence.lookup(jobs.client, refs, every_image) if jobs is not None else {}
    live = _live_deployments(ctx.deps.deployments)

    engines_out = []
    for engine in SUPPORTED:
        spec = ENGINES[engine]
        rows, problems = rows_by_engine[engine]
        problems = list(store_problems) + problems
        current, previous = stored.get(engine, (None, None))
        for node_id, platform in platforms.items():
            if isinstance(platform, str):
                continue
            if images.image_source(spec, platform, pins=pins, rows=rows) is None:
                problems.append(f"{node_id} ({platform.key}): no release row covers it and nothing is pinned for it")
        job = jobs.current(engine) if jobs is not None else None
        engines_out.append({
            "name": engine,
            "pinned": current.as_dict() if current else None,
            "previous": previous.as_dict() if previous else None,
            "rows": [{**row.as_dict(), "present_on": present.get(row.image, [])} for row in rows],
            "job": job.as_dict() if job is not None else None,
            "problems": problems,
            "deployments": [
                {"deployment_id": d["deployment_id"], "engine_version": d["engine_version"]}
                for d in live if d["runtime"] == engine
            ],
        })
    return {"engines": engines_out, "nodes": nodes_out}


def _live_deployments(port: Any) -> list[dict]:
    try:
        rows = list(port.list()) if port is not None else []
    except Exception:  # noqa: BLE001
        rows = []
    handles = getattr(port, "handles", None)
    table = handles() if callable(handles) else {}
    return [
        {
            "deployment_id": d.deployment_id,
            "engine_version": (table.get(d.deployment_id) or {}).get("engine_version"),
            "runtime": d.runtime,
        }
        for d in rows
        if getattr(d.state, "value", d.state) not in _TERMINAL
    ]


def create_router(ctx: GatewayContext) -> APIRouter:
    router = APIRouter()
    presence = Presence()

    def refuse(status: int, code: str, message: str) -> JSONResponse:
        return error_response(status, message, "invalid_request_error", code)

    def jobs_or_refusal(engine: str) -> PinJobs | JSONResponse:
        if engine not in SUPPORTED:
            return refuse(404, "engine_not_found", f"No engine '{engine}'. This build has: {', '.join(SUPPORTED)}.")
        if ctx.engines is None:
            return refuse(503, "engines_unavailable", "This gateway was built without a pin store.")
        return ctx.engines

    @router.get("/api/engines")
    async def list_engines() -> Response:
        return JSONResponse(await asyncio.to_thread(listing, ctx, presence))

    @router.get("/api/engines/{engine}/job")
    async def engine_job(engine: str) -> Response:
        jobs = jobs_or_refusal(engine)
        if isinstance(jobs, Response):
            return jobs
        job = jobs.current(engine)
        return JSONResponse({"job": job.as_dict() if job is not None else None})

    @router.post("/api/engines/{engine}/pin")
    async def pin_engine(engine: str, request: Request) -> Response:
        jobs = jobs_or_refusal(engine)
        if isinstance(jobs, Response):
            return jobs
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        row_id = body.get("id")
        if not isinstance(row_id, str) or not row_id:
            return refuse(400, "invalid_request", "Body must carry the release row's \"id\".")
        current, _ = jobs.pins.get(engine)
        try:
            job = jobs.start(engine, row_id)
        except LookupError as exc:
            return refuse(404, "release_not_found", str(exc))
        except PinBusy as exc:
            return refuse(409, "pin_in_progress", str(exc))
        audit_request(
            request, AuditAction.ENGINE_PINNED, "engine", engine,
            after={"id": row_id, "previous": current.id if current else None, "requested": True},
        )
        return JSONResponse({"job": job.as_dict()}, status_code=202)

    @router.post("/api/engines/{engine}/rollback")
    async def rollback_engine(engine: str, request: Request) -> Response:
        jobs = jobs_or_refusal(engine)
        if isinstance(jobs, Response):
            return jobs
        current, previous = jobs.pins.get(engine)
        if previous is None:
            return refuse(409, "nothing_to_roll_back", f"{engine} has no previous pin to roll back to.")
        try:
            job = jobs.rollback(engine)
        except LookupError as exc:
            return refuse(404, "release_not_found", str(exc))
        except PinBusy as exc:
            return refuse(409, "pin_in_progress", str(exc))
        audit_request(
            request, AuditAction.ENGINE_PINNED, "engine", engine,
            after={"id": previous.id, "previous": current.id if current else None, "rollback": True},
        )
        return JSONResponse({"job": job.as_dict()}, status_code=202)

    @router.post("/api/engines/{engine}/verify")
    async def verify_engine_image(engine: str, request: Request) -> Response:
        """The pre-pin check, synchronous: ``{"verified": {...}}`` or
        ``{"refusal": "..."}``, both 200 -- a refusal is the answer, not an
        error. ``node`` picks whose agent runs it; default the coordinator's."""
        jobs = jobs_or_refusal(engine)
        if isinstance(jobs, Response):
            return jobs
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        image, node = body.get("image"), body.get("node")
        if not isinstance(image, str) or not IMAGE_REF_RE.match(image):
            return refuse(400, "invalid_image", f"{image!r} is not a docker image reference.")
        if node is not None and not isinstance(node, str):
            return refuse(400, "invalid_request", "\"node\" must be a node id.")
        result = await asyncio.to_thread(jobs.verify, engine, image, node_id=node)
        # Its own verb in the audit log: a verify runs a probe inside an
        # arbitrary image on a node, which is worth a row, and it is not a pin.
        audit_request(
            request, AuditAction.ENGINE_VERIFIED, "engine", engine,
            after={"image": image, "node": node, "refusal": result if isinstance(result, str) else None},
        )
        if isinstance(result, str):
            return JSONResponse({"refusal": result})
        return JSONResponse({"verified": result.as_dict()})

    @router.get("/api/engines/{engine}/versions")
    async def engine_versions(engine: str, q: str = "", nightlies: bool = False) -> Response:
        if engine not in SUPPORTED:
            return refuse(404, "engine_not_found", f"No engine '{engine}'. This build has: {', '.join(SUPPORTED)}.")
        try:
            body = await asyncio.to_thread(upstream.search, engine, q[:64], nightlies=nightlies)
        except LookupError as exc:
            return refuse(404, "no_upstream", str(exc))
        rows, _ = catalog.load(engine)
        have = {r.image for r in rows}
        return JSONResponse({
            **body,
            "results": [{**v, "in_catalog": v["image"] in have} for v in body["results"]],
        })

    @router.post("/api/engines/{engine}/releases")
    async def add_engine_release(engine: str, request: Request) -> Response:
        if engine not in SUPPORTED:
            return refuse(404, "engine_not_found", f"No engine '{engine}'. This build has: {', '.join(SUPPORTED)}.")
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        tag = body.get("tag")
        if not isinstance(tag, str) or not tag or len(tag) > 128:
            return refuse(400, "invalid_request", "Body must carry the published \"tag\" to add.")
        nightly = upstream.UPSTREAM.get(engine) is not None and (upstream.UPSTREAM[engine].classify(tag) or ("",))[0] == "nightly"
        try:
            found = await asyncio.to_thread(upstream.search, engine, tag, nightlies=nightly)
        except LookupError as exc:
            return refuse(404, "no_upstream", str(exc))
        if found["error"]:
            return refuse(502, "registry_unreachable", found["error"])
        version = next((v for v in found["results"] if v["tag"] == tag), None)
        if version is None:
            return refuse(404, "tag_not_found", f"{found['source']} has no {tag!r} that this engine offers.")
        arches = version["arches"] or []
        pushed = (version["pushed_at"] or "")[:10]
        raw = {
            "id": f"upstream-{tag}"[:64],
            "image": version["image"],
            "platform": {
                "os": "linux",
                # One architecture: that one. Both, or not stated: a multi-arch
                # manifest, and the pin job pulls it only where it resolves.
                "arch": arches[0] if len(arches) == 1 else None,
                "accel": version["accel"],
                "cc_min": None,
                "cc_max": None,
            },
            "note": f"found on {found['source']}" + (f", pushed {pushed}" if pushed else "")
            + "; pin it to prove it on your machines",
            "pin_only": True,
        }
        try:
            row = await asyncio.to_thread(catalog.add_operator_row, engine, raw)
        except ValueError as exc:
            return refuse(409, "release_not_added", str(exc))
        audit_request(request, AuditAction.API_WRITE, "engine_release", f"{engine}/{row.id}",
                      after={"image": row.image, "pin_only": True})
        return JSONResponse({"row": row.as_dict()}, status_code=201)

    @router.delete("/api/engines/{engine}/releases/{row_id}")
    async def remove_engine_release(engine: str, row_id: str, request: Request) -> Response:
        if engine not in SUPPORTED:
            return refuse(404, "engine_not_found", f"No engine '{engine}'. This build has: {', '.join(SUPPORTED)}.")
        if ctx.engines is not None:
            current, previous = ctx.engines.pins.get(engine)
            if row_id in {p.id for p in (current, previous) if p is not None}:
                return refuse(409, "release_pinned",
                              f"{row_id} is {engine}'s {'current' if current and current.id == row_id else 'previous'} pin; pin another release first.")
        try:
            await asyncio.to_thread(catalog.remove_operator_row, engine, row_id)
        except LookupError as exc:
            return refuse(404, "release_not_found", str(exc))
        except ValueError as exc:
            return refuse(409, "release_not_removed", str(exc))
        audit_request(request, AuditAction.API_WRITE, "engine_release", f"{engine}/{row_id}", after={"removed": True})
        return JSONResponse({"removed": row_id})

    return router
