"""A WebSocket man-in-the-middle between a device and the relay.

It stands for a relay that tampers with a secure connection: the device
connects here, and this proxy opens the same route on the real relay. A test
gives a ``tamper`` hook that changes, repeats or drops binary frames, or a
``reroute`` hook that sends the connection to a different relay route.
"""
from __future__ import annotations

import asyncio
from typing import Callable

import websockets
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

TO_AGENT = "to_agent"
TO_DEVICE = "to_device"

# (direction, index of the binary frame in that direction, frame) -> the
# frames to forward in its place. Frame 0 is the handshake message and
# frame 1 the open request or the open result; records follow.
Tamper = Callable[[str, int, bytes], list[bytes]]

# Codes that a close frame may not carry (RFC 6455, 7.4.1).
_UNSENDABLE_CLOSE_CODES = frozenset({1005, 1006, 1015})


def _forward_unchanged(_direction: str, _index: int, frame: bytes) -> list[bytes]:
    return [frame]


class HostileRelay:
    """Serve ``ws_base`` on loopback and pipe each connection to ``upstream_ws_base``."""

    def __init__(
        self,
        upstream_ws_base: str,
        tamper: Tamper | None = None,
        *,
        reroute: Callable[[str], str] | None = None,
    ) -> None:
        self._upstream = upstream_ws_base.rstrip("/")
        self._tamper = tamper or _forward_unchanged
        # Maps the path and query that the device asked for to the one that
        # this proxy opens on the relay.
        self._reroute = reroute or (lambda path: path)
        self._server = None
        self.ws_base = ""

    async def __aenter__(self) -> "HostileRelay":
        self._server = await serve(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.ws_base = f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *_exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, device) -> None:
        try:
            agent_side = await connect(
                self._upstream + self._reroute(device.request.path)
            )
        except websockets.WebSocketException:
            await device.close(1011)
            return
        await asyncio.gather(
            self._pump(device, agent_side, TO_AGENT),
            self._pump(agent_side, device, TO_DEVICE),
        )

    async def _pump(self, source, sink, direction: str) -> None:
        index = 0
        try:
            async for frame in source:
                if isinstance(frame, str):
                    await sink.send(frame)
                    continue
                for forwarded in self._tamper(direction, index, frame):
                    await sink.send(forwarded)
                index += 1
        except websockets.ConnectionClosed:
            pass
        # Pass the close on with its code, as an honest relay does.
        code = source.close_code or 1000
        if code in _UNSENDABLE_CLOSE_CODES:
            code = 1011
        await sink.close(code, source.close_reason or "")
