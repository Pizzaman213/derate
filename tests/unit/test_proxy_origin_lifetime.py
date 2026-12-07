"""Pool idle time begins after its final request, never during prefill."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from backend.serving.gateway import proxy as module
from backend.serving.gateway.proxy import UpstreamProxy
from backend.serving.gateway.settings import GatewaySettings
from backend.serving.gateway.stats import StatsRegistry
from tests.unit.test_gateway_runtime import _route_target


@pytest.mark.parametrize("stage", ["headers", "error", "first", "double", "body", "discard", "shutdown", "reap"])
def test_owned_origin_lifetime(monkeypatch, stage):
    async def run():
        clock = SimpleNamespace(now=1000.)
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock.now))
        entered, release, read_done = asyncio.Event(), asyncio.Event(), asyncio.Event()
        cleanup = asyncio.Event()
        closing = asyncio.Event()
        closed, finished = [], []
        def finish():
            assert stage == "headers" or read_done.is_set()
            finished.append(True)

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                try:
                    entered.set()
                    await release.wait()
                    yield b"data: [DONE]\n\n"
                finally:
                    cleanup.set()
                    await asyncio.sleep(.01)
                    read_done.set()

            async def aclose(self):
                assert read_done.is_set() or stage == "headers"
                closing.set()
                await asyncio.sleep(.01)
                closed.append(True)

        async def send(client, request, **kwargs):
            if stage == "headers":
                entered.set()
                await release.wait()
            return httpx.Response(500 if stage == "error" else 200, stream=Stream())

        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        proxy = UpstreamProxy(GatewaySettings(upstream_header_hold_s=0 if stage in
                              {"body", "discard", "shutdown", "reap"} else 1000))
        client = proxy.client_for("http://origin")
        task = asyncio.create_task(proxy.forward(
            selection=SimpleNamespace(target=_route_target(backend_url="http://origin")),
            path="/v1/completions", body={"model": "m"}, client_headers={}, api_key=None,
            stats=StatsRegistry(), streaming=True, count_tokens=False,
            on_finish=finish))
        body = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            if stage in {"body", "discard", "shutdown", "reap"}:
                attempt = await task
                entry = next(iter(proxy._open.values()))
                pending = entry.pending
                if stage == "body":
                    async def collect():
                        return b"".join([chunk async for chunk in attempt.response.body_iterator])
                    body = asyncio.create_task(collect())
                    await asyncio.sleep(0)
                else:
                    assert not entry.started
            clock.now += 301
            if stage in {"discard", "shutdown", "reap"}:
                if stage == "discard":
                    await attempt.discard()
                    await attempt.discard()
                elif stage == "reap":
                    await proxy._reap()
                else:
                    await proxy.stop()
                assert pending.done() and read_done.is_set()
            else:
                await proxy._reap()
                assert not client.is_closed
                if stage in {"headers", "first", "double", "error"}:
                    task.cancel()
                    if stage == "double":
                        await cleanup.wait()
                        task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                else:
                    body.cancel()
                    await closing.wait()
                    body.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await body
            assert finished == [True]
            assert client._active == 0
            if stage != "shutdown":
                await proxy._reap()
                assert not client.is_closed
                clock.now += 301
                await proxy._reap()
                assert client.is_closed
            assert len(closed) == (0 if stage == "headers" else 1)
        finally:
            task.cancel()
            await asyncio.gather(task, *([body] if body else []), return_exceptions=True)
            await proxy.stop()
    asyncio.run(run())


def test_concurrent_owners_release_once(monkeypatch):
    async def run():
        async def send(client, request, **kwargs):
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"))
        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        proxy = UpstreamProxy(GatewaySettings())
        client = proxy.client_for("http://origin")
        try:
            one, two = [await client.send(client.build_request("GET", "http://origin"),
                                          stream=True) for _ in range(2)]
            await one.aclose()
            await one.aclose()
            assert client._active == 1 and not client.idle(10000, 300, 0)
            await two.aclose()
            assert client._active == 0
            assert not client.idle(client._idle_since + 299, 300, 0)
            assert client.idle(client._idle_since + 300, 300, 0)
        finally:
            await proxy.stop()
    asyncio.run(run())
