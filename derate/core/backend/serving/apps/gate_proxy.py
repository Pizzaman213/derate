"""HTTP/WebSocket transport for already-admitted app-gate requests.

The gate owns Origin/session policy and the full ASGI response lease. This
module uses only the inspected loopback endpoint supplied by that gate, never
the browser Host. No HTTP client cookie jar exists: each request is independent
even when browsers and apps share the connection pool.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress

import anyio
import httpx
import websockets
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.websockets import WebSocket
from websockets.asyncio.client import connect

from backend.serving.gateway.errors import error_response
from backend.serving.gateway.proxy import close_quietly
from backend.serving.gateway.socket_relay import ClientSide, UpstreamSide, pump
from backend.serving.gateway.settings import GatewaySettings

from .gate_headers import InvalidHeaders, request_headers, response_headers, target_url

class _FixedWebSocket(connect):
    """A private endpoint cannot redirect a credential-bearing handshake."""

    def process_redirect(self, exc: Exception) -> Exception:
        return exc


async def _close_socket(connection) -> None:
    with anyio.CancelScope(shield=True):
        with suppress(websockets.WebSocketException, OSError):
            await connection.close()



class _AppResponse(StreamingResponse):
    """Own the upstream even if cancellation precedes the first body read."""

    def __init__(self, upstream: httpx.Response, headers: list[tuple[bytes, bytes]], release) -> None:
        super().__init__(upstream.aiter_raw(), status_code=upstream.status_code)
        self.raw_headers = headers
        self._upstream = upstream
        self._release = release

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        await close_quietly(self._upstream)
        self._release(self)


class GateProxy:
    def __init__(self, settings: GatewaySettings) -> None:
        self._settings = settings
        self._transport = httpx.AsyncHTTPTransport(
            trust_env=False,
            limits=httpx.Limits(
                max_connections=settings.upstream_pool_limit,
                max_keepalive_connections=settings.upstream_pool_limit,
            ),
        )
        self._timeout = httpx.Timeout(
            connect=settings.upstream_connect_timeout_s,
            read=settings.upstream_read_timeout_s,
            write=settings.upstream_connect_timeout_s,
            pool=settings.upstream_connect_timeout_s,
        )
        self._responses: set[_AppResponse] = set()
        self._sockets: set = set()
        self._closed = False

    async def http(self, request: Request, endpoint: str, origin: str, *,
                   basic: tuple[str, str] | None = None) -> Response:
        if self._closed:
            return error_response(503, "The app gateway is shutting down.", "server_error", "app_proxy_closed")
        try:
            url = target_url(request.scope, endpoint)
            headers = request_headers(request.scope["headers"], endpoint, basic=basic)
            outgoing = httpx.Request(
                request.method, url, headers=headers, content=request.stream(),
                extensions={"timeout": self._timeout.as_dict()},
            )
        except (InvalidHeaders, httpx.InvalidURL, UnicodeError):
            return error_response(400, "Invalid app request headers.", "invalid_request_error", "app_proxy_headers")
        try:
            upstream = await self._transport.handle_async_request(outgoing)
        except httpx.TimeoutException:
            return error_response(504, "The app did not respond in time.", "server_error", "app_upstream_timeout")
        except (httpx.HTTPError, OSError):
            return error_response(502, "The app upstream is unavailable.", "server_error", "app_upstream_unavailable")
        try:
            headers = response_headers(upstream.headers.raw, endpoint, origin)
            if self._closed:
                await close_quietly(upstream)
                return error_response(503, "The app gateway is shutting down.", "server_error", "app_proxy_closed")
            response = _AppResponse(upstream, headers, self._responses.discard)
            self._responses.add(response)
            return response
        except InvalidHeaders:
            await close_quietly(upstream)
            return error_response(502, "The app returned invalid headers.", "server_error", "app_upstream_headers")
        except BaseException:
            await close_quietly(upstream)
            raise

    async def websocket(self, socket: WebSocket, endpoint: str, origin: str, *,
                        basic: tuple[str, str] | None = None) -> None:
        if self._closed:
            await socket.close(code=1012)
            return
        try:
            url = target_url(socket.scope, endpoint).copy_with(scheme="ws")
            headers = request_headers(socket.scope["headers"], endpoint, basic=basic, websocket=True)
            # websockets creates the HTTP Host itself. Never send a duplicate.
            headers = [(name.decode("ascii"), value.decode("latin-1"))
                       for name, value in headers if name != b"host"]
            protocols = socket.scope.get("subprotocols", [])
            connection = await _FixedWebSocket(
                str(url), additional_headers=headers, subprotocols=protocols,
                proxy=None, open_timeout=self._settings.upstream_connect_timeout_s,
                close_timeout=self._settings.upstream_connect_timeout_s,
                max_size=None,
            )
        except (InvalidHeaders, ValueError, UnicodeError):
            await socket.close(code=1008, reason="Invalid app socket headers.")
            return
        except (websockets.WebSocketException, OSError, TimeoutError):
            await socket.close(code=1011, reason="The app upstream is unavailable.")
            return
        tasks = []
        self._sockets.add(connection)
        try:
            if self._closed:
                await socket.close(code=1012)
                return
            handshake = [(name.encode("ascii"), value.encode("latin-1"))
                         for name, value in connection.response.headers.raw_items()]
            headers = response_headers(handshake, endpoint, origin, websocket=True)
            await socket.accept(subprotocol=connection.subprotocol, headers=headers)
            client, upstream = ClientSide(socket), UpstreamSide(connection)
            tasks = [
                asyncio.create_task(pump(client, upstream, "app client->upstream")),
                asyncio.create_task(pump(upstream, client, "app upstream->client")),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (InvalidHeaders, UnicodeError):
            with suppress(RuntimeError, OSError):
                await socket.close(code=1011, reason="The app returned invalid headers.")
        finally:
            # Starlette's disconnect and gate revocation both cancel this scope.
            # The peer pump and the upstream must still be closed in that scope.
            with anyio.CancelScope(shield=True):
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await _close_socket(connection)
                with suppress(RuntimeError, OSError):
                    await socket.close(code=1000)
            self._sockets.discard(connection)

    async def close(self) -> None:
        self._closed = True
        for response in list(self._responses):
            await response.aclose()
        for connection in list(self._sockets):
            await _close_socket(connection)
        await close_quietly(self._transport)
