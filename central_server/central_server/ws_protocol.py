"""uvicorn's WebSocket protocol, with what ASGI cannot say about a connection.

An ASGI app cannot see that a message waits for it or that the peer took what
was sent, and it cannot drop a connection. uvicorn's own close does not free the
write buffer of a peer that keeps the connection open and does not read, also
after its ping timeout: the transport closes only once the buffer is empty.
"""
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.types import Message
    from uvicorn._types import ASGIReceiveEvent
    from websockets.frames import Frame

# Key of the Connection in scope["extensions"].
CONNECTION = "mobaide.connection"
# Key of a received text message whose ``bytes`` hold its UTF-8.
UTF8 = "mobaide.utf8"
# A closing connection whose peer takes nothing for this long is dropped.
STALL_SECONDS = 10.0
# uvicorn keeps each fragment of a message as an object of its own, and an
# empty one does not count in ws_max_size. Browsers and WebSocket libraries
# send fragments of many KiB.
MAX_FRAGMENTS = 65536
# Answers to pings that wait for a peer that does not read. uvicorn has no limit.
MAX_UNREAD_PONGS = 1024 * 1024
# Memory of a waiting message or fragment besides its bytes.
_UNREAD_OVERHEAD = 256


def _with_utf8(message: Message) -> Message:
    text = message.get("text")
    if text is None:
        return message
    return {"type": message["type"], "bytes": text.encode("utf-8"), UTF8: True}


def _unread_size(message: Message) -> int:
    if message["type"] != "websocket.receive":
        return 0
    return len(message.get("bytes") or message.get("text") or b"") + _UNREAD_OVERHEAD


class _MessageQueue(asyncio.Queue["Message"]):
    def __init__(self) -> None:
        super().__init__()
        self._filled = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.unread = 0
        self._utf8 = False

    def _put(self, item: Message) -> None:
        if item["type"] == "websocket.disconnect":
            self.disconnected.set()
        if self._utf8:
            item = _with_utf8(item)
        self.unread += _unread_size(item)
        super()._put(item)
        self._filled.set()

    def _get(self) -> Message:
        item = super()._get()
        self.unread -= _unread_size(item)
        return item

    def keep_utf8(self) -> None:
        self._utf8 = True
        for _ in range(self.qsize()):
            self._put(self._get())

    async def peek(self) -> Message:
        while self.empty():
            self._filled.clear()
            await self._filled.wait()
        return self._queue[0]


class Connection:
    """The transport side of one WebSocket."""

    def __init__(self, protocol: RelayWebSocketProtocol) -> None:
        self._protocol = protocol

    def keep_utf8(self) -> None:
        """Give out text messages as bytes with the ``UTF8`` key. As ``str``, one
        emoji makes a waiting text up to four times as large."""
        self._protocol.queue.keep_utf8()

    async def peek(self) -> Message:
        """The message that the next ``receive`` returns. uvicorn reads nothing
        more from the peer until that call."""
        return await self._protocol.queue.peek()

    def count_unread(self, count: Callable[[int], None] | None) -> None:
        """Call ``count`` with each change of the bytes that uvicorn holds of the
        peer's messages: those that wait here, and one that is still coming.
        None ends that, and takes back what was counted."""
        self._protocol.count_unread(count)

    async def left(self) -> None:
        """Wait until the peer left, also with messages that still wait here."""
        await self._protocol.queue.disconnected.wait()

    @property
    def unsent(self) -> int:
        """Bytes that the peer's side of the connection did not take yet."""
        return self._protocol.transport.get_write_buffer_size()

    async def sent(self, *, closing: bool = False) -> None:
        """Wait until nothing is unsent, or the connection is gone. With
        ``closing``, or once uvicorn closes it, a peer that takes nothing for
        ``STALL_SECONDS`` loses the connection."""
        protocol = self._protocol
        if protocol.disconnected:
            return
        # By default the transport says so with up to 16 KiB left, which keep
        # the whole message in memory.
        protocol.transport.set_write_buffer_limits(high=0)
        while not protocol.writable.is_set():
            before = self.unsent
            try:
                async with asyncio.timeout(STALL_SECONDS):
                    await protocol.writable.wait()
            except TimeoutError:
                if (closing or protocol.transport.is_closing()) and self.unsent >= before:
                    self.abort()

    def abort(self) -> None:
        """Drop the connection and all that is unsent."""
        self._protocol.transport.abort()


class RelayWebSocketProtocol(WebSocketsSansIOProtocol):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.queue: _MessageQueue = _MessageQueue()
        self._unread_pongs = 0
        # Bytes of the message that is coming, without its first fragment.
        self._later_fragments = 0
        self._unread = 0
        self._count: Callable[[int], None] | None = None

    def count_unread(self, count: Callable[[int], None] | None) -> None:
        if self._count is not None:
            self._count(-self._unread)
        self._unread = 0
        self._count = count
        self._note_unread()

    def _note_unread(self) -> None:
        if self._count is None:
            return
        unread = self.queue.unread + len(self.conn.reader.buffer)
        if self.frames:
            unread += len(self.frames[0]) + self._later_fragments
            unread += len(self.frames) * _UNREAD_OVERHEAD
        if unread != self._unread:
            change = unread - self._unread
            self._unread = unread
            self._count(change)

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        self._note_unread()

    async def receive(self) -> ASGIReceiveEvent:
        message = await super().receive()
        self._note_unread()
        return message

    def send_receive_event_to_app(self) -> None:
        super().send_receive_event_to_app()
        self._later_fragments = 0

    async def run_asgi(self) -> None:
        extensions = self.scope["extensions"]
        extensions[CONNECTION] = Connection(self)
        try:
            await super().run_asgi()
        finally:
            # Nobody reads these any more, and the connection can outlive the
            # app. The entry would keep this object in a reference cycle.
            while not self.queue.empty():
                self.queue.get_nowait()
            del extensions[CONNECTION]
            # uvicorn stops its pings when it closes, so no timeout follows.
            self._drop_when_stalled()

    def handle_cont(self, event: Frame) -> None:
        if self.transport.is_closing():
            return
        if len(self.frames) < MAX_FRAGMENTS:
            self._later_fragments += len(event.data)
            super().handle_cont(event)
            return
        self.frames = []
        self.conn.fail(1009, "too many fragments")
        if self.conn.close_sent is None:
            # The client did not wait for the handshake: no WebSocket to close.
            self.transport.abort()
        else:
            self.handle_parser_exception()

    def handle_ping(self) -> None:
        pong = b"".join(self.conn.data_to_send())
        if not self.writable.is_set():
            self._unread_pongs += len(pong)
            if self._unread_pongs > MAX_UNREAD_PONGS:
                self.transport.abort()
                return
        self.transport.write(pong)

    def resume_writing(self) -> None:
        self._unread_pongs = 0
        super().resume_writing()

    def keepalive_timeout(self) -> None:
        super().keepalive_timeout()
        self._drop_when_stalled()

    def _drop_when_stalled(self, before: int | None = None) -> None:
        if self.disconnected:
            return
        unsent = self.transport.get_write_buffer_size()
        if before is not None and unsent >= before:
            self.transport.abort()
        else:
            self.loop.call_later(STALL_SECONDS, self._drop_when_stalled, unsent)
