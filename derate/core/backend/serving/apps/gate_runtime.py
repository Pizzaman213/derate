"""One standalone app listener with bounded shutdown and session revocation."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import threading
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import uvicorn

from .errors import AppError
from .gate_access import AppGateAccess
from .gate_config import GateConfig, GateTarget

if TYPE_CHECKING:
    from .gate import GateRoute

log = logging.getLogger(__name__)
SESSION_SWEEP_S = 5.0


class GateRuntime:
    def __init__(self, config: GateConfig, access: AppGateAccess, ui_dir: Path, settings, *,
                 listener_spec: GateTarget) -> None:
        self.config, self.access, self.ui_dir, self.settings = config, access, ui_dir, settings
        self._spec = listener_spec
        self._routes: dict[str, GateRoute] = {}
        self._route_lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._server = None
        self._loop = None
        self._ready = threading.Event()
        self._closing = threading.Event()
        self.error: str | None = None
        self.started = False

    def route_for(self, app_id: str | None) -> GateRoute | None:
        with self._route_lock:
            return self._routes.get(app_id) if app_id else None

    def register(self, spec: GateTarget, endpoint: str, basic: tuple[str, str] | None = None) -> None:
        from .gate import GateRoute

        self.require(spec)
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password):
            raise AppError("app_gate_unavailable", "The app has no private loopback endpoint.", 409)
        self.access.require_credentials(spec)
        with self.access.route_change(spec.id), self._route_lock:
            self.require(spec)
            self._routes[spec.id] = GateRoute(spec.id, spec.title, spec.ui_path, endpoint, basic)

    def unregister(self, app_id: str) -> None:
        with self.access.route_change(app_id), self._route_lock:
            self._routes.pop(app_id, None)

    def _clear(self) -> None:
        with self.access.route_change(), self._route_lock:
            self._routes.clear()

    async def _watch(self) -> None:
        while not self._closing.is_set():
            await asyncio.to_thread(self.access.sweep_sessions)
            await asyncio.sleep(SESSION_SWEEP_S)

    def start(self) -> bool:
        if self._thread is not None:
            return self.started
        if self.config.reason:
            self.error = self.config.reason
            return False
        if not (self.ui_dir / "app-login.html").is_file():
            self.error = "The app login build is missing; run the frontend build before enabling app login."
            return False
        port = self._spec.ui_port
        from backend.node import SHUTDOWN_GRACE_S, WS_MAX_QUEUE

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("0.0.0.0", port))
            listener.listen(128)
            listener.setblocking(False)
        except OSError:
            listener.close()
            self.error = "The app listener port could not be bound; check permission and other listeners."
            return False
        ready = self._ready

        class Server(uvicorn.Server):
            capture_signals = contextlib.nullcontext

            async def startup(server_self, sockets=None):
                await super().startup(sockets=sockets)
                ready.set()

        async def serve() -> None:
            from .gate_proxy import GateProxy
            from .gate import AppGate

            self._loop = asyncio.get_running_loop()
            proxy = GateProxy(self.settings)
            application = AppGate(self.config, self.access, self.route_for, self.ui_dir, proxy,
                                  listener_app_id=self._spec.id, listener_port=port)
            config = uvicorn.Config(
                application, host="0.0.0.0", port=port, lifespan="off",
                proxy_headers=False, access_log=False, log_level="warning",
                timeout_graceful_shutdown=SHUTDOWN_GRACE_S, ws_max_queue=WS_MAX_QUEUE,
            )
            server = self._server = Server(config)
            watcher = asyncio.create_task(self._watch())
            try:
                await server.serve(sockets=[listener])
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
                await proxy.close()
                self.started = False

        def run() -> None:
            try:
                asyncio.run(serve())
            except BaseException as exc:
                self.error = f"The app listener stopped ({type(exc).__name__}); protected access is closed."
                log.error("app listener stopped: %s", type(exc).__name__)
            finally:
                listener.close()
                self._ready.set()

        self._thread = threading.Thread(target=run, name=f"derate-app-http-{port}", daemon=True)
        self._thread.start()
        self._ready.wait(self.settings.startup_step_timeout_s)
        self.started = bool(self._server and self._server.started and self._thread.is_alive())
        if not self.started:
            self.error = self.error or "The app listener did not become ready; protected access is closed."
            self.close()
        return self.started

    def require(self, spec: GateTarget) -> None:
        self.config.require(spec.id, spec.ui_port)
        if spec != self._spec:
            raise AppError("app_gate_unavailable", "The standalone listener target cannot change while running.", 409)
        if not self.started or self._closing.is_set():
            raise AppError("app_gate_unavailable", self.error or "The app listener is not running.", 409)

    def close(self) -> None:
        from backend.node import SHUTDOWN_GRACE_S

        self._closing.set()
        self._clear()
        if self._server is not None:
            self._server.should_exit = True
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(lambda: None)
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(SHUTDOWN_GRACE_S + 1)
            if self._thread.is_alive():
                self.error = "The app listener did not stop within the shutdown bound."
        self.started = False
