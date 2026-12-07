"""Standalone app authentication policy; no coordinator identities or cookies."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import posixpath
import contextlib
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.websockets import WebSocket

from backend.contracts.auth import AuthUnavailable, InvalidCredentials, LoginLocked, SESSION_MAX_S
from backend.serving.gateway.body import read_json_object
from backend.serving.gateway.csrf import SAFE_METHODS

from .errors import AppError
from .gate_access import AppGateAccess
from .gate_config import GateConfig

LOGIN_CSRF_S = 600
LOGIN_BODY_BYTES = 8 * 1024
_GATE_HEADERS = {
    "cache-control": "no-store", "x-content-type-options": "nosniff", "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "content-security-policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'",
}


@dataclass(frozen=True)
class GateRoute:
    app_id: str
    title: str
    ui_path: str
    endpoint: str
    basic: tuple[str, str] | None = field(default=None, repr=False)


def local_next(value: str | None, fallback: str = "/") -> str:
    """Browser-normalized local paths only, never an authority or gate route."""
    if fallback != "/":
        fallback = local_next(fallback, "/")
    if not value or len(value) > 4096:
        return fallback
    decoded = value
    for _ in range(5):
        try:
            parts = urlsplit(decoded)
        except ValueError:
            return fallback
        path = posixpath.normpath(parts.path)
        if (not decoded.startswith("/") or decoded.startswith("//") or parts.scheme or parts.netloc
                or "\\" in decoded or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in decoded)
                or path == "/_derate" or path.startswith("/_derate/")):
            return fallback
        expanded = unquote(decoded)
        if expanded == decoded:
            return value
        decoded = expanded
    return fallback


def gate_cookie(headers, name: str) -> str | None:
    matches = []
    for header in headers.getlist("cookie"):
        for pair in header.split(";"):
            key, separator, value = pair.strip().partition("=")
            if separator and key == name:
                matches.append(value)
    if len(matches) != 1 or len(matches[0]) > 256 or not re.fullmatch(r"[A-Za-z0-9_.-]+", matches[0]):
        return None
    return matches[0]


def _error(status: int, code: str, message: str, **extra) -> Response:
    return JSONResponse({"error": {"code": code, "message": message}, **extra}, status_code=status)


def _set_cookie(response: Response, name: str, value: str, max_age: int, *, secure: bool = True) -> None:
    response.set_cookie(name, value, max_age=max_age, secure=secure, httponly=True, samesite="strict", path="/")


class _Admission:
    """A cancelled to_thread waiter must not leave a late lease behind."""
    def __init__(self) -> None:
        self.cancelled = threading.Event()
        self.leases = []

    def release(self) -> None:
        self.cancelled.set()
        for lease in self.leases:
            lease.release()

    def run(self, access: AppGateAccess, route: GateRoute, token: str, current, cancel):
        # Resolve lazy owners before admission; initialization takes its own lock.
        auth, sessions = access.auth, access.sessions
        with auth.admission_lock:
            if self.cancelled.is_set() or current(route.app_id) is not route:
                return None
            lease = sessions.admit(route.app_id, token, cancel)
            if lease is not None:
                self.leases.append(lease)
                if self.cancelled.is_set():
                    lease.release()
                    return None
            return lease


class AppGate:
    def __init__(self, config: GateConfig, access: AppGateAccess, route_for, ui_dir: Path, proxy, *,
                 listener_app_id: str | None = None, listener_port: int | None = None) -> None:
        self.config, self.access, self.route_for = config, access, route_for
        self.ui_dir, self.proxy = ui_dir, proxy
        self.listener_app_id, self.listener_port = listener_app_id, listener_port
        self._csrf_key = secrets.token_bytes(32)

    def cookie_name(self, app_id: str, *, login: bool = False) -> str:
        return f"derate_app_{app_id}_{'login' if login else 'session'}"

    def _cookie(self, response: Response, app_id: str, value: str, max_age: int, *, login: bool = False) -> None:
        _set_cookie(response, self.cookie_name(app_id, login=login), value, max_age,
                    secure=self.config.transport == "https")

    def _bootstrap(self, app_id: str) -> str:
        body = f"{int(time.time())}.{secrets.token_urlsafe(24)}"
        signature = hmac.new(self._csrf_key, f"{app_id}:{body}".encode(), hashlib.sha256).hexdigest()
        return f"{body}.{signature}"

    def _valid_bootstrap(self, app_id: str, cookie: str | None, value: object) -> bool:
        if not cookie or not isinstance(value, str) or not value.isascii() or not hmac.compare_digest(cookie, value):
            return False
        try:
            stamp, nonce, signature = value.split(".")
            age = time.time() - int(stamp)
        except (ValueError, OverflowError):
            return False
        expected = hmac.new(self._csrf_key, f"{app_id}:{stamp}.{nonce}".encode(), hashlib.sha256).hexdigest()
        return 0 <= age < LOGIN_CSRF_S and hmac.compare_digest(expected, signature)

    @staticmethod
    def _same_origin(conn, origin: str) -> bool:
        return conn.headers.getlist("origin") == [origin]

    @staticmethod
    def _document(request: Request) -> bool:
        return request.method in {"GET", "HEAD"} and (
            request.headers.get("sec-fetch-mode") == "navigate"
            and request.headers.get("sec-fetch-dest") == "document"
            or not request.headers.get("sec-fetch-mode") and not request.headers.get("sec-fetch-dest")
            and "text/html" in request.headers.get("accept", "")
        )

    async def _body(self, request: Request) -> dict | None:
        try:
            return await read_json_object(request, LOGIN_BODY_BYTES)
        except (ValueError, UnicodeError, RecursionError):
            return None

    async def _session(self, app_id: str, token: str | None):
        if not token:
            return None
        return await asyncio.to_thread(lambda: self.access.auth.session(app_id, token))

    async def _reserved(self, request: Request, route: GateRoute, origin: str) -> Response:
        path = request.scope["path"]
        token = gate_cookie(request.headers, self.cookie_name(route.app_id))
        session = await self._session(route.app_id, token)
        next_path = local_next(request.query_params.get("next"), route.ui_path)
        if path == "/_derate/state" and request.method == "GET":
            csrf = session.csrf if session else self._bootstrap(route.app_id)
            response = JSONResponse({"title": route.title, "authenticated": session is not None,
                                     "csrf": csrf, "next": next_path,
                                     "transport": self.config.transport, "warning": self.config.warning})
            if not session:
                self._cookie(response, route.app_id, csrf, LOGIN_CSRF_S, login=True)
            return response
        if path in {"/_derate/login", "/_derate/account"} and request.method == "GET":
            html = self.ui_dir / "app-login.html"
            if not html.is_file():
                return _error(503, "app_gate_unavailable", "The app login build is missing; build the app-gate frontend.")
            return FileResponse(html, media_type="text/html")
        if path.startswith("/_derate/assets/") and request.method in {"GET", "HEAD"}:
            relative = path.removeprefix("/_derate/assets/")
            assets = (self.ui_dir / "assets").resolve()
            target = (assets / relative).resolve()
            if not target.is_relative_to(assets) or not target.is_file():
                return _error(404, "not_found", "Not found.")
            return FileResponse(target)
        if path == "/_derate/login" and request.method == "POST":
            response = await self._login(request, route, origin, next_path)
            self._cookie(response, route.app_id, self._bootstrap(route.app_id), LOGIN_CSRF_S, login=True)
            return response
        if path == "/_derate/logout" and request.method == "POST":
            body = await self._body(request)
            if (not session or not token or not body or not self._same_origin(request, origin)
                    or not isinstance(body.get("csrf"), str) or not body["csrf"].isascii()
                    or not hmac.compare_digest(session.csrf, body["csrf"])):
                return _error(403, "csrf_refused", "Sign out must come from this app's account page.")
            await asyncio.to_thread(lambda: self.access.auth.logout(route.app_id, token))
            response = JSONResponse({"ok": True})
            response.delete_cookie(self.cookie_name(route.app_id), path="/", secure=self.config.transport == "https",
                                   httponly=True, samesite="strict")
            return response
        return _error(404, "not_found", "Not found.")

    async def _login(self, request: Request, route: GateRoute, origin: str, next_path: str) -> Response:
        if not self._same_origin(request, origin):
            return _error(403, "csrf_refused", "Sign in must come from this app's login page.")
        body = await self._body(request)
        if body is None:
            return _error(400, "invalid_login", "Send a JSON sign-in request of at most 8 KiB.")
        if not self._valid_bootstrap(route.app_id, gate_cookie(request.headers, self.cookie_name(route.app_id, login=True)), body.get("csrf")):
            return _error(403, "csrf_refused", "The sign-in form expired. Reload it and try again.")
        peer = request.scope.get("client")
        ip = peer[0] if peer else "unknown"
        try:
            _, token = await asyncio.to_thread(lambda: self.access.auth.login(
                route.app_id, body.get("username"), body.get("password"), ip))
        except InvalidCredentials:
            return _error(401, "invalid_credentials", "Invalid username or password.")
        except LoginLocked as exc:
            delay = max(1, int((exc.retry_after_s or 1) + 0.999))
            response = _error(429, "login_locked", "Too many sign-in attempts. Wait before trying again.", retry_after_s=delay)
            response.headers["retry-after"] = str(delay)
            return response
        response = JSONResponse({"ok": True, "next": next_path})
        self._cookie(response, route.app_id, token, SESSION_MAX_S)
        return response

    async def _forward_authenticated(self, conn, route, origin, token, admission, socket):
        """Forward under admission owned and shield-cleaned by the caller."""
        loop, task = asyncio.get_running_loop(), asyncio.current_task()
        assert task is not None and token is not None
        lease = await asyncio.to_thread(admission.run, self.access, route, token, self.route_for,
                                        lambda: loop.call_soon_threadsafe(task.cancel))
        if lease is None:
            if socket:
                await conn.close(code=1008)
                return None
            return _error(401, "app_session_required", "The app session or upstream changed. Sign in again.")
        if socket:
            await self.proxy.websocket(conn, route.endpoint, origin, basic=route.basic)
            return None
        return await self.proxy.http(conn, route.endpoint, origin, basic=route.basic)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            return
        socket = scope["type"] == "websocket"
        conn = WebSocket(scope, receive, send) if socket else Request(scope, receive)
        hosts = conn.headers.getlist("host")
        app_id = (self.listener_app_id if len(hosts) == 1 and self.listener_port is not None
                  and self.config.http_host_matches(hosts[0], self.listener_port) else None)
        route = self.route_for(app_id) if app_id else None
        response = None
        admission = _Admission()
        try:
            if route is None:
                response = _error(404, "unknown_app_host", "Unknown app host or unavailable app.")
            else:
                self.config.require(route.app_id, self.listener_port)
                origin = self.config.origin_for(route.app_id, self.listener_port)
                expected_scheme = "ws" if socket else "http"
                if scope.get("scheme") != expected_scheme:
                    raise AppError("app_gate_unavailable", "The listener transport does not match the configured app origin.", 409)
                if socket:
                    if scope["path"].startswith("/_derate") or not self._same_origin(conn, origin):
                        await conn.close(code=1008)
                        return
                else:
                    foreign = conn.headers.get("sec-fetch-site") == "cross-site"
                    document = self._document(conn)
                    foreign_origin = bool(conn.headers.getlist("origin")) and not self._same_origin(conn, origin)
                    if ((foreign or foreign_origin) and not document or conn.method not in SAFE_METHODS
                            and not self._same_origin(conn, origin)):
                        response = _error(403, "origin_refused", "This request must come from the app's own origin.")
                    elif scope["path"] == "/_derate" or scope["path"].startswith("/_derate/"):
                        response = await self._reserved(conn, route, origin)
                if response is None:
                    token = gate_cookie(conn.headers, self.cookie_name(route.app_id))
                    session = await self._session(route.app_id, token)
                    if session is None:
                        if socket:
                            await conn.close(code=1008)
                            return
                        if self._document(conn):
                            raw_next = scope["path"] + ("?" + scope["query_string"].decode("latin1") if scope.get("query_string") else "")
                            response = RedirectResponse("/_derate/login?next=" + quote(local_next(raw_next, route.ui_path), safe=""), status_code=302)
                        else:
                            response = _error(401, "app_session_required", "Sign in to this app first.")
                    else:
                        response = await self._forward_authenticated(conn, route, origin, token, admission, socket)
                        if socket:
                            return
            if socket:
                await conn.close(code=1008)
                return
            if response is not None:
                if scope["path"].startswith("/_derate") or response.status_code in {401, 403, 404}:
                    response.headers.update(_GATE_HEADERS)
                await response(scope, receive, send)
        except (AuthUnavailable, AppError):
            if socket:
                await conn.close(code=1008)
            else:
                response = _error(503, "app_gate_unavailable", "Protected app access is unavailable. Ask the operator to check the app gate.")
                response.headers.update(_GATE_HEADERS)
                await response(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                close = getattr(response, "aclose", None)
                if close is not None:
                    with contextlib.suppress(Exception):
                        await close()
                await asyncio.to_thread(admission.release)
