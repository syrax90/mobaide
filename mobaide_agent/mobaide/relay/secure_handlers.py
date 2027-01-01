"""What the agent does on an open secure connection, one handler per purpose.

Each handler serves the same data as the matching plaintext path of the relay
tunnel, but for one device connection only: a replay goes to the device that
attached, and a response goes to the device that asked.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict, deque
from typing import TYPE_CHECKING, Any

import orjson

from mobaide.agent.autoscan.stream import run_autoscan_stream
from mobaide.agent.logging.audit import audit_event
from mobaide.agent.ws.session_list import _serialize_sessions as _list_session_dicts
from mobaide.acp.wire import is_chat_session
from mobaide.core.models import SessionEvent
from mobaide.core.session import RING_MAX_BYTES
from mobaide.secure_channel.channel import Purpose
from mobaide.secure_channel.connections import (
    CLOSE_QUEUE_FULL,
    ConnectionClosed,
    MessageRefused,
    PurposeHandler,
    SecureConnection,
    parse_json_object,
)
from mobaide.secure_channel.orders import (
    UNINSTALL_PATH,
    caller_is_browser,
    is_secure_api_path,
    run_order,
)
from mobaide.secure_channel.store import DeviceRecord

if TYPE_CHECKING:
    from .client import RelayClient

logger = logging.getLogger(__name__)

REQUEST_ID_PATTERN = re.compile(r"\A[A-Za-z0-9._:-]{1,64}\Z")
REQUEST_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
# The contract asks for at least 10 minutes.
REQUEST_ID_KEEP_SECONDS = 15 * 60
MAX_REQUEST_IDS_PER_DEVICE = 20_000
MAX_REQUESTS_WAITING = 64
MAX_PATH_CHARS = 2048
_RELAY_ONLY_BODY_FIELDS = ("resolved_command", "resolved_name")
_AUTOSCAN_INBOX_SIZE = 1000
# Auto Scan streams of enrolled devices share the tunnel's stream table under
# this prefix; the relay may never open a plaintext stream with it.
SECURE_STREAM_PREFIX = "secure:"


class RequestIdMemory:
    """The request IDs that each device key used, so none runs twice.

    The memory outlives a connection: a device sends a request again with the
    same ID after a reconnect, and must then learn that it already ran.
    """

    def __init__(
        self,
        *,
        keep_seconds: float = REQUEST_ID_KEEP_SECONDS,
        max_per_device: int = MAX_REQUEST_IDS_PER_DEVICE,
        clock=time.monotonic,
    ) -> None:
        self._keep_seconds = keep_seconds
        self._max_per_device = max_per_device
        self._clock = clock
        self._seen: dict[str, OrderedDict[str, float]] = {}

    def claim(self, device_key: str, request_id: str) -> str:
        """``"new"``, ``"duplicate"``, or ``"full"`` when the memory has no room.

        A full memory refuses the request: forgetting an ID early would let a
        repeat of it run.
        """
        now = self._clock()
        seen = self._seen.setdefault(device_key, OrderedDict())
        while seen:
            oldest_id, oldest_time = next(iter(seen.items()))
            if now - oldest_time < self._keep_seconds:
                break
            del seen[oldest_id]
        if request_id in seen:
            return "duplicate"
        if len(seen) >= self._max_per_device:
            return "full"
        seen[request_id] = now
        return "new"

    def release(self, device_key: str, request_id: str) -> None:
        """Forget the ID of a request that changed nothing, so that its repeat
        runs instead of getting "duplicate"."""
        seen = self._seen.get(device_key)
        if seen is not None:
            seen.pop(request_id, None)


def record_device_enrolled(record: DeviceRecord) -> None:
    """The audit line of a device that enrolled in its open request: with a
    pairing secret, or with the approval ticket of ``approved_by``."""
    if record.approved_by is None:
        audit_event(
            "secure_channel.device_enrolled",
            actor=_device_actor(record.device_key),
            target=record.name,
            platform=record.platform,
            added_by=record.added_by,
        )
        return
    audit_event(
        "secure_channel.device_enrolled",
        actor=_device_actor(record.approved_by),
        target=record.name,
        platform=record.platform,
        added_by=record.added_by,
        device=_device_actor(record.device_key),
    )


def _device_actor(device_key: str) -> str:
    return f"device:{device_key[:16]}"


async def open_secure_handler(
    client: "RelayClient", conn: SecureConnection
) -> PurposeHandler | None:
    """The handler for a connection whose open request was valid.

    ``None`` refuses the connection (``open_refused``). Making a handler takes
    nothing that needs a release: ``start`` does that.
    """
    if conn.purpose is Purpose.SESSION_IO:
        return _SessionIoHandler(client, conn)
    if conn.purpose is Purpose.SESSIONS_LIST:
        return _SessionsListHandler(client, conn)
    if conn.purpose is Purpose.EVENTS:
        return _EventsHandler(client, conn)
    if conn.purpose is Purpose.REQUESTS:
        return _RequestsHandler(client, conn)
    if conn.purpose is Purpose.AUTOSCAN:
        from .client import MAX_AUTOSCAN_STREAMS

        manager = getattr(client._app_state, "autoscan_manager", None)
        if (
            manager is None
            or len(client._autoscan_streams) >= MAX_AUTOSCAN_STREAMS
            or f"{SECURE_STREAM_PREFIX}{conn.connection_id}" in client._autoscan_streams
        ):
            logger.warning(
                "secure.autoscan_refused connection=%s configured=%s",
                conn.connection_id, manager is not None,
            )
            return None
        return _AutoscanHandler(client, conn, manager)
    return None


class _PumpHandler:
    """Shared shape: one task that forwards agent data to the connection."""

    def __init__(self, client: "RelayClient", conn: SecureConnection) -> None:
        self._client = client
        self._conn = conn
        self._pump: asyncio.Task | None = None

    def _start_pump(self, coro, name: str) -> None:
        self._pump = asyncio.create_task(
            self._guard(coro), name=f"{name}-{self._conn.connection_id}"
        )

    async def _guard(self, coro) -> None:
        try:
            await coro
        except (asyncio.CancelledError, ConnectionClosed):
            pass
        except Exception:
            logger.exception(
                "secure.pump_failed purpose=%s connection=%s",
                self._conn.purpose.name, self._conn.connection_id,
            )

    async def on_message(self, message: bytes) -> None:
        """These streams carry nothing from the device."""

    async def stop(self) -> None:
        if self._pump is not None and not self._pump.done():
            self._pump.cancel()
        self._release()

    def _release(self) -> None:
        """Give back what ``start`` took."""


class _SessionIoHandler(_PumpHandler):
    """The I/O of one session for one device."""

    def __init__(self, client: "RelayClient", conn: SecureConnection) -> None:
        super().__init__(client, conn)
        self._fanout: Any = None
        self._queue: asyncio.Queue | None = None
        self._told_unknown = False
        self._reader: asyncio.Task | None = None
        # Events that wait for the device, and their output bytes.
        self._backlog: deque[SessionEvent] = deque()
        self._backlog_bytes = 0
        self._lagging = False
        self._ready = asyncio.Event()
        # The ``output_seq`` of the last replay: the events it holds are dropped.
        self._replayed_seq = 0

    async def start(self) -> None:
        from mobaide.agent.ws.session_io import ensure_fanout

        from .client import replay_snapshot

        client, conn = self._client, self._conn
        session = await client._session_manager.get_session(conn.session_id)
        if session is None:
            await self._tell_unknown()
            return
        # The replay and the subscription start at the same moment, so this
        # device misses no output between them.
        # The whole replay (at most the 4 MiB ring) must fit in the
        # connection's outbox (8 MiB): the connection reads no confirmation
        # of the device before this method returns.
        frames, self._replayed_seq = replay_snapshot(session)
        self._fanout = ensure_fanout(client._app_state, session)
        queue = self._queue = self._fanout.subscribe()
        for frame in frames:
            await conn.send(frame)
        self._reader = asyncio.create_task(
            self._guard(self._read_events(queue)),
            name=f"secure-session-events-{conn.connection_id}",
        )
        self._start_pump(self._write_events(), "secure-session")

    async def _tell_unknown(self) -> None:
        """This agent has no such session: the client shows it as stopped."""
        from .client import _state_frame

        if self._told_unknown:
            return
        self._told_unknown = True
        await self._conn.send(_state_frame("stopped", None))

    async def _read_events(self, queue: asyncio.Queue) -> None:
        """Take each event at once, so the fan-out never drops one for this device.

        The backlog is measured in bytes. Only when it passes the size of a
        whole replay is the device so far behind that a replay is the cheaper
        way to catch up; the events behind that point are in the replay.
        """
        while True:
            event: SessionEvent = await queue.get()
            if not self._lagging:
                self._backlog.append(event)
                self._backlog_bytes += len(event.data or b"")
                if self._backlog_bytes > RING_MAX_BYTES:
                    self._backlog.clear()
                    self._backlog_bytes = 0
                    self._lagging = True
            self._ready.set()

    async def _write_events(self) -> None:
        from .client import in_replay, replay_snapshot, session_event_frame

        client, conn = self._client, self._conn
        while True:
            if self._lagging:
                session = await client._session_manager.get_session(conn.session_id)
                if session is None:
                    self._lagging = False
                    await self._tell_unknown()
                    continue
                if is_chat_session(session):
                    # A chat timeline is not in the replay: the client reads
                    # it again after a new connection.
                    conn.close_soon(CLOSE_QUEUE_FULL)
                    return
                logger.info(
                    "secure.session_resync connection=%s device=%s",
                    conn.connection_id, conn.device_label,
                )
                # The snapshot and the flag change together, with no await
                # between them: every later event follows the replay.
                frames, self._replayed_seq = replay_snapshot(session)
                self._lagging = False
                for frame in frames:
                    await conn.send(frame)
                continue
            if not self._backlog:
                self._ready.clear()
                if self._backlog or self._lagging:
                    continue
                await self._ready.wait()
                continue
            event = self._backlog.popleft()
            self._backlog_bytes -= len(event.data or b"")
            if in_replay(event, self._replayed_seq):
                continue
            frame = await session_event_frame(
                client._session_manager, conn.session_id, event
            )
            if frame is not None:
                await conn.send(frame)

    async def stop(self) -> None:
        if self._reader is not None and not self._reader.done():
            self._reader.cancel()
        await super().stop()

    async def on_message(self, message: bytes) -> None:
        if not message:
            return
        client, conn = self._client, self._conn
        if await client._session_manager.get_session(conn.session_id) is None:
            await self._tell_unknown()
            return
        ws = client._ws
        if ws is None:
            return
        # The same per-session queue as the plaintext path, so the frames of
        # every device reach the PTY in one order.
        client._enqueue_session_input(conn.session_id, message, ws)

    def _release(self) -> None:
        if self._fanout is not None and self._queue is not None:
            self._fanout.unsubscribe(self._queue)
        self._fanout = self._queue = None


class _SessionsListHandler(_PumpHandler):
    def __init__(self, client: "RelayClient", conn: SecureConnection) -> None:
        super().__init__(client, conn)
        self._queue: asyncio.Queue | None = None

    async def start(self) -> None:
        client = self._client
        queue = self._queue = client._broadcaster.subscribe()
        await self._conn.send(orjson.dumps(_list_session_dicts(client._session_manager)))
        self._start_pump(self._forward(queue), "secure-sessions")

    async def _forward(self, queue: asyncio.Queue) -> None:
        while True:
            text: str = await queue.get()
            await self._conn.send(text.encode("utf-8"))

    def _release(self) -> None:
        if self._queue is not None:
            self._client._broadcaster.unsubscribe(self._queue)
        self._queue = None


class _EventsHandler(_PumpHandler):
    def __init__(self, client: "RelayClient", conn: SecureConnection) -> None:
        super().__init__(client, conn)
        self._queue: asyncio.Queue | None = None

    async def start(self) -> None:
        client = self._client
        queue = self._queue = client._event_bus.subscribe()
        # Only this device gets the snapshot: it is the one that connected.
        for event_type, payload in client._events_snapshot():
            await self._send_event(event_type, payload)
        self._start_pump(self._forward(queue), "secure-events")

    async def _send_event(self, event_type: str, payload: Any) -> None:
        await self._conn.send(orjson.dumps({"type": event_type, "payload": payload}))

    async def _forward(self, queue: asyncio.Queue) -> None:
        while True:
            event = await queue.get()
            await self._send_event(event.type, event.payload)

    def _release(self) -> None:
        if self._queue is not None:
            self._client._event_bus.unsubscribe(self._queue)
        self._queue = None


class _AutoscanHandler(_PumpHandler):
    """One Auto Scan stream for one device."""

    def __init__(
        self, client: "RelayClient", conn: SecureConnection, manager: Any
    ) -> None:
        super().__init__(client, conn)
        self._manager = manager
        self._inbox: asyncio.Queue[str] = asyncio.Queue(maxsize=_AUTOSCAN_INBOX_SIZE)
        self._key = f"{SECURE_STREAM_PREFIX}{conn.connection_id}"

    async def start(self) -> None:
        self._start_pump(self._run_stream(), "secure-autoscan")
        # Counted with the plaintext streams against the same limit, and
        # cancelled with them when the tunnel goes away.
        if self._pump is not None:
            self._client._autoscan_streams[self._key] = self._pump

    async def _run_stream(self) -> None:
        conn = self._conn

        async def send_text(text: str) -> None:
            await conn.send(text.encode("utf-8"))

        try:
            await run_autoscan_stream(
                self._manager, send_text, self._inbox.get, grace_timeout_s=1.0
            )
        finally:
            self._release()

    async def on_message(self, message: bytes) -> None:
        parse_json_object(message)
        try:
            self._inbox.put_nowait(message.decode("utf-8"))
        except asyncio.QueueFull:
            logger.warning(
                "secure.autoscan_inbox_full connection=%s — dropping device frame",
                self._conn.connection_id,
            )

    def _release(self) -> None:
        # Only the entry this handler made: a refused open made none.
        streams = self._client._autoscan_streams
        if self._pump is not None and streams.get(self._key) is self._pump:
            del streams[self._key]


class _RequestsHandler:
    """The request channel: the agent API for one device, with no HTTP proxy.

    A worker runs the requests in the order they came, apart from the
    connection's reader, so a slow request never keeps the agent from
    confirming the device's records.
    """

    def __init__(self, client: "RelayClient", conn: SecureConnection) -> None:
        self._client = client
        self._conn = conn
        self._waiting: asyncio.Queue[dict] = asyncio.Queue(maxsize=MAX_REQUESTS_WAITING)
        self._worker: asyncio.Task | None = None
        self._refusals = 0

    def _refusal_done(self, _task: asyncio.Task) -> None:
        self._refusals -= 1

    async def start(self) -> None:
        self._worker = asyncio.create_task(
            self._run(), name=f"secure-requests-{self._conn.connection_id}"
        )

    async def stop(self) -> None:
        if self._worker is not None and not self._worker.done():
            self._worker.cancel()

    async def on_message(self, message: bytes) -> None:
        request = parse_json_object(message)
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or REQUEST_ID_PATTERN.match(request_id) is None:
            raise MessageRefused("request without a valid request_id")
        try:
            self._waiting.put_nowait(request)
        except asyncio.QueueFull:
            if self._refusals >= MAX_REQUESTS_WAITING:
                # The device sends requests and reads no answer.
                self._conn.close_soon(CLOSE_QUEUE_FULL)
                return
            # Not awaited: the reader must keep reading the device's pings,
            # also when the response has to wait for room.
            self._refusals += 1
            task = self._track(
                self._respond(request_id, 503, {"detail": "Too many requests in flight"})
            )
            task.add_done_callback(self._refusal_done)

    async def _respond(self, request_id: str, status: int, body: Any) -> None:
        response: dict[str, Any] = {"request_id": request_id, "status": status}
        if status != 204 and body is not None:
            response["body"] = body
        try:
            await self._conn.send(orjson.dumps(response))
        except ConnectionClosed:
            # The device asks again with the same ID and learns that it ran.
            logger.info("secure.response_dropped connection=%s", self._conn.connection_id)

    def _track(self, coro) -> asyncio.Task:
        tasks = self._client._secure_request_tasks
        task = asyncio.ensure_future(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return task

    async def _run(self) -> None:
        """Run the requests of this connection one after the other.

        A request that started runs to its end, also when the connection
        closes in the middle: its ID is claimed, and a repeat must then get
        a true "it ran". The response of such a request is dropped.
        """
        try:
            while True:
                request = await self._waiting.get()
                await asyncio.shield(self._track(self._handle_safely(request)))
        except asyncio.CancelledError:
            pass

    async def _handle_safely(self, request: dict) -> None:
        try:
            await self._handle(request)
        except ConnectionClosed:
            pass
        except Exception:
            logger.exception(
                "secure.request_failed connection=%s", self._conn.connection_id
            )
            await self._respond(request["request_id"], 500, {"detail": "Internal error"})

    async def _handle(self, request: dict) -> None:
        client, conn = self._client, self._conn
        request_id: str = request["request_id"]
        method = request.get("method")
        path = request.get("path")
        query = request.get("query")
        body = request.get("body")
        if (
            not isinstance(method, str)
            or method.upper() not in REQUEST_METHODS
            or not isinstance(path, str)
            or not path.startswith("/")
            or len(path) > MAX_PATH_CHARS
            or (query is not None and not isinstance(query, dict))
        ):
            await self._respond(request_id, 400, {"detail": "Invalid request"})
            return
        method = method.upper()
        # The list is the authority at every request: a device that was
        # removed a moment ago runs nothing more on a connection that the
        # relay keeps open.
        if not conn.is_enrolled():
            conn.close_unenrolled()
            return
        ws = client._ws
        if ws is None:
            await self._respond(request_id, 503, {"detail": "Agent is reconnecting"})
            return
        claim = client._request_ids.claim(conn.device_key, request_id)
        if claim == "duplicate":
            await self._respond(request_id, 409, {"detail": "duplicate_request"})
            return
        if claim == "full":
            await self._respond(request_id, 429, {"detail": "too_many_requests"})
            return
        if isinstance(body, dict):
            # Only the relay's proxy may write these, and it cannot reach this
            # channel. A value from a device is never a launch command.
            body = {k: v for k, v in body.items() if k not in _RELAY_ONLY_BODY_FIELDS}

        async def reply(status: int, response_body: Any) -> None:
            if method != "GET":
                audit_event(
                    "secure_channel.request",
                    actor=_device_actor(conn.device_key),
                    target=f"{method} {path}",
                    outcome="ok" if status < 400 else "error",
                    status=status,
                    device_name=conn.device_name,
                    platform=conn.platform,
                )
            await self._respond(request_id, status, response_body)

        secure = client._secure
        if is_secure_api_path(path):
            # An order that fails changes nothing. A device keeps it in its
            # queue and sends it again with the same ID; "duplicate" would
            # make the device drop an order that never ran.
            if secure is None:
                client._request_ids.release(conn.device_key, request_id)
                await reply(503, {"detail": "Agent is reconnecting"})
                return
            try:
                status, response_body = run_order(
                    secure, conn, method, path, body, can_uninstall=client.can_uninstall
                )
            except Exception:
                client._request_ids.release(conn.device_key, request_id)
                raise
            if status >= 500:
                client._request_ids.release(conn.device_key, request_id)
            if status == 200 and path == "/api/secure/settings":
                # A mode change applies at once, not at the next mode check.
                client.check_strict_mode()
            await reply(status, response_body)
            if status == 200 and path == UNINSTALL_PATH:
                if conn.closed:
                    # The device got no answer, so it takes the order for
                    # failed and keeps this computer in its account.
                    client._request_ids.release(conn.device_key, request_id)
                else:
                    self._start_uninstall()
            return

        ctrl: dict[str, Any] = {
            "type": "proxy_request",
            "request_id": request_id,
            "method": method,
            "path": path,
            "_reply": reply,
            "_is_browser": lambda: secure is None or caller_is_browser(secure, conn),
        }
        if query:
            ctrl["query"] = {str(k): str(v) for k, v in query.items()}
        if body is not None:
            ctrl["body"] = body
        await client._route_proxy_request(ctrl, ws)

    def _start_uninstall(self) -> None:
        from .client import UNINSTALL_ANSWER_WAIT_SECONDS

        conn = self._conn
        self._client.start_uninstall(
            lambda: conn.wait_delivered(UNINSTALL_ANSWER_WAIT_SECONDS)
        )


__all__ = [
    "RequestIdMemory",
    "open_secure_handler",
    "record_device_enrolled",
]
