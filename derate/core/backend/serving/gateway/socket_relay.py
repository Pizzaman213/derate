"""Frame-only WebSocket adapters shared by inference and app relays.

Callers own handshakes, headers, policy, task cancellation and connection cleanup.
The pump copies text/binary frames without interpreting application protocols.
"""
from __future__ import annotations

import logging

from starlette.websockets import WebSocket, WebSocketDisconnect

# Keep the existing relay diagnostic category/message for log consumers.
log = logging.getLogger("gateway.realtime")


async def pump(source, sink, label: str) -> None:
    """Copy frames one way until either end goes, leaving cleanup to the caller."""
    try:
        while True:
            message = await source.receive()
            kind = message.get("type", "")
            if kind in ("websocket.disconnect", "websocket.close"):
                break
            if (text := message.get("text")) is not None:
                await sink.send(text)
            elif (data := message.get("bytes")) is not None:
                await sink.send(data)
    except (WebSocketDisconnect, RuntimeError):
        pass  # one side hung up; the other is closed by the caller
    except Exception:
        log.debug("realtime pump ended: %s", label, exc_info=True)


class ClientSide:
    """Adapt Starlette's WebSocket to the receive/send interface pump needs."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws

    async def receive(self) -> dict:
        return await self._ws.receive()

    async def send(self, payload) -> None:
        if isinstance(payload, bytes):
            await self._ws.send_bytes(payload)
        else:
            await self._ws.send_text(payload)


class UpstreamSide:
    """Adapt a websockets client connection to the same receive/send interface."""

    def __init__(self, conn) -> None:
        self._conn = conn

    async def receive(self) -> dict:
        frame = await self._conn.recv()
        if isinstance(frame, bytes):
            return {"type": "websocket.receive", "bytes": frame}
        return {"type": "websocket.receive", "text": frame}

    async def send(self, payload) -> None:
        await self._conn.send(payload)
