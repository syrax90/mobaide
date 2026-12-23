"""One stream of the preview socket, relay side, with its credit windows.

Each direction of a stream starts with ``INITIAL_WINDOW`` bytes of credit. The
relay sends a ``DATA`` frame only when its credit covers the whole frame, and
returns the agent's credit with ``WINDOW`` once it has passed the bytes on to
the browser. So a slow browser holds at most one window of a stream in the
relay, and a slow dev server holds the browser back instead of filling memory.
While the account of the stream is at its memory mark (preview/memory.py), the
credit stays here.

What waits for the agent is state of the stream, not a list of frames: one sum
of credit, one end, one reset. The writer of the socket asks for the frames
when it is free (``take_frames``), so an agent that does not read cannot make
the relay collect control frames.
"""
from __future__ import annotations

import asyncio
import re
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import orjson

from .frames import (
    DATA,
    END,
    FRAME_HEADER_SIZE,
    INITIAL_WINDOW,
    MAX_DATA,
    MAX_HEADER_BYTES,
    MAX_HEADERS,
    RESET,
    RESET_BAD_REQUEST,
    RESET_CANCELLED,
    RESET_CONNECT_FAILED,
    RESET_FLOW_CONTROL,
    RESET_GRANT_CLOSED,
    RESET_TOO_MANY_STREAMS,
    RESET_UPSTREAM_ERROR,
    WINDOW,
    encode_frame,
    encode_window,
    header_bytes,
)

if TYPE_CHECKING:
    from .memory import Account
    from .socket import AgentPreviewSocket

# Codes of the relay's own that end a stream; the agent gets ``cancelled``.
FAIL_SOCKET_CLOSED = "socket_closed"
FAIL_BUFFER_FULL = "buffer_full"
FAIL_BUSY = "busy"
FAIL_TOO_LARGE = "too_large"
FAIL_BUDGET = "budget_exceeded"
FAIL_CLIENT_GONE = "client_gone"
FAIL_ACCESS_REVOKED = "access_revoked"
FAIL_RELAY_FULL = "relay_full"
# DATA frames of one stream that wait for the browser.
MAX_WAITING_FRAMES = 8192
# Memory of a queued frame besides its bytes. Without it, frames of a few bytes
# would hold several times the bound they are counted against.
_FRAME_OVERHEAD = 64
# The same for a payload in an inbox or in a list of fragments.
_HELD_OVERHEAD = 128
_WIRE_CODES = frozenset({
    RESET_GRANT_CLOSED,
    RESET_CONNECT_FAILED,
    RESET_UPSTREAM_ERROR,
    RESET_FLOW_CONTROL,
    RESET_TOO_MANY_STREAMS,
    RESET_BAD_REQUEST,
    RESET_CANCELLED,
})

_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# Control characters other than tab. uvicorn refuses them in an HTTP response
# but not in a WebSocket handshake.
_BAD_VALUE_CHARS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
# 18 digits always fit the 64-bit integer that the proxies read them into.
_CONTENT_LENGTH = re.compile(r"[0-9]{1,18}")


class StreamFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Grant:
    """One entry of an agent's ``grants`` list."""

    agent_id: str
    grant_id: str
    label: str
    port: int


@dataclass(frozen=True)
class Head:
    status: int
    headers: list[tuple[str, str]]
    subprotocol: str | None


def parse_head(payload: bytes, *, upgrade: bool) -> Head:
    try:
        message = orjson.loads(payload)
    except orjson.JSONDecodeError:
        raise StreamFailed(RESET_BAD_REQUEST) from None
    if not isinstance(message, dict):
        raise StreamFailed(RESET_BAD_REQUEST)
    status = message.get("status")
    raw_headers = message.get("headers")
    if (
        not isinstance(status, int)
        or isinstance(status, bool)
        or not 200 <= status <= 599 and not (upgrade and status == 101)
        or not isinstance(raw_headers, list)
        or len(raw_headers) > MAX_HEADERS
    ):
        raise StreamFailed(RESET_BAD_REQUEST)
    headers: list[tuple[str, str]] = []
    for item in raw_headers:
        if not isinstance(item, list) or len(item) != 2:
            raise StreamFailed(RESET_BAD_REQUEST)
        name, value = item
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not _TOKEN.fullmatch(name)
            or _BAD_VALUE_CHARS.search(value)
        ):
            raise StreamFailed(RESET_BAD_REQUEST)
        headers.append((name, value))
    if header_bytes(headers) > MAX_HEADER_BYTES:
        raise StreamFailed(RESET_BAD_REQUEST)
    lengths = [value for name, value in headers if name.lower() == "content-length"]
    if len(lengths) > 1 or not all(_CONTENT_LENGTH.fullmatch(value) for value in lengths):
        raise StreamFailed(RESET_BAD_REQUEST)
    subprotocol = message.get("subprotocol")
    if subprotocol is not None and not (
        isinstance(subprotocol, str) and _TOKEN.fullmatch(subprotocol)
    ):
        raise StreamFailed(RESET_BAD_REQUEST)
    return Head(status, headers, subprotocol)


def queue_size(frame: bytes) -> int:
    """What an ``OPEN`` or ``DATA`` frame counts while it waits for the agent."""
    return len(frame) + _FRAME_OVERHEAD


def held_size(payload: bytes) -> int:
    """What a payload counts while the relay holds it (preview/memory.py)."""
    return len(payload) + _HELD_OVERHEAD


class RelayStream:
    def __init__(
        self,
        stream_id: int,
        grant: Grant,
        account: "Account",
        socket: "AgentPreviewSocket",
        *,
        open_frame: bytes,
        upgrade: bool,
    ) -> None:
        self.id = stream_id
        self.grant = grant
        self.account = account
        self.upgrade = upgrade
        self._socket = socket
        self._send_credit = INITIAL_WINDOW
        # Grows while the agent takes data: the bytes that the writer took for it,
        # and the credit that it returned for bytes that the dev server took.
        self.progress = 0
        # The agent sent its ``END``, or the stream failed.
        self.ended = asyncio.Event()
        # Nobody takes the answers of the dev server any more.
        self.browser_left = False
        self._credit_added = asyncio.Event()
        self._unreturned = 0
        self._inbox: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        # The inbox, and the payload that ``next_event`` gave out last.
        self._inbox_held = account.hold()
        self._given_out = 0
        # Credit that waits for the account to have room.
        self._credit_kept = 0
        self.in_message = False
        self._message_has_credit = False
        self._head_seen = False
        self._end_received = False
        self._end_sent = False
        # What waits for the agent.
        self._open_frame: bytes | None = open_frame
        self._data: deque[bytes] = deque()
        self._queued = account.hold(for_agent=True)
        self._queued.add(queue_size(open_frame))
        self._credit_due = 0
        self._end_due = False
        self._reset_due: str | None = None
        # The writer took the ``OPEN``. Before that the agent cannot know the ID.
        self.opened = False
        self.failed: str | None = None
        self.closed = False
        account.streams.add(self)

    @property
    def has_frames(self) -> bool:
        return bool(
            self._open_frame
            or self._data
            or self._credit_due
            or self._end_due
            or self._reset_due
        )

    def take_frames(self) -> tuple[list[bytes], int]:
        """The frames of one turn at the socket, and what they counted in its
        queue. Credit goes with a frame of the other kinds, so neither can hold
        the other back."""
        if self._open_frame is not None:
            frame, self._open_frame = self._open_frame, None
            self.opened = True
            return [frame], queue_size(frame)
        frames: list[bytes] = []
        size = 0
        if self._credit_due:
            frames.append(encode_frame(WINDOW, self.id, encode_window(self._credit_due)))
            # Not before: an agent has no credit that it was not sent.
            self._unreturned -= self._credit_due
            self._credit_due = 0
        if self._data:
            frame = self._data.popleft()
            frames.append(frame)
            size = queue_size(frame)
            self.progress += len(frame) - FRAME_HEADER_SIZE
        elif self._end_due:
            self._end_due = False
            frames.append(encode_frame(END, self.id))
        elif self._reset_due is not None:
            frames.append(encode_frame(RESET, self.id, orjson.dumps({"code": self._reset_due})))
            self._reset_due = None
        return frames, size

    def _drop_frames(self) -> None:
        dropped = [*self._data]
        if self._open_frame is not None:
            dropped.append(self._open_frame)
        self._open_frame = None
        self._data.clear()
        self._credit_due = 0
        self._end_due = False
        self.release(sum(queue_size(frame) for frame in dropped))

    def release(self, size: int) -> None:
        """``OPEN`` and ``DATA`` frames of this size left the queue to the agent."""
        self._socket.release(size)
        self._queued.remove(size)

    def on_head(self, payload: bytes) -> None:
        if self._head_seen:
            raise StreamFailed(RESET_BAD_REQUEST)
        head = parse_head(payload, upgrade=self.upgrade)
        self._head_seen = True
        self._inbox.put_nowait(("head", head))

    def on_data(self, payload: bytes) -> None:
        if not self._head_seen or self._end_received or len(payload) > MAX_DATA:
            raise StreamFailed(RESET_BAD_REQUEST)
        if not payload:
            # Uses no credit, so it must not wait here. An upgraded stream
            # needs the flag byte.
            if self.upgrade:
                raise StreamFailed(RESET_BAD_REQUEST)
            return
        self._unreturned += len(payload)
        if self._unreturned > INITIAL_WINDOW:
            raise StreamFailed(RESET_FLOW_CONTROL)
        # Credit counts bytes, not frames: this bounds the cost of many tiny
        # frames while the browser does not read.
        if self._inbox.qsize() >= MAX_WAITING_FRAMES:
            raise StreamFailed(RESET_FLOW_CONTROL)
        self._inbox.put_nowait(("data", payload))
        self._inbox_held.add(held_size(payload))

    def on_window(self, credit: int) -> None:
        self._send_credit += credit
        self.progress += credit
        self._credit_added.set()

    def on_end(self) -> None:
        if not self._head_seen or self._end_received:
            raise StreamFailed(RESET_BAD_REQUEST)
        self._end_received = True
        self._inbox.put_nowait(("end", None))
        self.ended.set()

    def on_reset(self, payload: bytes) -> None:
        code = RESET_CANCELLED
        try:
            message = orjson.loads(payload)
        except orjson.JSONDecodeError:
            message = None
        if isinstance(message, dict) and message.get("code") in _WIRE_CODES:
            code = message["code"]
        self.fail(code, notify_agent=False)

    def fail(self, code: str, *, notify_agent: bool = True) -> None:
        """End the stream with ``code``. The agent gets a ``RESET`` in place of
        all that waits for it, unless it ended the stream itself or never got
        the ``OPEN``."""
        if self.failed is not None or self.closed:
            return
        self.failed = code
        # First: what the stream frees below could give out its own credit.
        self.account.forget(self)
        both_ended = self._end_received and self._end_sent and not self._data
        if not (notify_agent and both_ended):
            self._drop_frames()
            if notify_agent and self.opened:
                self._reset_due = code if code in _WIRE_CODES else RESET_CANCELLED
        self._socket.schedule(self)
        self._inbox.put_nowait(("reset", code))
        self._credit_added.set()
        self.ended.set()

    def drop(self, code: str) -> None:
        """``fail``, also for what already waits for the browser."""
        self._empty_inbox()
        if self.failed is not None:
            # The reader may still wait for the reset that was there.
            self._inbox.put_nowait(("reset", self.failed))
        self.fail(code)

    def _empty_inbox(self) -> None:
        while not self._inbox.empty():
            self._inbox.get_nowait()
        self._inbox_held.clear()
        self._given_out = 0

    async def next_event(self) -> tuple[str, Any]:
        """``("head", Head)``, ``("data", bytes)`` or ``("end", None)``. Raises
        StreamFailed once the stream failed."""
        self._inbox_held.remove(self._given_out)
        self._given_out = 0
        if self.failed is not None and self._inbox.empty():
            raise StreamFailed(self.failed)
        kind, value = await self._inbox.get()
        if kind == "reset":
            raise StreamFailed(value)
        if kind == "data":
            self._given_out = held_size(value)
        return kind, value

    async def send_data(self, payload: bytes) -> None:
        """One ``DATA`` frame, once the credit covers all of it and the queue
        to the agent has room."""
        while self._send_credit < len(payload):
            if self.failed is not None:
                raise StreamFailed(self.failed)
            self._credit_added.clear()
            await self._credit_added.wait()
        frame = encode_frame(DATA, self.id, payload)
        size = queue_size(frame)
        await self._socket.reserve(size)
        self._queued.add(size)
        if self.failed is not None:
            self.release(size)
            raise StreamFailed(self.failed)
        self._send_credit -= len(payload)
        self._data.append(frame)
        self._socket.schedule(self)

    def send_end(self) -> None:
        if self._end_sent or self.failed is not None:
            return
        self._end_sent = True
        self._end_due = True
        self._socket.schedule(self)

    def returned(self, count: int, *, in_message: bool = False) -> None:
        """Give back credit for ``count`` bytes that went on to the browser, or
        that a WebSocket message which is still coming keeps here (``in_message``).

        At the mark of the account the credit waits there. Not for a message that
        already got some: it frees what it holds only when it is complete."""
        if count <= 0 or self.failed is not None:
            return
        self._credit_kept += count
        self.in_message = in_message
        if self.account.full and not self._message_has_credit:
            self.account.withhold(self)
        else:
            self.give_credit()

    def dropped(self, count: int) -> None:
        """Give back credit for bytes that go nowhere. They hold no memory, so it
        does not wait at the mark of the account."""
        if self.failed is not None:
            return
        self._credit_kept += count
        self.account.forget(self)
        self.give_credit()

    def message_complete(self) -> None:
        """The message that was coming is all here. Its credit stays until the
        browser took it (``returned``), and others can have their turn."""
        self.in_message = False
        self._message_has_credit = False
        self.account.forget(self)

    def give_credit(self) -> None:
        self._message_has_credit = self.in_message
        self._credit_due += self._credit_kept
        self._credit_kept = 0
        self._socket.schedule(self)

    def close(self) -> None:
        """Forget the stream: later frames of the agent for it are dropped."""
        if not self.closed:
            self.closed = True
            # Its last frame may still wait for a turn: keep no unread bytes with it.
            self._empty_inbox()
            self.account.streams.discard(self)
            self._socket.forget(self)
