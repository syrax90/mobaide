"""``/ws/agent-preview``: the agent's preview socket, relay side.

A second WebSocket of the agent that carries only preview streams, so a page
that loads megabytes never holds back terminal or chat traffic on the tunnel.
The relay accepts it only from an agent whose live tunnel offered ``preview``,
keeps one per agent, and closes it with that tunnel. A strict agent dials it
only with its user's consent. See PROTOCOL.md, "Dev-server preview".

Each message in either direction counts in the daily budget of the agent's owner,
here and nowhere else. The owner loses the socket when the budget is used up.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Any

import orjson
from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from ..ws_origin import enforce_ws_origin
from ..ws_protocol import STALL_SECONDS
from .frames import (
    DATA,
    END,
    FRAME_HEADER_SIZE,
    HEAD,
    OPEN,
    RESET,
    RESET_BAD_REQUEST,
    WINDOW,
    decode_frame,
    decode_window,
    encode_frame,
)
from .streams import (
    FAIL_BUDGET,
    FAIL_SOCKET_CLOSED,
    Grant,
    RelayStream,
    StreamFailed,
    queue_size,
)

if TYPE_CHECKING:
    from .memory import Account
    from .service import PreviewService

logger = logging.getLogger(__name__)

router = APIRouter()

AUTH_TIMEOUT = 10.0
SILENCE_TIMEOUT = 90.0
_WATCH_STEP = 5.0
# OPEN and DATA frames waiting to go to one agent. Credit bounds the DATA of each
# stream to one window; this bounds the sum, and a frame without room waits. The
# other frames need no limit: each stream holds at most one of a kind.
MAX_QUEUED_BYTES = 8 * 1024 * 1024
# The largest frame an agent sends is a HEAD with its headers.
MAX_AGENT_MESSAGE = 1024 * 1024
# The largest text message it sends is the list of its 8 grants.
MAX_AGENT_TEXT = 64 * 1024
_AGENT_FRAMES = frozenset({HEAD, DATA, WINDOW, END, RESET})
# uvicorn sends a close only when its write buffer has room, which an agent
# that does not read never gives.
CLOSE_TIMEOUT = 5.0
# A frame that no correct agent sends, a used-up budget, or a blocked account.
WS_CLOSE_POLICY = 1008
WS_CLOSE_AUTH_FAILED = 4001
WS_CLOSE_REPLACED = 4011
# No live tunnel that offers previews, or that tunnel closed or was replaced.
WS_CLOSE_TUNNEL_GONE = 4012
WS_CLOSE_STRICT = 4013
_AUTH_OK = json.dumps({"type": "auth_ok"})
_PING = json.dumps({"type": "ping"})


def _size(message: str | bytes) -> int:
    return len(message if isinstance(message, bytes) else message.encode("utf-8"))


class AgentPreviewSocket:
    def __init__(
        self,
        *,
        agent_id: str,
        owner_user_id: str,
        tunnel_conn_id: str,
        websocket: WebSocket,
        service: "PreviewService",
        ping_interval: float,
    ) -> None:
        self.agent_id = agent_id
        self.owner_user_id = owner_user_id
        self.tunnel_conn_id = tunnel_conn_id
        self._websocket = websocket
        self._service = service
        self._ping_interval = max(1.0, ping_interval)
        # Streams with frames for the agent, each once, in the order of their
        # turns. A new stream goes last, so ``OPEN`` frames leave in ID order.
        self._ready: dict[RelayStream, None] = {}
        self._ping_due = False
        self._wake = asyncio.Event()
        self._sending_since: float | None = None
        self._queued = 0
        self._room = asyncio.Event()
        # Its holder is the next to get room.
        self._entering = asyncio.Lock()
        # Unfinished WebSocket messages of this agent's upgraded streams
        # (preview/host.py caps the sum).
        self.ws_buffered = 0
        self._streams: dict[int, RelayStream] = {}
        self._next_id = 1
        # The highest ID that the agent can know: ``OPEN`` frames leave in ID order.
        self._last_opened = 0
        self._last_seen = time.monotonic()
        self._close_code = 1000
        self._close_reason = ""
        # What the streams and the waiting frames fail with once the socket ends.
        self._failure = FAIL_SOCKET_CLOSED
        self._stop = asyncio.Event()

    @property
    def stream_count(self) -> int:
        return len(self._streams)

    @property
    def closing(self) -> bool:
        return self._stop.is_set()

    async def open_stream(
        self, grant: Grant, account: "Account", request: dict[str, Any]
    ) -> RelayStream:
        """Register a stream and queue its ``OPEN``, once the queue has room."""
        # The lock keeps the order, and only its holder has the frame encoded.
        async with self._entering:
            frame = encode_frame(OPEN, self._next_id, orjson.dumps(request))
            await self._take_room(queue_size(frame))
            stream = RelayStream(
                self._next_id,
                grant,
                account,
                self,
                open_frame=frame,
                upgrade=bool(request.get("upgrade")),
            )
            self._next_id += 1
            self._streams[stream.id] = stream
            self.schedule(stream)
            self._service.note_stream_opened()
            return stream

    def forget(self, stream: RelayStream) -> None:
        if self._streams.get(stream.id) is stream:
            del self._streams[stream.id]

    def streams_of(self, grant_ids: set[str]) -> list[RelayStream]:
        return [s for s in self._streams.values() if s.grant.grant_id in grant_ids]

    def schedule(self, stream: RelayStream) -> None:
        """Give the stream a turn at the writer, or take it out when nothing of
        it waits any more."""
        if stream.has_frames:
            self._ready.setdefault(stream)
            self._wake.set()
        else:
            self._ready.pop(stream, None)

    async def reserve(self, size: int) -> None:
        """Count a ``DATA`` frame once the queue has room for it, in the order
        of the calls. Raises StreamFailed when the socket closes."""
        async with self._entering:
            await self._take_room(size)

    async def _take_room(self, size: int) -> None:
        while not self._stop.is_set() and self._queued + size > MAX_QUEUED_BYTES:
            self._room.clear()
            await self._room.wait()
        if self._stop.is_set():
            raise StreamFailed(self._failure)
        self._queued += size

    def release(self, size: int) -> None:
        self._queued -= size
        self._room.set()

    def close(
        self, code: int = 1000, reason: str = "", *, failure: str = FAIL_SOCKET_CLOSED
    ) -> None:
        """End the socket, and its streams at once with ``failure``."""
        if self._stop.is_set():
            return
        self._close_code = code
        self._close_reason = reason
        self._failure = failure
        self._stop.set()
        self._room.set()
        self._fail_streams()

    def _fail_streams(self) -> None:
        for stream in list(self._streams.values()):
            stream.fail(self._failure, notify_agent=False)

    async def run(self) -> None:
        tasks = {
            asyncio.create_task(self._reader(), name=f"preview-reader-{self.agent_id}"),
            asyncio.create_task(self._writer(), name=f"preview-writer-{self.agent_id}"),
            asyncio.create_task(self._pinger(), name=f"preview-pinger-{self.agent_id}"),
            asyncio.create_task(self._watchdog(), name=f"preview-watchdog-{self.agent_id}"),
            asyncio.create_task(self._stop.wait(), name=f"preview-stop-{self.agent_id}"),
        }
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._stop.set()
            self._room.set()
            stalled = (
                self._sending_since is not None
                and time.monotonic() - self._sending_since > STALL_SECONDS
            )
            for task in tasks:
                task.cancel()
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, Exception):
                    logger.error(
                        "preview.socket_failed agent_id=%s error=%s",
                        self.agent_id,
                        type(result).__name__,
                    )
            if stalled:
                # Counted here: uvicorn's ping timeout mostly comes before the
                # one of the watchdog.
                logger.warning("preview.socket_stalled agent_id=%s", self.agent_id)
                self._service.note_socket_stalled()
            self._fail_streams()
            self._streams.clear()
            await _safe_close(self._websocket, self._close_code, self._close_reason)

    async def _reader(self) -> None:
        try:
            while not self.closing:
                message = await self._websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return
                self._last_seen = time.monotonic()
                data = message.get("bytes")
                if data is None:
                    data = message["text"]
                size = _size(data)
                self._service.note_received(self.owner_user_id, size)
                if isinstance(data, bytes):
                    self._on_frame(data)
                else:
                    self._on_text(data, size)
                # After the frame: the last bytes of a response still complete it.
                await self._check_budget()
        except WebSocketDisconnect:
            return

    async def _check_budget(self) -> None:
        if await self._service.usage.check(self.owner_user_id) and not self.closing:
            logger.info("preview.socket_over_budget agent_id=%s", self.agent_id)
            self.close(WS_CLOSE_POLICY, "budget_exceeded", failure=FAIL_BUDGET)

    async def _writer(self) -> None:
        try:
            await self._send(_AUTH_OK)
            while not self.closing:
                if self._ping_due:
                    self._ping_due = False
                    await self._send(_PING)
                elif self._ready:
                    stream = next(iter(self._ready))
                    del self._ready[stream]
                    frames, size = stream.take_frames()
                    if stream.opened:
                        self._last_opened = max(self._last_opened, stream.id)
                    self.schedule(stream)
                    try:
                        for frame in frames:
                            await self._send(frame)
                    finally:
                        stream.release(size)
                else:
                    self._wake.clear()
                    await self._wake.wait()
        except (WebSocketDisconnect, RuntimeError):
            return

    async def _send(self, frame: bytes | str) -> None:
        self._service.note_sent(self.owner_user_id, _size(frame))
        self._sending_since = time.monotonic()
        if isinstance(frame, str):
            await self._websocket.send_text(frame)
        else:
            await self._websocket.send_bytes(frame)
        self._sending_since = None
        await self._check_budget()

    async def _pinger(self) -> None:
        while True:
            await asyncio.sleep(self._ping_interval)
            self._ping_due = True
            self._wake.set()

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(_WATCH_STEP)
            now = time.monotonic()
            if now - self._last_seen > SILENCE_TIMEOUT:
                logger.warning("preview.socket_silent agent_id=%s", self.agent_id)
                self.close(1011, "read_timeout")
                return
            # An agent that sends but does not read passes the check above. A
            # correct one is never here: it must read each ping to answer it.
            if self._sending_since is not None and now - self._sending_since > SILENCE_TIMEOUT:
                self.close(1011, "write_timeout")
                return

    def _violation(self, kind: str) -> None:
        """End the socket: no correct agent sends this."""
        logger.warning("preview.socket_violation agent_id=%s kind=%s", self.agent_id, kind)
        self._service.note_violation()
        self.close(WS_CLOSE_POLICY, "protocol_violation")

    def _on_text(self, text: str, size: int) -> None:
        if size > MAX_AGENT_TEXT:
            self._violation("text_size")
            return
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            message = None
        if not isinstance(message, dict):
            self._violation("text")
        elif message.get("type") == "grants":
            self._service.set_grants(self, message.get("grants"))

    def _on_frame(self, data: bytes) -> None:
        too_large = len(data) > MAX_AGENT_MESSAGE
        try:
            frame_type, stream_id, payload = decode_frame(
                data[:FRAME_HEADER_SIZE] if too_large else data
            )
        except ValueError:
            self._violation("short_frame")
            return
        if frame_type not in _AGENT_FRAMES:
            self._violation("frame_type")
            return
        if not 0 < stream_id <= self._last_opened:
            self._violation("stream_id")
            return
        stream = self._streams.get(stream_id)
        if stream is None:
            # A correct agent can send up to one window after the stream ended here.
            return
        if too_large:
            stream.fail(RESET_BAD_REQUEST)
            return
        try:
            if frame_type == HEAD:
                stream.on_head(payload)
            elif frame_type == DATA:
                stream.on_data(payload)
            elif frame_type == WINDOW:
                stream.on_window(decode_window(payload))
            elif frame_type == END:
                stream.on_end()
            elif frame_type == RESET:
                stream.on_reset(payload)
        except StreamFailed as exc:
            stream.fail(exc.code)
        except ValueError:
            stream.fail(RESET_BAD_REQUEST)


@router.websocket("/ws/agent-preview")
async def agent_preview(websocket: WebSocket) -> None:
    """The agent's preview socket: auth with the agent token, then grants and
    stream frames."""
    service: PreviewService | None = getattr(websocket.app.state, "preview_service", None)
    if service is None or not service.enabled:
        # Before accept: uvicorn answers the handshake with 403.
        await websocket.close(code=1008)
        return
    if not await enforce_ws_origin(websocket):
        return
    await websocket.accept()

    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=AUTH_TIMEOUT)
        auth = json.loads(raw) if _size(raw) <= MAX_AGENT_TEXT else None
    except (asyncio.TimeoutError, WebSocketDisconnect, ValueError, KeyError, RuntimeError):
        await _safe_close(websocket, WS_CLOSE_AUTH_FAILED, "Invalid auth message")
        return
    agent_id = auth.get("agent_id") if isinstance(auth, dict) else None
    token = auth.get("token") if isinstance(auth, dict) else None
    if (
        not isinstance(auth, dict)
        or auth.get("type") != "auth"
        or not isinstance(agent_id, str)
        or not agent_id
        or not isinstance(token, str)
        or not token
        or not await websocket.app.state.auth_service.verify_agent_token(agent_id, token)
    ):
        await _safe_close(websocket, WS_CLOSE_AUTH_FAILED, "Invalid agent credentials")
        return

    routing = websocket.app.state.routing
    conn = routing.get_agent(agent_id)
    owner_user_id = conn.owner_user_id if conn is not None else None
    if owner_user_id is not None:
        refusal = await service.owner_refusal(owner_user_id)
        if refusal is not None:
            await _safe_close(websocket, WS_CLOSE_POLICY, refusal)
            return
    # From here to ``attach_socket`` nothing waits, so this tunnel is the live one.
    if (
        owner_user_id is None
        or conn is not routing.get_agent(agent_id)
        or not conn.preview
    ):
        await _safe_close(websocket, WS_CLOSE_TUNNEL_GONE, "No tunnel that offers previews")
        return

    # Only now: the bytes of refused dials would count in the budget of the relay,
    # and one blocked account could use that up for all.
    service.note_received(owner_user_id, _size(raw))
    socket = AgentPreviewSocket(
        agent_id=agent_id,
        owner_user_id=owner_user_id,
        tunnel_conn_id=conn.conn_id,
        websocket=websocket,
        service=service,
        ping_interval=websocket.app.state.config.ws_ping_interval,
    )
    service.attach_socket(socket)
    logger.info("preview.socket_open agent_id=%s", agent_id)
    try:
        await socket.run()
    finally:
        service.detach_socket(socket)
        logger.info("preview.socket_closed agent_id=%s", agent_id)


async def _safe_close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        if websocket.client_state != WebSocketState.DISCONNECTED:
            await asyncio.wait_for(websocket.close(code=code, reason=reason), CLOSE_TIMEOUT)
    except Exception:
        pass
