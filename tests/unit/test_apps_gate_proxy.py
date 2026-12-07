"""Real loopback app traffic through the transport, not inference proxy mocks.

These exercise transport only. Gate authentication/Origin policy is deliberately
not replaced with a fake policy here; the fixture invokes the admitted interface.
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import socket
from contextlib import asynccontextmanager, contextmanager

import httpx
import pytest
import uvicorn
import websockets
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from backend.serving.apps.gate_proxy import GateProxy
from backend.serving.gateway.settings import GatewaySettings

PUBLIC = "https://cadam.apps.example.com"


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


@asynccontextmanager
async def serving(app):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = _Server(uvicorn.Config(app, log_level="critical", lifespan="off", ws="websockets"))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        async with asyncio.timeout(5):
            while not server.started:
                if task.done():
                    task.result()
                await asyncio.sleep(0.005)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        listener.close()


def gateway(proxy, endpoint, *, basic=None, calls=None, public_origin=PUBLIC):
    async def admitted(scope, receive, send):
        if scope["type"] == "http":
            response = await proxy.http(Request(scope, receive), endpoint, public_origin, basic=basic)
            if calls is not None:
                calls.append(asyncio.current_task())
            await response(scope, receive, send)
        elif scope["type"] == "websocket":
            from starlette.websockets import WebSocket
            if calls is not None:
                calls.append(asyncio.current_task())
            await proxy.websocket(WebSocket(scope, receive, send), endpoint, public_origin, basic=basic)
    return admitted


@pytest.fixture
async def upstream():
    seen = []
    stream_started, stream_release, stream_closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    upload_started, upload_release = asyncio.Event(), asyncio.Event()
    socket_closed = asyncio.Event()

    async def echo(request):
        body = await request.body()
        seen.append(dict(request.headers))
        return JSONResponse({"headers": dict(request.headers), "body": body.decode(),
                             "path": request.scope["raw_path"].decode(),
                             "query": request.scope["query_string"].decode()})

    async def cookies(request):
        await asyncio.sleep(0.01)
        response = JSONResponse({"cookie": request.headers.get("cookie")}, status_code=201,
                                headers={"Cache-Control": "public, max-age=86400", "Expires": "Thu, 31 Dec 2037 23:55:55 GMT"})
        response.raw_headers.extend([
            (b"set-cookie", b"app_session=private; Domain=127.0.0.1; Path=/; HttpOnly; SameSite=Lax"),
            (b"set-cookie", b"theme=dark; Path=/"),
            (b"set-cookie", b"__Host-derate_app_session=overwrite; Path=/"),
            (b"set-cookie", b"derate_session=admin; Path=/"),
            (b"set-cookie", b"__Secure-derate_bootstrap=overwrite; Path=/"),
        ])
        return response

    async def redirect(request):
        destination = request.path_params["kind"]
        if destination == "local":
            location = str(request.base_url).rstrip("/") + "/editor?file=one#part"
        elif destination == "network":
            location = "//" + request.headers["host"] + "/editor"
        else:
            location = "https://elsewhere.example/editor"
        return Response(status_code=307, headers={"Location": location, "WWW-Authenticate": 'Basic realm="app"',
                                                  "Connection": "x-private", "x-private": "must not reach browser"})

    async def stream(request):
        async def body():
            try:
                yield b"data: first\n\n"
                stream_started.set()
                await stream_release.wait()
                yield b"data: last\n\n"
            finally:
                stream_closed.set()
        return StreamingResponse(body(), media_type="text/event-stream")

    async def upload(request):
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if body:
                upload_started.set()
        return Response(bytes(body))

    async def compressed(request):
        return Response(gzip.compress(b"raw payload"), headers={"Content-Encoding": "gzip"})

    async def broken(request):
        return Response(headers={"set-cookie": "not a cookie"})

    async def ws(websocket):
        seen.append(dict(websocket.headers))
        await websocket.accept(subprotocol="binary.app", headers=[(b"set-cookie", b"ws_session=yes; Domain=127.0.0.1")])
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("text") is not None:
                    await websocket.send_text(message["text"])
                elif message.get("bytes") is not None:
                    await websocket.send_bytes(message["bytes"])
        except WebSocketDisconnect:
            pass
        finally:
            socket_closed.set()

    app = Starlette(routes=[Route("/echo/{path:path}", echo, methods=["GET", "POST"]),
                            Route("/cookies", cookies), Route("/redirect/{kind}", redirect),
                            Route("/stream", stream), Route("/upload", upload, methods=["POST"]),
                            Route("/compressed", compressed), Route("/broken", broken), WebSocketRoute("/socket", ws)])
    async with serving(app) as endpoint:
        yield {"endpoint": endpoint, "seen": seen, "stream_started": stream_started,
               "stream_release": stream_release, "stream_closed": stream_closed,
               "upload_started": upload_started, "upload_release": upload_release,
               "socket_closed": socket_closed}


@pytest.fixture
async def proxy():
    value = GateProxy(GatewaySettings(upstream_connect_timeout_s=2))
    try:
        yield value
    finally:
        await value.close()


@pytest.mark.anyio
async def test_private_authority_credentials_and_hop_header_boundary(proxy, upstream):
    async with serving(gateway(proxy, upstream["endpoint"], basic=("private-user", "private-password"))) as gate:
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.post(gate + "/echo/a%2Fb?q=%2F", content=b"upload body", headers={
                "Authorization": "Bearer admin-secret", "Host": "attacker.example",
                "Origin": "https://public.example", "Forwarded": "host=attacker",
                "X-Forwarded-Proto": "https", "X-Proxy-Target": "attacker", "X-Real-IP": "1.2.3.4",
                "Proxy": "http://attacker.example", "Proxy-Target": "attacker",
                "Connection": "x-leak, keep-alive", "X-Leak": "secret", "Proxy-Authorization": "secret",
                "Cookie": "app=browser-a; derate_session=admin; __Host-derate_app_session=gate; theme=dark",
            })
    assert response.status_code == 200
    payload = response.json()
    headers = payload["headers"]
    authority = upstream["endpoint"].removeprefix("http://")
    assert headers["host"] == authority
    assert headers["origin"] == upstream["endpoint"]
    assert headers["authorization"] == "Basic " + base64.b64encode(b"private-user:private-password").decode()
    assert headers["cookie"] == "app=browser-a; theme=dark"
    for name in ("forwarded", "x-forwarded-proto", "x-proxy-target", "x-real-ip", "x-leak",
                 "proxy", "proxy-target", "proxy-authorization"):
        assert name not in headers
    assert payload["body"] == "upload body"
    assert payload["path"] == "/echo/a%2Fb"
    assert payload["query"] == "q=%2F"


@pytest.mark.anyio
async def test_repeated_cookies_are_host_only_secure_and_never_shared(proxy, upstream):
    async with serving(gateway(proxy, upstream["endpoint"])) as gate:
        async with httpx.AsyncClient(trust_env=False) as browser_a, httpx.AsyncClient(trust_env=False) as browser_b:
            a, b = await asyncio.gather(
                browser_a.get(gate + "/cookies", headers={"Cookie": "app=browser-a"}),
                browser_b.get(gate + "/cookies", headers={"Cookie": "app=browser-b"}),
            )
            assert a.json()["cookie"] == "app=browser-a"
            assert b.json()["cookie"] == "app=browser-b"
            # No cookie jar in the shared transport may remember either response.
            clean = await browser_b.get(gate + "/echo/check")
            assert "cookie" not in clean.json()["headers"]
            assert "authorization" not in clean.json()["headers"]
    assert a.status_code == b.status_code == 201
    assert a.headers.get_list("cache-control") == ["private, no-store"]
    assert "expires" not in a.headers
    cookies = a.headers.get_list("set-cookie")
    assert len(cookies) == 2
    assert all("domain=" not in value.lower() and "secure" in value.lower() for value in cookies)
    assert cookies[0].startswith("app_session=private;")
    assert "httponly" in cookies[0].lower()
    assert cookies[1].startswith("theme=dark;")
    async with serving(gateway(proxy, upstream["endpoint"])) as other_app:
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(other_app + "/echo/other")
            assert "cookie" not in response.json()["headers"]


@pytest.mark.anyio
@pytest.mark.parametrize("public_origin", [PUBLIC, "http://spark-26af:3094"])
async def test_redirects_status_and_raw_compressed_body(proxy, upstream, public_origin):
    async with serving(gateway(proxy, upstream["endpoint"], public_origin=public_origin)) as gate:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
            for kind, expected in (("local", public_origin + "/editor?file=one#part"),
                                   ("network", public_origin + "/editor"),
                                   ("foreign", "https://elsewhere.example/editor")):
                response = await client.get(gate + "/redirect/" + kind)
                assert response.status_code == 307
                assert response.headers["location"] == expected
                assert "www-authenticate" not in response.headers
                assert "x-private" not in response.headers
            async with client.stream("GET", gate + "/compressed") as response:
                raw = b"".join([part async for part in response.aiter_raw()])
                assert response.headers["content-encoding"] == "gzip"
                assert gzip.decompress(raw) == b"raw payload"


@pytest.mark.anyio
@pytest.mark.parametrize("public_origin", [PUBLIC, "http://spark-26af:3094"])
async def test_upload_and_sse_are_incremental(proxy, upstream, public_origin):
    async with serving(gateway(proxy, upstream["endpoint"], public_origin=public_origin)) as gate:
        async with httpx.AsyncClient(trust_env=False) as client:
            async def upload():
                yield b"first"
                await upstream["upload_release"].wait()
                yield b"last"
            task = asyncio.create_task(client.post(gate + "/upload", content=upload()))
            try:
                await asyncio.wait_for(upstream["upload_started"].wait(), 2)
                assert not task.done()
                upstream["upload_release"].set()
                assert (await task).content == b"firstlast"
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            async with client.stream("GET", gate + "/stream") as response:
                chunks = response.aiter_raw()
                assert await asyncio.wait_for(anext(chunks), 2) == b"data: first\n\n"
                assert not upstream["stream_release"].is_set()
                upstream["stream_release"].set()
                assert await asyncio.wait_for(anext(chunks), 2) == b"data: last\n\n"


@pytest.mark.anyio
async def test_browser_disconnect_closes_stream_upstream(proxy, upstream):
    async with serving(gateway(proxy, upstream["endpoint"])) as gate:
        async with httpx.AsyncClient(trust_env=False) as client:
            async with client.stream("GET", gate + "/stream") as response:
                assert await anext(response.aiter_raw()) == b"data: first\n\n"
            await asyncio.wait_for(upstream["stream_closed"].wait(), 2)
            assert not upstream["stream_release"].is_set()


@pytest.mark.anyio
async def test_response_cancellation_and_unstarted_response_close(proxy, upstream):
    calls = []
    async with serving(gateway(proxy, upstream["endpoint"], calls=calls)) as gate:
        async with httpx.AsyncClient(trust_env=False) as client:
            async with client.stream("GET", gate + "/stream") as response:
                assert await anext(response.aiter_raw()) == b"data: first\n\n"
                calls[-1].cancel()  # The session registry cancels the same ASGI owner.
                await asyncio.wait_for(upstream["stream_closed"].wait(), 2)
    scope = {"type": "http", "method": "GET", "path": "/stream", "raw_path": b"/stream",
             "query_string": b"", "headers": []}
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    response = await proxy.http(Request(scope, receive), upstream["endpoint"], PUBLIC)
    assert response.status_code == 200
    assert not response._upstream.is_closed
    await proxy.close()
    assert response._upstream.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize("public_origin", [PUBLIC, "http://spark-26af:3094"])
async def test_websocket_binary_text_protocol_headers_and_disconnect(proxy, upstream, monkeypatch, public_origin):
    monkeypatch.setenv("WS_PROXY", "http://127.0.0.1:1")
    async with serving(gateway(proxy, upstream["endpoint"], basic=("private", "secret"), public_origin=public_origin)) as gate:
        async with websockets.connect(gate.replace("http:", "ws:") + "/socket", proxy=None,
                                      subprotocols=["other", "binary.app"], origin=public_origin,
                                      additional_headers={"Cookie": "app=browser; derate_session=admin; __Host-derate_app_session=gate",
                                                          "Authorization": "Bearer administrator",
                                                          "X-Forwarded-Host": "attacker"}) as connection:
            assert connection.subprotocol == "binary.app"
            expected_cookie = "ws_session=yes" + ("; Secure" if public_origin.startswith("https:") else "")
            assert connection.response.headers.get_all("Set-Cookie") == [expected_cookie]
            assert len(connection.response.headers.get_all("Date")) == 1
            assert len(connection.response.headers.get_all("Server")) == 1
            await connection.send("hello")
            assert await connection.recv() == "hello"
            await connection.send(b"\x00\xff\x80")
            assert await connection.recv() == b"\x00\xff\x80"
        await asyncio.wait_for(upstream["socket_closed"].wait(), 2)
    headers = upstream["seen"][-1]
    assert headers["origin"] == upstream["endpoint"]
    assert headers["host"] == upstream["endpoint"].removeprefix("http://")
    assert headers["cookie"] == "app=browser"
    assert headers["authorization"] == "Basic " + base64.b64encode(b"private:secret").decode()
    assert "x-forwarded-host" not in headers


@pytest.mark.anyio
async def test_websocket_owner_cancellation_closes_upstream(proxy, upstream):
    calls = []
    async with serving(gateway(proxy, upstream["endpoint"], calls=calls)) as gate:
        async with websockets.connect(gate.replace("http:", "ws:") + "/socket", proxy=None,
                                      subprotocols=["binary.app"]) as connection:
            calls[-1].cancel()
            await asyncio.wait_for(upstream["socket_closed"].wait(), 2)
            await asyncio.wait_for(connection.wait_closed(), 2)


@pytest.mark.anyio
async def test_websocket_redirect_never_dials_another_upstream(proxy, upstream):
    requests = []

    async def redirect(reader, writer):
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            target = upstream["endpoint"].replace("http:", "ws:") + "/socket"
            writer.write(("HTTP/1.1 302 Found\r\nLocation: " + target
                          + "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").encode())
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    redirector = await asyncio.start_server(redirect, "127.0.0.1", 0)
    port = redirector.sockets[0].getsockname()[1]
    async with redirector:
        async with serving(gateway(proxy, f"http://127.0.0.1:{port}", basic=("private", "secret"))) as gate:
            with pytest.raises(websockets.InvalidStatus):
                async with websockets.connect(gate.replace("http:", "ws:") + "/socket",
                                              subprotocols=["binary.app"], proxy=None):
                    pytest.fail("redirected WebSocket was admitted")
    assert len(requests) == 1
    assert b"Authorization: Basic " in requests[0] or b"authorization: Basic " in requests[0]
    assert upstream["seen"] == []


@pytest.mark.anyio
@pytest.mark.parametrize("headers", [
    [(b"connection", b"good, bad token")], [(b"cookie", b"app=value; malformed")],
    [(b"bad name", b"value")], [(b"x-test", b"bad\r\nvalue")],
    [(b"content-length", b"0"), (b"content-length", b"1")],
])
async def test_malformed_request_headers_fail_closed(proxy, upstream, headers):
    scope = {"type": "http", "method": "GET", "path": "/echo/check", "raw_path": b"/echo/check",
             "query_string": b"", "headers": headers}
    response = await proxy.http(Request(scope), upstream["endpoint"], PUBLIC)
    assert response.status_code == 400
    assert upstream["seen"] == []


@pytest.mark.anyio
async def test_malformed_upstream_cookie_fails_closed(proxy, upstream):
    async with serving(gateway(proxy, upstream["endpoint"])) as gate:
        async with httpx.AsyncClient(trust_env=False) as client:
            response = await client.get(gate + "/broken")
    assert response.status_code == 502
    assert "set-cookie" not in response.headers
