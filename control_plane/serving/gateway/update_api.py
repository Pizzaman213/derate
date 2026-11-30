"""Settings -> Update: `GET /api/update` and `POST /api/update`.

Registered above the ``StaticFiles`` mount like every router here. Gated by
``authz`` as any ``/api`` route (an admin session); the generic ``api_write``
audit row records the POST, so no new audit action is needed.

POST answers 202: a pull is minutes, and the swap then replaces this very
process. The screen reads ``applying`` from the GET.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from control_plane.core import update
from .deps import GatewayContext


def create_router(ctx: GatewayContext) -> APIRouter:
    router = APIRouter()

    @router.get("/api/update")
    async def get_update() -> dict:
        # docker probes block for seconds; keep them off the event loop.
        st = await asyncio.to_thread(update.status)
        return {**asdict(st), **update.progress()}

    @router.post("/api/update")
    async def post_update():
        st = await asyncio.to_thread(update.status)
        if not st.can_apply:
            return JSONResponse({"error": "cannot_update", "detail": st.reason}, status_code=409)
        if not update.start_apply():
            return JSONResponse({"error": "already_updating", "detail": "An update is already running."}, status_code=409)
        return JSONResponse({"started": True}, status_code=202)

    return router
