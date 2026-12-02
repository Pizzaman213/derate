"""Apps -> `/api/apps*`: everything the Apps screen does, as routes.

Every action on an app is a route here, so a script can do whatever the
screen does. Registered above the ``StaticFiles`` mount like every router, and
gated by ``authz`` as any ``/api`` path (an admin session); the generic
``api_write`` audit row records each write.

The writes that take minutes -- install, a model change, a new password, a
renewed key -- answer 202 and run on the manager's thread; the screen reads
``job.running`` from the GET. Docker calls block, so every handler runs the
manager off the event loop.

Two responses carry a one-time secret: ``login.password_once`` from install
and from the password reset. It is the app dashboard's password, generated
here and written nowhere by derate; it is not a ``derate-`` key, so the UI's
ordinary scrubbed fetch passes it (see CLAUDE.md, "No API key is ever
rendered").
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response

from backend.serving.apps import AppError, AppManager

from backend.serving.apps.media import ICON_MAX_BYTES, SCREENSHOT_MAX_BYTES

from .auth_api import json_object, json_object_or_empty
from .body import payload_too_large, read_bounded_body
from .deps import GatewayContext
from .errors import error_response


def _error(exc: AppError) -> JSONResponse:
    """The gateway's ordinary error body; ``problems`` rides beside the
    message when a definition failed for several reasons at once."""
    extra = {"problems": exc.problems} if exc.problems else {}
    return error_response(exc.status, exc.detail, "invalid_request_error", exc.code, **extra)


def _actor(request: Request) -> str:
    # Every /api route is behind AuthGuard, which sets the session; read it
    # the way keys_api does, so the audit rows and the key's created_by agree.
    return request.state.session.username


def create_router(ctx: GatewayContext) -> APIRouter:
    router = APIRouter()

    def apps() -> AppManager:
        return ctx.apps

    async def call(fn: Callable[[], Any], status: int = 200) -> Response:
        try:
            result = await asyncio.to_thread(fn)
        except AppError as exc:
            return _error(exc)
        return JSONResponse(result, status_code=status)

    @router.get("/api/apps")
    async def list_apps() -> Response:
        return await call(lambda: apps().listing())

    @router.post("/api/apps/reload")
    async def reload_apps() -> Response:
        def run():
            apps().reload()
            return apps().listing()

        return await call(run)

    @router.post("/api/apps/validate")
    async def validate(request: Request) -> Response:
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        return await call(
            lambda: apps().definitions.validate(
                text=body.get("yaml"), draft=body.get("draft"), check_image=bool(body.get("check_image"))
            )
        )

    @router.post("/api/apps/import")
    async def import_url(request: Request) -> Response:
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        return await call(lambda: apps().definitions.import_url(body.get("url")))

    @router.get("/api/apps/{app_id}")
    async def one(app_id: str) -> Response:
        return await call(lambda: apps().one(app_id))

    @router.post("/api/apps/{app_id}/install")
    async def install(app_id: str, request: Request) -> Response:
        # The body is optional: with no model, derate starts the app on the
        # best one that fits (fitness.best) and the operator changes it there.
        body = await json_object_or_empty(request)
        if isinstance(body, Response):
            return body
        actor = _actor(request)
        return await call(lambda: apps().install(app_id, body.get("model"), actor=actor), 202)

    @router.put("/api/apps/{app_id}/model")
    async def set_model(app_id: str, request: Request) -> Response:
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        actor = _actor(request)
        return await call(lambda: apps().set_model(app_id, body.get("model"), actor=actor), 202)

    @router.post("/api/apps/{app_id}/password")
    async def reset_password(app_id: str, request: Request) -> Response:
        actor = _actor(request)
        return await call(lambda: apps().reset_password(app_id, actor=actor), 202)

    @router.post("/api/apps/{app_id}/key/rotate")
    async def renew_key(app_id: str, request: Request) -> Response:
        actor = _actor(request)
        return await call(lambda: apps().renew_key(app_id, actor=actor), 202)

    @router.post("/api/apps/{app_id}/start")
    async def start(app_id: str) -> Response:
        return await call(lambda: apps().start(app_id))

    @router.post("/api/apps/{app_id}/stop")
    async def stop(app_id: str) -> Response:
        return await call(lambda: apps().stop(app_id))

    @router.post("/api/apps/{app_id}/restart")
    async def restart(app_id: str) -> Response:
        return await call(lambda: apps().restart(app_id))

    @router.get("/api/apps/{app_id}/logs")
    async def logs(app_id: str, tail: int = 50) -> Response:
        return await call(lambda: apps().logs(app_id, tail))

    @router.delete("/api/apps/{app_id}")
    async def uninstall(app_id: str, request: Request, purge: bool = False) -> Response:
        actor = _actor(request)
        return await call(lambda: apps().uninstall(app_id, purge=purge, actor=actor))

    @router.get("/api/apps/{app_id}/definition")
    async def get_definition(app_id: str) -> Response:
        return await call(lambda: apps().definitions.read(app_id))

    @router.put("/api/apps/{app_id}/definition")
    async def put_definition(app_id: str, request: Request) -> Response:
        body = await json_object_or_empty(request)
        if isinstance(body, Response):
            return body
        return await call(
            lambda: apps().save_definition(app_id, text=body.get("yaml"), draft=body.get("draft"))
        )

    @router.delete("/api/apps/{app_id}/definition")
    async def delete_definition(app_id: str) -> Response:
        return await call(lambda: apps().delete_definition(app_id))

    # -- pictures and pages ---------------------------------------------------
    # Same-origin, because the page's img-src is 'self'. The URL carries the
    # file's content hash (?v=), so a year-long immutable cache is safe: a new
    # picture is a new URL. An SVG answer gets headers.CSP_SVG on the way out.

    async def picture(app_id: str, which: str, file: str = "", v: str | None = None) -> Response:
        try:
            data, mime, sha = await asyncio.to_thread(apps().pictures.image, app_id, which, file)
        except AppError as exc:
            return _error(exc)
        # Immutable only for the URL that names these exact bytes. A missing
        # or stale ?v= still gets the picture, but is never pinned for a year.
        cache = "private, max-age=31536000, immutable" if v == sha else "private, no-cache"
        return Response(data, media_type=mime, headers={"cache-control": cache})

    @router.get("/api/apps/{app_id}/icon")
    async def get_icon(app_id: str, v: str | None = None) -> Response:
        return await picture(app_id, "icon", v=v)

    @router.get("/api/apps/{app_id}/screenshots/{file}")
    async def get_screenshot(app_id: str, file: str, v: str | None = None) -> Response:
        return await picture(app_id, "screenshot", file, v)

    @router.get("/api/apps/{app_id}/about")
    async def get_about(app_id: str) -> Response:
        return await call(lambda: apps().pictures.about(app_id))

    async def upload(request: Request, limit: int) -> bytes | Response:
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            return payload_too_large(limit)
        data = await read_bounded_body(request, limit)
        if data is None:
            return payload_too_large(limit)
        if not data:
            return _error(AppError("media_refused", "Send the picture's bytes as the request body."))
        return data

    def _name(request: Request, fallback: str) -> str:
        # Only an extension hint for the name-versus-bytes check; never a path.
        name = request.headers.get("x-file-name", "")
        return name if name and "/" not in name and "\\" not in name and len(name) <= 120 else fallback

    @router.put("/api/apps/{app_id}/icon")
    async def put_icon(app_id: str, request: Request) -> Response:
        data = await upload(request, ICON_MAX_BYTES)
        if isinstance(data, Response):
            return data
        name = _name(request, "icon")
        return await call(lambda: apps().pictures.put_icon(app_id, data, name=name))

    # Screenshots are addressed by file name (see serving/apps/pictures.py for
    # why never by position): add appends under a fresh name, the rest name
    # the file they change.
    @router.post("/api/apps/{app_id}/screenshots")
    async def add_screenshot(app_id: str, request: Request, caption: str | None = None) -> Response:
        data = await upload(request, SCREENSHOT_MAX_BYTES)
        if isinstance(data, Response):
            return data
        name = _name(request, "screenshot")
        return await call(lambda: apps().pictures.add_screenshot(app_id, data, name=name, caption=caption))

    @router.patch("/api/apps/{app_id}/screenshots/{file}")
    async def caption_screenshot(app_id: str, file: str, request: Request) -> Response:
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        return await call(lambda: apps().pictures.caption_screenshot(app_id, file, body.get("caption")))

    @router.put("/api/apps/{app_id}/screenshots")
    async def order_screenshots(app_id: str, request: Request) -> Response:
        body = await json_object(request)
        if isinstance(body, Response):
            return body
        return await call(lambda: apps().pictures.order_screenshots(app_id, body.get("order")))

    @router.delete("/api/apps/{app_id}/icon")
    async def delete_icon(app_id: str) -> Response:
        return await call(lambda: apps().pictures.delete_icon(app_id))

    @router.delete("/api/apps/{app_id}/screenshots/{file}")
    async def delete_screenshot(app_id: str, file: str) -> Response:
        return await call(lambda: apps().pictures.delete_screenshot(app_id, file))

    return router
