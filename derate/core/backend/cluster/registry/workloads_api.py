"""The launcher's verbs on the node agent: workloads, images, weights, ports.

Routes only. Every decision is in ``models/Drate_infrince/host.py``,
``imagejobs.py`` and ``weightjobs.py``; this module turns their answers and
their refusals into status codes. Every route is gated on this node's agent
token (``NodeAgent.require_token``), every mutation is journalled with the
peer that asked (``NodeAgent.note_action``), and every handler is a plain
``def`` so FastAPI runs the docker calls on its threadpool rather than on the
loop that answers ``/agent/health``.

Mounted by ``startup.NodeRuntime.agent_app`` beside ``create_agent_app``'s own
routes, and by ``contracts/routes.py`` so ``routes.json`` lists these verbs.
``router`` builds one ``APIRouter`` from three builders -- ``_workload_routes``,
``_image_routes``, ``_weight_routes`` -- plus the one ports route.
"""

from __future__ import annotations

import logging
import math
import re
from typing import TYPE_CHECKING

from backend.models.Drate_infrince.command import IMAGE_REF_RE, WORKLOAD_ID_RE, WorkloadStart
from backend.models.Drate_infrince.host import HostError, free_port

from .agent import _peer

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from backend.models.Drate_infrince.host import HostWorkloads
    from backend.models.Drate_infrince.imagejobs import ImageJobs
    from backend.models.Drate_infrince.weightjobs import WeightJobs

    from .agent import NodeAgent

try:
    # Same trap as agent.py: with `from __future__ import annotations` FastAPI
    # resolves a route's annotations against this module's globals, so a
    # `Request` imported inside the factory would silently become a query field.
    from starlette.requests import Request
    from starlette.responses import JSONResponse
except ImportError:  # pragma: no cover - no web framework installed
    Request = JSONResponse = None  # type: ignore[assignment,misc]

log = logging.getLogger(__name__)

TAIL_DEFAULT = 300
TAIL_MAX = 5000
PROBE_TIMEOUT_MAX_S = 600.0
#: A probe's own program: a plain path or name, so it cannot carry an option.
_ENTRYPOINT_SAFE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
#: A HuggingFace revision: a full commit sha, or a branch/tag name as the hub
#: spells them. It reaches ``prefetch_worker``'s argv and a cache path.
REVISION_RE = re.compile(r"^[0-9a-f]{40}$|^[A-Za-z0-9._-]{1,128}$")


def _refuse(status: int, code: str, message: str = ""):
    body = {"code": code}
    if message:
        body["message"] = message
    return JSONResponse(status_code=status, content=body)


def _bad_workload_id(workload_id: str):
    """The 400 for a path segment that is not a workload id, else None. A
    malformed id must never reach the table or the log directory."""
    if WORKLOAD_ID_RE.match(workload_id):
        return None
    return _refuse(400, "invalid_workload", f"{workload_id!r} is not dw- followed by twelve hex digits.")


def _bad_image(image: object):
    if isinstance(image, str) and IMAGE_REF_RE.match(image):
        return None
    return _refuse(400, "invalid_image", f"{image!r} is not a docker image reference.")


def _bad_revision(revision: object):
    """None for a usable revision (or null); the 400 otherwise."""
    if revision is None or (isinstance(revision, str) and REVISION_RE.match(revision)):
        return None
    return _refuse(400, "invalid_repo", "revision must be a commit sha or a branch/tag name, or null.")


def _workload_routes(api, node_agent: "NodeAgent", host: "HostWorkloads") -> None:
    from fastapi import Header, Query
    from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

    def note(request: Request, kind: str, **detail) -> None:
        node_agent.note_action(kind, _peer(request), request.url.path, **detail)

    @api.post("/agent/workloads", status_code=202)
    def start_workload(
        request: Request, payload: dict, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        try:
            start = WorkloadStart.from_dict(payload)
        except ValueError as exc:
            return _refuse(400, "invalid_workload", str(exc))
        try:
            row = host.start(start)
        except HostError as exc:
            note(request, "workload_refused", workload_id=start.workload_id, rank=start.rank,
                 reason=str(exc))
            return _refuse(409, "docker_failed", str(exc))
        note(request, "workload_started", workload_id=start.workload_id, rank=start.rank,
             container=row.container, image=start.image, ephemeral=start.ephemeral)
        return JSONResponse(status_code=202, content=row.as_dict())

    @api.get("/agent/workloads")
    def list_workloads(request: Request, x_derate_token: str | None = Header(default=None)) -> dict:
        node_agent.require_token(request, x_derate_token)
        available, reason = host.available()
        return {
            "workloads": [r.as_dict() for r in host.all()],
            "available": available,
            "reason": reason,
        }

    @api.get("/agent/workloads/{workload_id}")
    def get_workload(
        request: Request, workload_id: str, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        if (bad := _bad_workload_id(workload_id)) is not None:
            return bad
        ranks = host.ranks(workload_id)
        if not ranks:
            # Not in the table, and the table cannot be believed: nothing
            # looked, so this is not a death. The launcher reads a 5xx as
            # unknown, which is the three-valued answer `is_running` keeps.
            available, reason = host.available()
            if not available:
                return _refuse(503, "docker_unavailable", reason)
            return _refuse(404, "unknown_workload")
        return {"ranks": [r.as_dict() for r in ranks]}

    @api.get("/agent/workloads/{workload_id}/logs")
    def workload_logs(
        request: Request,
        workload_id: str,
        rank: int = Query(default=0, ge=0),
        tail: int = Query(default=TAIL_DEFAULT, ge=0, le=TAIL_MAX),
        follow: int = Query(default=0, ge=0, le=1),
        x_derate_token: str | None = Header(default=None),
    ):
        node_agent.require_token(request, x_derate_token)
        if (bad := _bad_workload_id(workload_id)) is not None:
            return bad
        if host.rank(workload_id, rank) is None and not host.tail(workload_id, rank, 1):
            return _refuse(404, "unknown_workload")
        if not follow:
            lines = host.tail(workload_id, rank, tail)
            return PlainTextResponse("".join(line + "\n" for line in lines))
        stream = (line + "\n" for line in host.follow(workload_id, rank, tail=tail))
        return StreamingResponse(stream, media_type="text/plain")

    @api.get("/agent/workloads/{workload_id}/command")
    def workload_command(
        request: Request,
        workload_id: str,
        rank: int = Query(default=0, ge=0),
        x_derate_token: str | None = Header(default=None),
    ):
        node_agent.require_token(request, x_derate_token)
        if (bad := _bad_workload_id(workload_id)) is not None:
            return bad
        try:
            return {"argv": host.command(workload_id, rank)}
        except KeyError:
            return _refuse(404, "unknown_workload")
        except HostError as exc:
            return _refuse(409, "docker_failed", str(exc))

    @api.delete("/agent/workloads/{workload_id}")
    def stop_workload(
        request: Request,
        workload_id: str,
        grace: int = Query(default=10, ge=0, le=600),
        x_derate_token: str | None = Header(default=None),
    ):
        node_agent.require_token(request, x_derate_token)
        if (bad := _bad_workload_id(workload_id)) is not None:
            return bad
        try:
            ranks = host.stop(workload_id, grace_s=grace)
        except HostError as exc:
            note(request, "workload_stop_failed", workload_id=workload_id, reason=str(exc))
            return _refuse(409, "docker_failed", str(exc))
        note(request, "workload_stopped", workload_id=workload_id,
             ranks=[r.rank for r in ranks], exit_codes=[r.exit_code for r in ranks])
        return {"ranks": [r.as_dict() for r in ranks]}


def _image_routes(api, node_agent: "NodeAgent", host: "HostWorkloads", images: "ImageJobs") -> None:
    from fastapi import Header
    from fastapi.responses import JSONResponse

    def note(request: Request, kind: str, **detail) -> None:
        node_agent.note_action(kind, _peer(request), request.url.path, **detail)

    @api.post("/agent/images/pull", status_code=202)
    def pull_image(
        request: Request, payload: dict, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        image = payload.get("image")
        if (bad := _bad_image(image)) is not None:
            return bad
        job_id = images.pull(image)
        note(request, "image_pull", image=image, job_id=job_id)
        return JSONResponse(status_code=202, content={"job_id": job_id})

    @api.get("/agent/images/pull/{job_id}")
    def pull_status(
        request: Request, job_id: str, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        job = images.job(job_id)
        return job if job is not None else _refuse(404, "unknown_job")

    @api.get("/agent/images")
    def images_present(
        request: Request, refs: str = "", x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        wanted = [r for r in refs.split(",") if r]
        try:
            return images.present(wanted)
        except HostError as exc:
            return _refuse(409, "docker_failed", str(exc))

    @api.post("/agent/images/probe")
    def probe_image(
        request: Request, payload: dict, x_derate_token: str | None = Header(default=None)
    ):
        """``python3 -c script`` inside an image; or, with ``entrypoint``,
        ``<entrypoint> <args...>`` for an image with no python in it."""
        node_agent.require_token(request, x_derate_token)
        image, script = payload.get("image"), payload.get("script")
        entrypoint, args = payload.get("entrypoint"), payload.get("args", [])
        if (bad := _bad_image(image)) is not None:
            return bad
        if entrypoint is None:
            if not isinstance(script, str) or not script:
                return _refuse(400, "invalid_probe", "script must be a non-empty string.")
        elif not isinstance(entrypoint, str) or not _ENTRYPOINT_SAFE.match(entrypoint):
            return _refuse(400, "invalid_probe", "entrypoint must be a program name or path.")
        if not isinstance(args, list) or not all(
            isinstance(a, str) and a and "\0" not in a and "\n" not in a for a in args
        ):
            return _refuse(400, "invalid_probe", "args must be a list of non-empty strings.")
        timeout_s = payload.get("timeout_s", 120)
        # `NaN <= 0` is False, so the sign test alone let NaN through to the
        # subprocess timeout; finite and positive is the whole requirement.
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s)
            or timeout_s <= 0
        ):
            return _refuse(400, "invalid_probe", "timeout_s must be a finite positive number.")
        gpus = bool(payload.get("gpus", False))
        note(request, "image_probe", image=image, gpus=gpus, entrypoint=entrypoint)
        code, out, err = images.probe(
            image, script, gpus=gpus, timeout_s=min(float(timeout_s), PROBE_TIMEOUT_MAX_S),
            entrypoint=entrypoint, args=args,
        )
        return {"returncode": code, "stdout": out, "stderr": err}

    @api.post("/agent/images/prune-cache")
    def prune_cache(
        request: Request, payload: dict, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        engine, keep = payload.get("engine"), payload.get("keep_versions")
        if not isinstance(engine, str) or not engine or "/" in engine or engine in (".", ".."):
            return _refuse(400, "invalid_prune", "engine must be a plain name.")
        if not isinstance(keep, list) or not all(isinstance(v, str) for v in keep):
            return _refuse(400, "invalid_prune", "keep_versions must be a list of strings.")
        result = images.prune_runtime_cache(engine, keep, hf_cache_root=host.hf_cache_root)
        note(request, "runtime_cache_pruned", engine=engine, **result)
        return result


def _weight_routes(api, node_agent: "NodeAgent", weights: "WeightJobs") -> None:
    from fastapi import Header
    from fastapi.responses import JSONResponse

    def note(request: Request, kind: str, **detail) -> None:
        node_agent.note_action(kind, _peer(request), request.url.path, **detail)

    @api.post("/agent/weights", status_code=202)
    def start_weights(
        request: Request, payload: dict, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        from backend.models.resolver.hf import is_hub_id

        resume_paused = payload.get("resume_paused", False)
        if not isinstance(resume_paused, bool):
            return _refuse(400, "invalid_resume_paused", "resume_paused must be a boolean.")
        repo, revision, patterns = payload.get("repo"), payload.get("revision"), payload.get("patterns")
        if not isinstance(repo, str) or not is_hub_id(repo):
            return _refuse(400, "invalid_repo", f"{repo!r} is not a hub repository id.")
        if (bad := _bad_revision(revision)) is not None:
            return bad
        if patterns is None:
            patterns = []
        if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
            return _refuse(400, "invalid_repo", "patterns must be a list of non-empty strings.")
        total = payload.get("total_bytes")
        if total is not None and (isinstance(total, bool) or not isinstance(total, int) or total < 0):
            return _refuse(400, "invalid_total", "total_bytes must be a non-negative integer or null.")
        try:
            job = weights.start(repo, revision=revision, patterns=patterns, total_bytes=total,
                                resume_paused=resume_paused)
        except ValueError as exc:
            return _refuse(409, "weights_unavailable", str(exc))
        note(request, "weights_started", repo=repo, revision=revision, job_id=job["download_id"])
        return JSONResponse(status_code=202, content={"job_id": job["download_id"], **job})

    @api.get("/agent/weights")
    def list_weights(request: Request, x_derate_token: str | None = Header(default=None)) -> dict:
        node_agent.require_token(request, x_derate_token)
        return {"jobs": weights.list()}

    @api.get("/agent/weights/path")
    def weights_path(
        request: Request,
        repo: str = "",
        revision: str | None = None,
        file: str | None = None,
        x_derate_token: str | None = Header(default=None),
    ):
        node_agent.require_token(request, x_derate_token)
        from backend.models.resolver.hf import is_hub_id

        if not is_hub_id(repo):
            return _refuse(400, "invalid_repo", f"{repo!r} is not a hub repository id.")
        if (bad := _bad_revision(revision or None)) is not None:
            return bad
        if file is not None and (not file or file.startswith("/") or ".." in file.split("/")):
            return _refuse(400, "invalid_repo", "file must be a path inside the repository.")
        try:
            path = weights.snapshot_path(repo, revision or None, file)
        except ValueError as exc:
            return _refuse(409, "weights_unavailable", str(exc))
        return {"path": str(path) if path is not None else None}

    @api.get("/agent/weights/{job_id}")
    def weights_status(
        request: Request, job_id: str, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        job = weights.get(job_id)
        return job if job is not None else _refuse(404, "unknown_job")

    @api.post("/agent/weights/{job_id}/pause")
    def pause_weights(
        request: Request, job_id: str, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        job = weights.pause(job_id)
        if job is None:
            return _refuse(404, "unknown_job")
        note(request, "weights_paused", job_id=job_id)
        return job

    @api.post("/agent/weights/{job_id}/resume")
    def resume_weights(
        request: Request, job_id: str, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        job = weights.resume(job_id)
        if job is None:
            return _refuse(404, "unknown_job")
        note(request, "weights_resumed", job_id=job_id)
        return job

    @api.delete("/agent/weights/{job_id}")
    def cancel_weights(
        request: Request, job_id: str, x_derate_token: str | None = Header(default=None)
    ):
        node_agent.require_token(request, x_derate_token)
        if not weights.cancel(job_id):
            return _refuse(404, "unknown_job")
        note(request, "weights_cancelled", job_id=job_id)
        return {"cancelled": True}


def router(node_agent: "NodeAgent", host: "HostWorkloads", images: "ImageJobs", weights: "WeightJobs"):
    from fastapi import APIRouter, Header, Query

    api = APIRouter()
    _workload_routes(api, node_agent, host)
    _image_routes(api, node_agent, host, images)
    _weight_routes(api, node_agent, weights)

    @api.get("/agent/ports/free")
    def port_free(
        request: Request,
        start: int = Query(default=8100, ge=1024, le=65535),
        count: int = Query(default=1, ge=1, le=16),
        x_derate_token: str | None = Header(default=None),
    ):
        node_agent.require_token(request, x_derate_token)
        try:
            return {"port": free_port(start, count=count)}
        except HostError as exc:
            return _refuse(409, "no_free_port", str(exc))

    return api
