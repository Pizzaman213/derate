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

from .auth_api import json_object, json_object_or_empty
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
        body = await json_object(request)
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

    return router
