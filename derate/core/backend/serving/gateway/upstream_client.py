"""Keep an origin pool owned from send/header wait through response closure."""
import asyncio
from collections.abc import Callable

import httpx

from .settings import GatewaySettings


class _OwnedStream(httpx.AsyncByteStream):
    def __init__(self, stream: httpx.AsyncByteStream, release: Callable[[], None]):
        self._stream, self._release = stream, release
        self._closing: asyncio.Task | None = None

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        if self._closing is None:
            self._closing = asyncio.create_task(self._close())
        await join_cleanup(self._closing)

    async def _close(self) -> None:
        try:
            await self._stream.aclose()
        finally:
            self._release()


class OriginClient(httpx.AsyncClient):
    """httpx owns connections; this counter only guards janitor eligibility."""

    def __init__(self, settings: GatewaySettings, *, clock: Callable[[], float]):
        super().__init__(
            timeout=httpx.Timeout(connect=settings.upstream_connect_timeout_s,
                                 read=settings.upstream_read_timeout_s,
                                 write=settings.upstream_connect_timeout_s,
                                 pool=settings.upstream_connect_timeout_s),
            limits=httpx.Limits(max_connections=settings.upstream_per_origin_limit,
                               max_keepalive_connections=settings.upstream_per_origin_limit),
            # Error-body redaction requires uncompressed bytes.
            headers={"accept-encoding": "identity"},
        )
        self._clock, self._active, self._idle_since = clock, 0, clock()

    def idle(self, now: float, idle_s: float, last_used: float) -> bool:
        return not self._active and now - max(last_used, self._idle_since) >= idle_s

    def _release(self) -> None:
        self._active -= 1
        if not self._active:
            self._idle_since = self._clock()

    async def send(self, request: httpx.Request, *, stream: bool = False, **kwargs) -> httpx.Response:
        # No await between acquisition and send: header waits own the pool too.
        self._active += 1
        try:
            response = await super().send(request, stream=stream, **kwargs)
        except BaseException:
            self._release()
            raise
        if stream:
            response.stream = _OwnedStream(response.stream, self._release)
        else:
            self._release()  # httpx already read and closed the response
        return response


async def join_cleanup(task: asyncio.Task) -> None:
    """Finish one shielded cleanup before propagating any repeated cancellation."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError
