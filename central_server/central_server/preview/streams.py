"""One stream of the preview socket, relay side, with its credit windows.

Each direction of a stream starts with ``INITIAL_WINDOW`` bytes of credit. The
relay sends a ``DATA`` frame only when its credit covers the whole frame, and
returns the agent's credit with ``WINDOW`` once it has passed the bytes on to
the browser. So a slow browser holds at most one window of a stream in the
relay, and a slow dev server holds the browser back instead of filling memory.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import orjson

from .frames import (
    DATA,
    END,
    INITIAL_WINDOW,
    MAX_DATA,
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
)

if TYPE_CHECKING:
    from .socket import AgentPreviewSocket

# Codes of the relay's own that end a stream; the agent gets ``cancelled``.
FAIL_SOCKET_CLOSED = "socket_closed"
FAIL_BUFFER_FULL = "buffer_full"
FAIL_TOO_LARGE = "too_large"
FAIL_BUDGET = "budget_exceeded"
FAIL_CLIENT_GONE = "client_gone"
FAIL_ACCESS_REVOKED = "access_revoked"
# DATA frames of one stream that wait for the browser.
MAX_WAITING_FRAMES = 8192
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
_MAX_HEAD_HEADERS = 256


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
        or len(raw_headers) > _MAX_HEAD_HEADERS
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
    lengths = [value for name, value in headers if name.lower() == "content-length"]
    if len(lengths) > 1 or not all(_CONTENT_LENGTH.fullmatch(value) for value in lengths):
        raise StreamFailed(RESET_BAD_REQUEST)
    subprotocol = message.get("subprotocol")
    if subprotocol is not None and not (
        isinstance(subprotocol, str) and _TOKEN.fullmatch(subprotocol)
    ):
        raise StreamFailed(RESET_BAD_REQUEST)
    return Head(status, headers, subprotocol)


class RelayStream:
    def __init__(
        self,
        stream_id: int,
        grant: Grant,
        user_id: str,
        socket: "AgentPreviewSocket",
        *,
        upgrade: bool,
    ) -> None:
        self.id = stream_id
        self.grant = grant
        self.user_id = user_id
        self.upgrade = upgrade
        self._socket = socket
        self._send_credit = INITIAL_WINDOW
        self._credit_added = asyncio.Event()
        self._unreturned = 0
        self._inbox: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._head_seen = False
        self._end_received = False
        self._end_sent = False
        self.failed: str | None = None
        self.closed = False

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

    def on_window(self, credit: int) -> None:
        self._send_credit += credit
        self._credit_added.set()

    def on_end(self) -> None:
        if not self._head_seen or self._end_received:
            raise StreamFailed(RESET_BAD_REQUEST)
        self._end_received = True
        self._inbox.put_nowait(("end", None))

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
        """End the stream with ``code``; the agent gets a ``RESET`` unless it
        ended the stream itself."""
        if self.failed is not None or self.closed:
            return
        self.failed = code
        if notify_agent and not (self._end_received and self._end_sent):
            wire = code if code in _WIRE_CODES else RESET_CANCELLED
            self._socket.enqueue_control(
                encode_frame(RESET, self.id, orjson.dumps({"code": wire}))
            )
        self._inbox.put_nowait(("reset", code))
        self._credit_added.set()

    async def next_event(self) -> tuple[str, Any]:
        """``("head", Head)``, ``("data", bytes)`` or ``("end", None)``. Raises
        StreamFailed once the stream failed."""
        if self.failed is not None and self._inbox.empty():
            raise StreamFailed(self.failed)
        kind, value = await self._inbox.get()
        if kind == "reset":
            raise StreamFailed(value)
        return kind, value

    async def send_data(self, payload: bytes) -> None:
        """One ``DATA`` frame, once the credit covers all of it."""
        while self._send_credit < len(payload):
            if self.failed is not None:
                raise StreamFailed(self.failed)
            self._credit_added.clear()
            await self._credit_added.wait()
        if self.failed is not None:
            raise StreamFailed(self.failed)
        self._send_credit -= len(payload)
        if not self._socket.enqueue_data(encode_frame(DATA, self.id, payload)):
            self.fail(FAIL_BUFFER_FULL)
            raise StreamFailed(FAIL_BUFFER_FULL)

    def send_end(self) -> None:
        if self._end_sent or self.failed is not None:
            return
        self._end_sent = True
        self._socket.enqueue_control(encode_frame(END, self.id))

    def returned(self, count: int) -> None:
        """Give back credit for ``count`` bytes that went on to the browser."""
        if count <= 0 or self.failed is not None:
            return
        self._unreturned -= count
        self._socket.enqueue_control(encode_frame(WINDOW, self.id, encode_window(count)))

    def close(self) -> None:
        """Forget the stream: later frames of the agent for it are dropped."""
        if not self.closed:
            self.closed = True
            self._socket.forget(self)
