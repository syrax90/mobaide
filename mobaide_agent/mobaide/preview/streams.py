"""One stream of the preview socket, with its credit windows.

Each direction of a stream starts with ``INITIAL_WINDOW`` bytes of credit.
``DATA`` payload bytes use credit, and the receiver returns it with ``WINDOW``
once it has passed the bytes on. So a slow browser or dev server holds at
most one window of bytes in this process, never the whole body.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import orjson

from .frames import (
    DATA,
    END,
    HEAD,
    INITIAL_WINDOW,
    MAX_DATA,
    RESET_BAD_REQUEST,
    RESET_FLOW_CONTROL,
    WINDOW,
    encode_frame,
    encode_window,
)
from .rewrites import Headers


class StreamReset(Exception):
    """End the stream with a ``RESET`` of this code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PreviewStream:
    def __init__(
        self,
        stream_id: int,
        grant_id: str,
        send_frame: Callable[[bytes], Awaitable[None]],
        touch: Callable[[], None],
    ) -> None:
        self.id = stream_id
        self.grant_id = grant_id
        self._send_frame = send_frame
        self._touch = touch
        self._send_credit = INITIAL_WINDOW
        self._credit_added = asyncio.Event()
        self._inbound: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._unreturned = 0
        self._end_received = False
        self._end_taken = False
        self.task: asyncio.Task[None] | None = None

    def on_data(self, payload: bytes) -> None:
        """A ``DATA`` frame of the relay. Raises StreamReset for a frame over
        the size limit or over the credit the relay has."""
        if self._end_received:
            raise StreamReset(RESET_BAD_REQUEST)
        if len(payload) > MAX_DATA:
            raise StreamReset(RESET_BAD_REQUEST)
        self._unreturned += len(payload)
        if self._unreturned > INITIAL_WINDOW:
            raise StreamReset(RESET_FLOW_CONTROL)
        self._touch()
        self._inbound.put_nowait(payload)

    def on_window(self, credit: int) -> None:
        self._send_credit += credit
        self._credit_added.set()

    def on_end(self) -> None:
        if not self._end_received:
            self._end_received = True
            self._inbound.put_nowait(None)

    async def receive(self) -> bytes | None:
        """The next ``DATA`` payload of the relay, or None after its ``END``."""
        if self._end_taken:
            return None
        payload = await self._inbound.get()
        if payload is None:
            self._end_taken = True
        return payload

    async def consumed(self, size: int) -> None:
        """Return credit for ``size`` bytes that went on to the dev server."""
        if size <= 0:
            return
        self._unreturned -= size
        await self._send_frame(encode_frame(WINDOW, self.id, encode_window(size)))

    async def send_head(
        self, status: int, headers: Headers, *, subprotocol: str | None = None
    ) -> None:
        head: dict[str, object] = {"status": status, "headers": [list(h) for h in headers]}
        if status == 101:
            head["subprotocol"] = subprotocol
        await self._send_frame(encode_frame(HEAD, self.id, orjson.dumps(head)))

    async def send_data(self, data: bytes) -> None:
        """Send ``data`` in pieces of at most ``MAX_DATA`` bytes, each when the
        relay has credit for it."""
        for offset in range(0, len(data), MAX_DATA):
            piece = data[offset:offset + MAX_DATA]
            while self._send_credit < len(piece):
                self._credit_added.clear()
                await self._credit_added.wait()
            self._send_credit -= len(piece)
            await self._send_frame(encode_frame(DATA, self.id, piece))
            self._touch()

    async def send_end(self) -> None:
        await self._send_frame(encode_frame(END, self.id))
