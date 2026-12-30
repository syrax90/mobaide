"""The preview socket: a second WebSocket to the relay that carries only
preview streams, so terminal and chat traffic on the tunnel never wait
behind preview bytes.

The agent dials ``<relay>/ws/agent-preview`` while the tunnel is up and its
relay offers previews, previews are on, and at least one grant is open. It
closes the socket 60 s after the last grant closes, and at once when previews
turn off. See PROTOCOL.md, "Dev-server preview".
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import ssl
import time
from collections.abc import Callable
from typing import Any

import orjson
import websockets
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from mobaide._ws_liveness import StampedConnection, abort_transport, wait_for_silence

from .frames import (
    DATA,
    END,
    MAX_STREAMS_PER_GRANT,
    OPEN,
    RESET,
    RESET_BAD_REQUEST,
    RESET_GRANT_CLOSED,
    RESET_TOO_MANY_STREAMS,
    RESET_UPSTREAM_ERROR,
    WINDOW,
    decode_frame,
    decode_window,
    encode_frame,
)
from .proxy import LoopbackProxy, OpenRequest
from .rewrites import parse_headers, valid_method, valid_target
from .service import Grant, PreviewService
from .streams import PreviewStream, StreamReset

logger = logging.getLogger(__name__)

PREVIEW_SOCKET_PATH = "/ws/agent-preview"
LINGER_SECONDS = 60.0
AUTH_TIMEOUT = 10.0
# The largest message the relay sends: an ``OPEN`` with its headers.
MAX_MESSAGE = 1024 * 1024
CLOSE_TIMEOUT = 2.0


class PreviewSocket:
    def __init__(
        self,
        *,
        service: PreviewService,
        url: str,
        ssl_context: ssl.SSLContext | None,
        auth_message: Callable[[], dict[str, Any]],
        reconnect_base_delay: float,
        reconnect_max_delay: float,
        reconnect_stability_threshold: float,
        read_timeout: float,
        linger_seconds: float = LINGER_SECONDS,
        proxy: LoopbackProxy | None = None,
    ) -> None:
        self._service = service
        self._url = url
        self._ssl_context = ssl_context
        self._auth_message = auth_message
        self._base_delay = reconnect_base_delay
        self._max_delay = reconnect_max_delay
        self._stability_threshold = reconnect_stability_threshold
        self._read_timeout = read_timeout
        self._linger_seconds = linger_seconds
        self._proxy = proxy if proxy is not None else LoopbackProxy()
        self._tunnel_up = False
        self._stopped = False
        self._task: asyncio.Task[None] | None = None
        self._linger: asyncio.TimerHandle | None = None
        self._ws: ClientConnection | None = None
        self._streams: dict[int, PreviewStream] = {}
        self._last_stream_id = 0
        self._grants_dirty = asyncio.Event()
        self._reset_tasks: set[asyncio.Task[None]] = set()
        self._unsubscribe = service.subscribe(self._on_service_change)

    @property
    def connected(self) -> bool:
        return self._ws is not None

    def tunnel_up(self) -> None:
        """The tunnel authenticated: its relay accepts a preview socket now."""
        self._tunnel_up = True
        self._update()

    def tunnel_down(self) -> None:
        """The relay closes the preview socket with the tunnel."""
        self._tunnel_up = False
        self._update()

    async def stop(self) -> None:
        self._stopped = True
        self._unsubscribe()
        self._cancel_linger()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.wait({task})
        for reset in list(self._reset_tasks):
            reset.cancel()
        await self._proxy.aclose()

    def _on_service_change(self) -> None:
        self._reset_streams_without_grant()
        self._grants_dirty.set()
        self._update()

    def _update(self) -> None:
        """Dial, keep, linger or close, after a change of any condition."""
        open_now = (
            not self._stopped
            and self._tunnel_up
            and self._service.reason() is None
        )
        if open_now and self._service.has_grants():
            self._cancel_linger()
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._run(), name="preview-socket")
            return
        if self._task is None or self._task.done():
            self._cancel_linger()
            return
        if open_now:
            # The last grant closed: keep the socket a while, for the next one.
            if self._linger is None:
                self._linger = asyncio.get_running_loop().call_later(
                    self._linger_seconds, self._close_after_linger
                )
            return
        self._cancel_linger()
        logger.info("preview.socket_closing")
        self._task.cancel()
        self._task = None

    def _cancel_linger(self) -> None:
        if self._linger is not None:
            self._linger.cancel()
            self._linger = None

    def _close_after_linger(self) -> None:
        self._linger = None
        if self._service.has_grants():
            return
        task, self._task = self._task, None
        if task is not None:
            logger.info("preview.socket_idle_close")
            task.cancel()

    async def _run(self) -> None:
        """Connect, and reconnect with the backoff of the tunnel."""
        delay = self._base_delay
        while True:
            started = time.monotonic()
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("preview.socket_failed: %s", exc)
            if time.monotonic() - started >= self._stability_threshold:
                delay = self._base_delay
            delay = min(self._max_delay, random.uniform(self._base_delay, delay * 3))
            logger.info("preview.socket_reconnecting delay=%.1fs", delay)
            await asyncio.sleep(delay)

    async def _connect_once(self) -> None:
        async with websockets.connect(
            self._url,
            ssl=self._ssl_context,
            open_timeout=AUTH_TIMEOUT,
            ping_interval=None,
            close_timeout=CLOSE_TIMEOUT,
            max_size=MAX_MESSAGE,
            create_connection=StampedConnection,
        ) as ws:
            await ws.send(json.dumps(self._auth_message()))
            raw = await asyncio.wait_for(ws.recv(), timeout=AUTH_TIMEOUT)
            reply = json.loads(raw)
            if not isinstance(reply, dict) or reply.get("type") != "auth_ok":
                raise ConnectionError("relay refused the preview socket")
            logger.info("preview.socket_open")
            # This connection's own table: a cancelled connection that is
            # still closing must not clear the next one's streams.
            streams: dict[int, PreviewStream] = {}
            self._ws = ws
            self._streams = streams
            self._last_stream_id = 0
            self._grants_dirty.set()
            helpers = [
                asyncio.create_task(self._announce_grants(ws), name="preview-grants"),
                asyncio.create_task(self._read_deadline(ws), name="preview-read-deadline"),
            ]
            try:
                async for message in ws:
                    if isinstance(message, str):
                        await self._on_text(ws, message)
                    else:
                        await self._on_frame(ws, message)
            except asyncio.CancelledError:
                # A close on purpose (linger, strict mode, the switch, stop) is
                # a normal one; the context manager would send 1011.
                await ws.close()
                raise
            finally:
                if self._ws is ws:
                    self._ws = None
                    self._streams = {}
                for helper in helpers:
                    helper.cancel()
                for stream in list(streams.values()):
                    if stream.task is not None:
                        stream.task.cancel()
                streams.clear()
                # Collect the helpers' own errors (a failed send on a closing
                # socket), so asyncio does not log them as never retrieved.
                await asyncio.gather(*helpers, return_exceptions=True)

    async def _announce_grants(self, ws: ClientConnection) -> None:
        """Send the full grant list after ``auth_ok`` and after each change. The
        relay cannot ask a strict or enrolled agent, so the agent tells it."""
        while True:
            await self._grants_dirty.wait()
            self._grants_dirty.clear()
            await ws.send(
                orjson.dumps({"type": "grants", "grants": self._service.relay_grants()}).decode()
            )

    async def _read_deadline(self, ws: ClientConnection) -> None:
        """Abort a socket that brings no data for ``read_timeout`` seconds. The
        relay pings every 20 s."""
        timeout = self._read_timeout
        if timeout <= 0:
            return
        idle = await wait_for_silence(ws, timeout)
        logger.warning("preview.read_timeout idle=%.0fs", idle)
        abort_transport(ws)

    async def _on_text(self, ws: ClientConnection, text: str) -> None:
        try:
            message = json.loads(text)
        except ValueError:
            return
        if isinstance(message, dict) and message.get("type") == "ping":
            await ws.send('{"type": "pong"}')

    async def _on_frame(self, ws: ClientConnection, data: bytes) -> None:
        try:
            frame_type, stream_id, payload = decode_frame(data)
        except ValueError:
            return
        if frame_type == OPEN:
            await self._on_open(ws, stream_id, payload)
            return
        stream = self._streams.get(stream_id)
        if stream is None:
            # Late frames of a stream that ended here.
            return
        try:
            if frame_type == DATA:
                stream.on_data(payload)
            elif frame_type == WINDOW:
                stream.on_window(decode_window(payload))
            elif frame_type == END:
                stream.on_end()
            elif frame_type == RESET:
                self._drop_stream(stream)
        except StreamReset as exc:
            self._drop_stream(stream)
            await self._send_reset(ws, stream_id, exc.code)
        except ValueError:
            self._drop_stream(stream)
            await self._send_reset(ws, stream_id, RESET_BAD_REQUEST)

    async def _on_open(self, ws: ClientConnection, stream_id: int, payload: bytes) -> None:
        if stream_id <= self._last_stream_id:
            # IDs only grow on one socket. A repeated one is a broken relay.
            reused = self._streams.get(stream_id)
            if reused is not None:
                self._drop_stream(reused)
            await self._send_reset(ws, stream_id, RESET_BAD_REQUEST)
            return
        self._last_stream_id = stream_id
        try:
            message = orjson.loads(payload)
        except orjson.JSONDecodeError:
            message = None
        if not isinstance(message, dict):
            await self._send_reset(ws, stream_id, RESET_BAD_REQUEST)
            return
        grant = self._service.grant(message.get("grant_id"))
        if grant is None:
            await self._send_reset(ws, stream_id, RESET_GRANT_CLOSED)
            return
        method = message.get("method")
        target = message.get("target")
        headers = parse_headers(message.get("headers"))
        upgrade = message.get("upgrade", False)
        if (
            not valid_method(method)
            or not valid_target(target)
            or headers is None
            or not isinstance(upgrade, bool)
            or (upgrade and method != "GET")
        ):
            await self._send_reset(ws, stream_id, RESET_BAD_REQUEST)
            return
        if sum(1 for s in self._streams.values() if s.grant_id == grant.id) >= MAX_STREAMS_PER_GRANT:
            await self._send_reset(ws, stream_id, RESET_TOO_MANY_STREAMS)
            return
        self._service.touch(grant.id)

        async def send_frame(frame: bytes) -> None:
            await ws.send(frame)

        stream = PreviewStream(stream_id, grant.id, send_frame, lambda: self._service.touch(grant.id))
        self._streams[stream_id] = stream
        request = OpenRequest(method=method, target=target, headers=headers, upgrade=upgrade)
        stream.task = asyncio.create_task(
            self._run_stream(ws, stream, grant, request), name="preview-stream"
        )

    async def _run_stream(
        self, ws: ClientConnection, stream: PreviewStream, grant: Grant, request: OpenRequest
    ) -> None:
        code: str | None = None
        try:
            if request.upgrade:
                await self._proxy.websocket(stream, grant.address, grant.port, request)
            else:
                await self._proxy.http(stream, grant.address, grant.port, request)
        except StreamReset as exc:
            code = exc.code
        except ConnectionClosed:
            pass
        except Exception:
            logger.exception("preview.stream_failed grant_id=%s", grant.id)
            code = RESET_UPSTREAM_ERROR
        finally:
            if self._streams.get(stream.id) is stream:
                del self._streams[stream.id]
        if code is not None:
            await self._send_reset(ws, stream.id, code)

    def _drop_stream(self, stream: PreviewStream) -> None:
        """Forget a stream and stop its work, without a frame to the relay."""
        if self._streams.get(stream.id) is stream:
            del self._streams[stream.id]
        if stream.task is not None:
            stream.task.cancel()

    def _reset_streams_without_grant(self) -> None:
        ws = self._ws
        for stream in list(self._streams.values()):
            if self._service.grant(stream.grant_id) is not None:
                continue
            self._drop_stream(stream)
            if ws is not None:
                task = asyncio.create_task(
                    self._send_reset(ws, stream.id, RESET_GRANT_CLOSED), name="preview-reset"
                )
                self._reset_tasks.add(task)
                task.add_done_callback(self._reset_tasks.discard)

    async def _send_reset(self, ws: ClientConnection, stream_id: int, code: str) -> None:
        try:
            await ws.send(encode_frame(RESET, stream_id, orjson.dumps({"code": code})))
        except ConnectionClosed:
            pass

