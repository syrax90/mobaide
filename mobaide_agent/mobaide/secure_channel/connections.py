"""The agent side of secure channel connections (PROTOCOL.md, proto-v8).

The relay reports that a device connection opened and gives it a connection
ID. From there the agent trusts nothing that the relay says: the purpose and
the session ID are only hints for the prologue, and a false hint makes the
handshake fail. The agent acts for a connection only after its open request
decrypted and named an enrolled device, or carried a valid pairing secret or a
valid approval ticket.

Each connection has one task that reads its frames in order, one writer that
puts every record and ping on the wire in order, and one timer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, NamedTuple, Protocol

from mobaide.agent.logging.audit import audit_event

from .approval_ticket import (
    REASON_APPROVER_IS_BROWSER,
    REASON_APPROVER_NOT_ENROLLED,
    REASON_INVALID,
    REASON_OUT_OF_DATE,
    REASON_REMOVED_LATER,
    open_ticket,
    parse_ticket,
)
from .channel import AgentHandshake, Purpose, SecureChannel, build_prologue
from .noise import MAX_NOISE_MESSAGE_LEN, KeyPair, NoiseError
from .orders import order_in_window
from .store import (
    ADDED_BY_PAIRING,
    DEVICE_ID_PATTERN,
    DeviceList,
    DeviceRecord,
    DeviceRemovedLater,
    SecureSettings,
    SecureStoreError,
    device_json,
    agent_key_stamp,
    consume_pairing_secret,
    load_agent_key,
)

logger = logging.getLogger(__name__)

CLOSE_HANDSHAKE_FAILED = 4020
CLOSE_RECORD_INVALID = 4021
CLOSE_DEVICE_NOT_ENROLLED = 4022
CLOSE_PAIRING_REFUSED = 4023
CLOSE_OPEN_REFUSED = 4024
CLOSE_QUEUE_FULL = 4025
CLOSE_TIMEOUT = 4027
# Not a secure channel code: the relay's "agent went away, try again".
CLOSE_AGENT_TRANSIENT = 4012

PURPOSE_NAMES: dict[str, Purpose] = {
    "session_io": Purpose.SESSION_IO,
    "sessions_list": Purpose.SESSIONS_LIST,
    "events": Purpose.EVENTS,
    "autoscan": Purpose.AUTOSCAN,
    "requests": Purpose.REQUESTS,
}

MAX_PENDING_CONNECTIONS = 64
MAX_CONNECTIONS = 256
INBOX_MAX_FRAMES = 1024
# A device that is not proven yet gets little memory. More than one frame,
# because it can send messages directly after its open request.
PENDING_INBOX_MAX_FRAMES = 16
OUTBOX_MAX_MESSAGES = 512
OUTBOX_MAX_BYTES = 8 * 1024 * 1024
_UNKNOWN_CONNECTION_MEMORY = 256
# A smaller difference between the clocks is their resolution, not a sleep:
# Windows moves both in steps of 16 ms, and not at the same moment.
_MIN_SLEEP = 1.0
_DELIVERY_POLL_SECONDS = 0.1
_MAX_CONNECTION_ID_CHARS = 64


@dataclass(frozen=True)
class Timings:
    """The time limits of the contract. Tests shorten them."""

    handshake_timeout: float = 10.0
    open_timeout: float = 10.0
    ping_interval: float = 30.0
    ack_timeout: float = 90.0
    tick: float = 5.0
    device_watch_interval: float = 2.0
    # The monotonic clock stops while the computer sleeps. When the wall clock
    # ran this much further than the monotonic clock between two ticks, the
    # connection closes: a record held back over the sleep must not arrive.
    suspend_gap: float = 30.0
    # Flow control (PROTOCOL.md, "Secure channel flow control").
    window_bytes: int = 524_288
    ack_step_bytes: int = 131_072


class _Refusal(NamedTuple):
    """An open result that refuses, and the close code that follows it."""

    error: str
    code: int
    reason: str | None = None

    def open_result(self) -> dict[str, object]:
        result: dict[str, object] = {"ok": False, "error": self.error}
        if self.reason is not None:
            result["reason"] = self.reason
        return result


class ConnectionClosed(Exception):
    """The connection is gone; the message was not sent."""


class MessageRefused(Exception):
    """A decrypted message breaks the contract: close with 4021."""


class PurposeHandler(Protocol):
    """What one purpose does with an open connection."""

    async def start(self) -> None:
        """Runs after the open result is queued. Send the first messages here."""

    async def on_message(self, message: bytes) -> None:
        """One complete message from the device."""

    async def stop(self) -> None:
        """The connection closed. Release everything."""


_WAKE = object()


class SecureConnection:
    """One device connection, from the relay's open notice to its close."""

    def __init__(
        self,
        owner: "SecureConnections",
        connection_id: str,
        purpose: Purpose,
        session_id: str,
    ) -> None:
        self._owner = owner
        self.connection_id = connection_id
        self.purpose = purpose
        self.session_id = session_id
        self.device_key = ""
        self.device_name = ""
        self.platform = ""
        self.device_id = ""
        # The agent key that this connection's handshake used.
        self.agent_public_key = b""
        self.is_open = False
        self.closed = False
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue(maxsize=INBOX_MAX_FRAMES)
        # Messages that wait for the writer. ``_space`` guards both limits, so
        # no sender ever blocks inside the queue itself.
        self._outbox: asyncio.Queue[object] = asyncio.Queue()
        self._outbox_count = 0
        self._outbox_bytes = 0
        self._space = asyncio.Condition()
        self._channel: SecureChannel | None = None
        self._ping_due = False
        self._last_ping = 0.0
        # The clocks at the last look: their gap shows a sleep.
        self._last_mono = owner.clock()
        self._last_wall = owner.wall_clock()
        self._asleep = 0.0
        self._suspended = False
        self._received_since_ping = 0
        # Flow control: (records sent after this one, when it went out, its size)
        self._unacked: deque[tuple[int, float, int]] = deque()
        self._unacked_bytes = 0
        self._wake = asyncio.Event()
        self._handler: PurposeHandler | None = None
        self._tasks: list[asyncio.Task] = []
        self.run_task: asyncio.Task | None = None

    def _now(self) -> float:
        """The monotonic time plus the sleep of the computer, which the
        monotonic clock can leave out. The wall clock shows that sleep."""
        owner = self._owner
        mono, wall = owner.clock(), owner.wall_clock()
        slept = (wall - self._last_wall) - (mono - self._last_mono)
        self._last_mono, self._last_wall = mono, wall
        if slept >= _MIN_SLEEP:
            self._asleep += slept
        if slept >= owner.timings.suspend_gap:
            self._suspended = True
        return mono + self._asleep

    async def next_frame(self, limit: float) -> bytes | None:
        """The next frame, or ``None`` when it did not come within ``limit``.

        The timer of the event loop can leave a sleep out too, so a frame that
        the relay held over a sleep is checked for its time again."""
        started = self._now()
        try:
            frame = await asyncio.wait_for(self.inbox.get(), limit)
        except asyncio.TimeoutError:
            return None
        late = self._now() - started >= limit
        return None if late or self._suspended else frame

    @property
    def device_label(self) -> str:
        """Short text for logs: never the whole key."""
        return f"{self.platform}:{self.device_key[:12]}"

    def is_enrolled(self) -> bool:
        """Whether the device may still use the agent. Checked before each request."""
        return self._owner.refusal_code(self) is None

    def close_unenrolled(self) -> None:
        """Close a device that left the list or is refused now, from a handler's worker."""
        owner = self._owner
        owner.close_soon(self, owner.refusal_code(self) or CLOSE_DEVICE_NOT_ENROLLED)

    async def send(self, message: bytes) -> None:
        """Queue one message. Waits while the connection's queue is full."""
        size = len(message)
        async with self._space:
            while not self.closed and (
                self._outbox_count >= OUTBOX_MAX_MESSAGES
                or (
                    self._outbox_bytes > 0
                    and self._outbox_bytes + size > OUTBOX_MAX_BYTES
                )
            ):
                await self._space.wait()
            if self.closed:
                raise ConnectionClosed(self.connection_id)
            self._outbox_count += 1
            self._outbox_bytes += size
            self._outbox.put_nowait(message)

    async def send_json(self, value: Any) -> None:
        await self.send(
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )

    async def wait_delivered(self, limit: float) -> None:
        """Wait until the device confirmed every queued message, its connection
        closed, or ``limit`` seconds passed.

        A confirmation comes with the device's next ping, so the limit is the
        usual end. The messages are on the tunnel long before it.
        """
        deadline = time.monotonic() + limit
        while not self.closed and time.monotonic() < deadline:
            self._drop_confirmed()
            if not self._outbox_count and not self._unacked:
                return
            await asyncio.sleep(_DELIVERY_POLL_SECONDS)

    async def close(self, code: int) -> None:
        await self._owner.close_connection(self, code)

    def close_soon(self, code: int) -> None:
        """Close from a task that the close itself cancels (a handler's worker)."""
        self._owner.close_soon(self, code)

    def note_received(self, size: int) -> None:
        """A record arrived. Confirm early when a lot arrived since the last ping."""
        self._received_since_ping += size
        if self._received_since_ping >= self._owner.timings.ack_step_bytes:
            self._ping_due = True
            self._kick()
        self._drop_confirmed()

    def _drop_confirmed(self) -> None:
        channel = self._channel
        if channel is None:
            return
        acked = channel.records_acked
        freed = False
        while self._unacked and self._unacked[0][0] <= acked:
            self._unacked_bytes -= self._unacked.popleft()[2]
            freed = True
        if freed:
            self._wake.set()

    def _kick(self) -> None:
        """Wake the writer, wherever it waits."""
        self._wake.set()
        if self._outbox.empty():
            self._outbox.put_nowait(_WAKE)

    async def _write_loop(self) -> None:
        channel = self._channel
        assert channel is not None
        sent_first = False
        while True:
            item = await self._outbox.get()
            if isinstance(item, bytes):
                try:
                    # One fragment is sealed just before it goes out, so a
                    # ping can take the next counter between two fragments.
                    sealer = channel.seal_each(item)
                    while True:
                        await self._wait_for_window(sent_first)
                        record = next(sealer, None)
                        if record is None:
                            break
                        await self._put_on_wire(record)
                        sent_first = True
                        if self._ping_due:
                            await self._send_ping()
                finally:
                    async with self._space:
                        self._outbox_count -= 1
                        self._outbox_bytes -= len(item)
                        self._space.notify_all()
            # A ping is never the first record of a direction.
            if self._ping_due and sent_first:
                await self._send_ping()

    async def _wait_for_window(self, sent_first: bool) -> None:
        """Hold a message record back while too much is unconfirmed.

        Confirmations come in the device's pings. Without this wait a replay
        on a slow link would sit unconfirmed past the limit and close the
        connection, again after each reconnect. Pings are never held back.
        """
        window = self._owner.timings.window_bytes
        while self._unacked_bytes >= window:
            if self._ping_due and sent_first:
                await self._send_ping()
            self._wake.clear()
            if self._unacked_bytes < window or self._ping_due:
                continue
            await self._wake.wait()

    async def _send_ping(self) -> None:
        channel = self._channel
        assert channel is not None
        self._ping_due = False
        self._last_ping = self._now()
        self._received_since_ping = 0
        await self._put_on_wire(channel.ping())

    async def _put_on_wire(self, record: bytes) -> None:
        channel = self._channel
        assert channel is not None
        # The limit of a record runs from the moment it goes to the tunnel.
        self._unacked.append((channel.records_sent, self._now(), len(record)))
        self._unacked_bytes += len(record)
        await self._owner.send_frame(self.connection_id, record)

    def _liveness_lapsed(self) -> bool:
        """True when the computer slept while this connection was up, or a
        record sent ``ack_timeout`` ago is still not confirmed. It is checked
        before each record is opened too: a record that the relay held over a
        sleep must not confirm one that was already too old."""
        now = self._now()
        if self._suspended:
            logger.info(
                "secure.closed_after_suspend connection=%s device=%s",
                self.connection_id, self.device_label,
            )
            return True
        self._drop_confirmed()
        if self._unacked and now - self._unacked[0][1] >= self._owner.timings.ack_timeout:
            logger.info(
                "secure.unconfirmed_record connection=%s device=%s",
                self.connection_id, self.device_label,
            )
            return True
        return False

    async def _timer_loop(self) -> None:
        owner = self._owner
        timings = owner.timings
        while True:
            await asyncio.sleep(timings.tick)
            if self._liveness_lapsed():
                owner.close_soon(self, CLOSE_TIMEOUT)
                return
            if self._now() - self._last_ping >= timings.ping_interval:
                self._ping_due = True
                self._kick()


class SecureConnections:
    """Every secure connection of one agent tunnel."""

    def __init__(
        self,
        *,
        agent_id: Callable[[], str],
        agent_key: KeyPair,
        devices: DeviceList,
        directory: Path,
        send_frame: Callable[[str, bytes], Awaitable[None]],
        request_close: Callable[[str, int], Awaitable[None]],
        open_handler: Callable[[SecureConnection], Awaitable[PurposeHandler | None]],
        on_enrolled: Callable[[DeviceRecord], None] | None = None,
        settings: SecureSettings | None = None,
        timings: Timings | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._agent_id = agent_id
        self._agent_key = agent_key
        self._devices = devices
        self._directory = directory
        self._settings = settings or SecureSettings(directory)
        # Unknown at first: the key in hand was loaded at startup, maybe before
        # a ``key replace``, so the first look reads the file.
        self._agent_key_stamp: tuple[int, int, int] | None = None
        self.send_frame = send_frame
        self._request_close = request_close
        self._open_handler = open_handler
        self._on_enrolled = on_enrolled
        self.timings = timings or Timings()
        self.clock = clock
        self.wall_clock = wall_clock
        self._connections: dict[str, SecureConnection] = {}
        self._refused_unknown: OrderedDict[str, None] = OrderedDict()
        self._side_tasks: set[asyncio.Task] = set()
        self._watch_task: asyncio.Task | None = None

    def handle_open(self, ctrl: dict) -> None:
        """The relay says that a device connection opened."""
        connection_id = ctrl.get("connection_id")
        if (
            not isinstance(connection_id, str)
            or not 1 <= len(connection_id) <= _MAX_CONNECTION_ID_CHARS
            or connection_id in self._connections
        ):
            return
        purpose = PURPOSE_NAMES.get(str(ctrl.get("purpose")))
        session_id = ctrl.get("session_id") or ""
        pending = sum(1 for c in self._connections.values() if not c.is_open)
        if (
            purpose is None
            or not isinstance(session_id, str)
            or (purpose is Purpose.SESSION_IO) != bool(session_id)
            or len(session_id.encode("utf-8")) > 255
            or pending >= MAX_PENDING_CONNECTIONS
            or len(self._connections) >= MAX_CONNECTIONS
        ):
            self._spawn(self._request_close(connection_id, CLOSE_OPEN_REFUSED))
            return
        conn = SecureConnection(self, connection_id, purpose, session_id)
        self._connections[connection_id] = conn
        conn.run_task = asyncio.create_task(
            self._run(conn), name=f"secure-{connection_id}"
        )
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.create_task(
                self._watch_devices(), name="secure-device-watch"
            )

    def handle_frame(self, connection_id: str, payload: bytes) -> None:
        """One handshake message or one record for a connection."""
        conn = self._connections.get(connection_id)
        if conn is None:
            # A connection of an earlier tunnel or an earlier agent process.
            if connection_id not in self._refused_unknown:
                self._refused_unknown[connection_id] = None
                while len(self._refused_unknown) > _UNKNOWN_CONNECTION_MEMORY:
                    self._refused_unknown.popitem(last=False)
                self._spawn(self._request_close(connection_id, CLOSE_AGENT_TRANSIENT))
            return
        if len(payload) > MAX_NOISE_MESSAGE_LEN:
            self.close_soon(
                conn,
                CLOSE_HANDSHAKE_FAILED if conn._channel is None else CLOSE_RECORD_INVALID,
            )
            return
        try:
            if not conn.is_open and conn.inbox.qsize() >= PENDING_INBOX_MAX_FRAMES:
                raise asyncio.QueueFull
            conn.inbox.put_nowait(payload)
        except asyncio.QueueFull:
            logger.warning(
                "secure.inbox_full connection=%s device=%s",
                connection_id, conn.device_label,
            )
            self.close_soon(conn, CLOSE_QUEUE_FULL)

    def handle_close(self, ctrl: dict) -> None:
        """The relay says that the device connection is gone."""
        conn = self._connections.get(str(ctrl.get("connection_id")))
        if conn is not None:
            self._spawn(self._close(conn, None))

    def close_all(self) -> None:
        """The tunnel is gone: every connection ends without a notice."""
        for conn in list(self._connections.values()):
            self._spawn(self._close(conn, None))
        if self._watch_task is not None:
            self._watch_task.cancel()
            self._watch_task = None

    @property
    def devices(self) -> DeviceList:
        return self._devices

    @property
    def settings(self) -> SecureSettings:
        return self._settings

    def is_enrolled(self, device_key: str) -> bool:
        try:
            return self._devices.get(device_key) is not None
        except SecureStoreError as exc:
            logger.error("secure.device_list_unreadable: %s", exc)
            return False

    def refusal_code(self, conn: SecureConnection) -> int | None:
        """``None`` while the device may use the agent; else the close code."""
        try:
            record = self._devices.get(conn.device_key)
        except SecureStoreError as exc:
            logger.error("secure.device_list_unreadable: %s", exc)
            return CLOSE_DEVICE_NOT_ENROLLED
        if record is None:
            return (
                CLOSE_HANDSHAKE_FAILED
                if self.uses_replaced_key(conn)
                else CLOSE_DEVICE_NOT_ENROLLED
            )
        if record.platform == "web" and self._settings.refuse_browsers:
            return CLOSE_OPEN_REFUSED
        return None

    def current_agent_key(self) -> KeyPair:
        """The agent key, read again when ``key replace`` wrote a new one.

        That command also empties the device list. A device of the old key
        must learn "key changed", not "removed": each new handshake uses the
        new key, so the device's pinned key fails with 4020, and the
        connections of the old key close with 4020 too.
        """
        stamp = agent_key_stamp(self._directory)
        if stamp is None or stamp == self._agent_key_stamp:
            return self._agent_key
        try:
            key = load_agent_key(self._directory)
        except SecureStoreError as exc:
            logger.error("secure.agent_key_unreadable: %s", exc)
            return self._agent_key
        self._agent_key_stamp = stamp
        if key is not None and key.public_key != self._agent_key.public_key:
            logger.info("secure.agent_key_replaced")
            self._agent_key = key
        return self._agent_key

    def uses_replaced_key(self, conn: SecureConnection) -> bool:
        """Whether the connection's handshake used a key that was replaced since."""
        return bool(conn.agent_public_key) and (
            conn.agent_public_key != self.current_agent_key().public_key
        )

    def close_device(self, device_key: str) -> None:
        for conn in list(self._connections.values()):
            if conn.device_key == device_key:
                self.close_soon(conn, CLOSE_DEVICE_NOT_ENROLLED)

    async def _watch_devices(self) -> None:
        """Close the connections of a device that left the list or is refused,
        and tell the devices when the list, the browser setting or the mode
        changed.

        The command at the computer changes the list in another process, so
        the running agent looks at the file while it has open connections.
        """
        # The baseline comes before the first wait: an order that runs in the
        # first interval (a queued add at the next connection) is a change too.
        try:
            shown: tuple | None = _list_digest(
                self._devices.all(),
                self._settings.refuse_browsers,
                self._settings.strict_mode,
            )
        except SecureStoreError:
            shown = None
        while self._connections:
            await asyncio.sleep(self.timings.device_watch_interval)
            readable = True
            try:
                records = {r.device_key: r for r in self._devices.all()}
            except SecureStoreError as exc:
                logger.error("secure.device_list_unreadable: %s", exc)
                records = {}
                readable = False
            enrolled = set(records)
            refuse_browsers = self._settings.refuse_browsers
            strict_mode = self._settings.strict_mode
            if readable:
                current = _list_digest(records.values(), refuse_browsers, strict_mode)
                if shown is not None and current != shown:
                    self._notify_devices_changed(
                        list(records.values()), refuse_browsers, strict_mode
                    )
                shown = current
            # Read after the list: ``key replace`` writes the key first, so
            # the list that it empties is never seen with the old key.
            agent_key = self.current_agent_key().public_key
            for conn in list(self._connections.values()):
                if conn.agent_public_key and conn.agent_public_key != agent_key:
                    logger.info(
                        "secure.agent_key_changed connection=%s device=%s",
                        conn.connection_id, conn.device_label,
                    )
                    self.close_soon(conn, CLOSE_HANDSHAKE_FAILED)
                elif conn.is_open and conn.device_key not in enrolled:
                    logger.info(
                        "secure.device_removed connection=%s device=%s",
                        conn.connection_id, conn.device_label,
                    )
                    self.close_soon(conn, CLOSE_DEVICE_NOT_ENROLLED)
                elif (
                    conn.is_open
                    and refuse_browsers
                    and records[conn.device_key].platform == "web"
                ):
                    logger.info(
                        "secure.browser_refused connection=%s device=%s",
                        conn.connection_id, conn.device_label,
                    )
                    self.close_soon(conn, CLOSE_OPEN_REFUSED)

    def _notify_devices_changed(
        self, records: list[DeviceRecord], refuse_browsers: bool, strict_mode: bool
    ) -> None:
        """Send the new list on each open secure events connection, and only there."""
        message = _json_bytes(
            {
                "type": "secure_devices.changed",
                "payload": {
                    "devices": [device_json(r) for r in sort_devices(records)],
                    "refuse_browsers": refuse_browsers,
                    "strict_mode": strict_mode,
                },
            }
        )
        for conn in list(self._connections.values()):
            # A device that just lost access gets no copy of the new list.
            if (
                conn.is_open
                and conn.purpose is Purpose.EVENTS
                and self.refusal_code(conn) is None
            ):
                self._spawn(_send_quietly(conn, message))

    def close_soon(self, conn: SecureConnection, code: int) -> None:
        self._spawn(self._close(conn, code))

    async def close_connection(self, conn: SecureConnection, code: int) -> None:
        await self._close(conn, code)

    async def _close(self, conn: SecureConnection, code: int | None) -> None:
        """End a connection. ``code`` is ``None`` when the relay already closed it."""
        if conn.closed:
            return
        conn.closed = True
        self._connections.pop(conn.connection_id, None)
        current = asyncio.current_task()
        for task in [conn.run_task, *conn._tasks]:
            if task is not None and task is not current and not task.done():
                task.cancel()
        conn._wake.set()
        async with conn._space:
            conn._space.notify_all()
        handler, conn._handler = conn._handler, None
        if handler is not None:
            try:
                await handler.stop()
            except Exception:
                logger.exception("secure.handler_stop_failed connection=%s", conn.connection_id)
        if code is not None:
            try:
                await self._request_close(conn.connection_id, code)
            except Exception as exc:
                logger.debug("secure.close_notice_failed: %s", exc)

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._side_tasks.add(task)
        task.add_done_callback(self._side_tasks.discard)

    async def _run(self, conn: SecureConnection) -> None:
        try:
            code = await self._serve(conn)
        except asyncio.CancelledError:
            raise
        except ConnectionClosed:
            return
        except Exception:
            # A fault of the tunnel or of this code, never a reason to answer
            # the device in plaintext.
            logger.exception("secure.connection_failed connection=%s", conn.connection_id)
            code = CLOSE_OPEN_REFUSED if not conn.is_open else CLOSE_RECORD_INVALID
        await self._close(conn, code)

    async def _serve(self, conn: SecureConnection) -> int:
        """Run one connection to its end. Returns the close code."""
        timings = self.timings
        message_1 = await conn.next_frame(timings.handshake_timeout)
        if message_1 is None:
            return CLOSE_HANDSHAKE_FAILED
        agent_key = self.current_agent_key()
        conn.agent_public_key = agent_key.public_key
        try:
            handshake = AgentHandshake(
                agent_key=agent_key,
                prologue=build_prologue(conn.purpose, self._agent_id(), conn.session_id),
            )
            device_public_key, hello = handshake.receive(message_1)
            message_2, channel = handshake.respond()
        except (NoiseError, ValueError):
            return CLOSE_HANDSHAKE_FAILED
        conn._channel = channel
        conn.device_key = device_public_key.hex()
        conn.device_name = hello.name
        conn.platform = hello.platform
        try:
            await asyncio.wait_for(
                self.send_frame(conn.connection_id, message_2), timings.handshake_timeout
            )
        except asyncio.TimeoutError:
            return CLOSE_HANDSHAKE_FAILED

        # Nothing above proves that the device is present: a first handshake
        # message can be a replay. The open request does.
        record = await conn.next_frame(timings.open_timeout)
        if record is None:
            return CLOSE_TIMEOUT
        try:
            request = _parse_json_object(channel.open(record))
        except (NoiseError, MessageRefused):
            return CLOSE_RECORD_INVALID
        conn.note_received(len(record))

        refusal = self._check_open_request(conn, request)
        handler: PurposeHandler | None = None
        if refusal is None:
            handler = await self._open_handler(conn)
            if handler is None:
                refusal = _Refusal("open_refused", CLOSE_OPEN_REFUSED)
        if refusal is not None:
            for sealed in channel.seal(_json_bytes(refusal.open_result())):
                await self.send_frame(conn.connection_id, sealed)
            return refusal.code

        conn._handler = handler
        conn.is_open = True
        conn._last_ping = conn._now()
        conn._tasks = [
            asyncio.create_task(
                conn._write_loop(), name=f"secure-writer-{conn.connection_id}"
            ),
            asyncio.create_task(
                conn._timer_loop(), name=f"secure-timer-{conn.connection_id}"
            ),
        ]
        for task in conn._tasks:
            task.add_done_callback(lambda t, c=conn: self._on_helper_done(c, t))
        await conn.send(_json_bytes({"ok": True}))
        assert handler is not None
        await handler.start()

        while True:
            frame = await conn.inbox.get()
            if conn._liveness_lapsed():
                return CLOSE_TIMEOUT
            try:
                message = channel.open(frame)
                conn.note_received(len(frame))
                if message is not None:
                    await handler.on_message(message)
            except (NoiseError, MessageRefused):
                return CLOSE_RECORD_INVALID

    def _on_helper_done(self, conn: SecureConnection, task: asyncio.Task) -> None:
        if task.cancelled() or conn.closed:
            return
        exc = task.exception()
        if exc is not None:
            logger.info(
                "secure.writer_stopped connection=%s: %s", conn.connection_id, exc
            )
            self.close_soon(conn, CLOSE_RECORD_INVALID)

    def _check_open_request(
        self, conn: SecureConnection, request: dict
    ) -> _Refusal | None:
        """Decide an open request. ``None`` accepts it."""
        device_id = request.get("device_id")
        if not isinstance(device_id, str) or DEVICE_ID_PATTERN.match(device_id) is None:
            return _Refusal("open_refused", CLOSE_OPEN_REFUSED)
        device_id = device_id.lower()
        conn.device_id = device_id
        pairing_secret = request.get("pairing_secret")
        approval_ticket = request.get("approval_ticket")
        if pairing_secret is not None and approval_ticket is not None:
            return _Refusal("open_refused", CLOSE_OPEN_REFUSED)
        try:
            if pairing_secret is not None:
                if conn.purpose is not Purpose.REQUESTS:
                    return _Refusal("pairing_refused", CLOSE_PAIRING_REFUSED)
                # A key on the list keeps its record's platform; only a new
                # key is judged by its hello.
                current = self._devices.get(conn.device_key)
                platform = current.platform if current is not None else conn.platform
                if platform == "web" and self._settings.refuse_browsers:
                    # The secret stays unused: the user can allow browsers
                    # and scan the same code again.
                    return _Refusal("browsers_refused", CLOSE_OPEN_REFUSED)
                if not consume_pairing_secret(self._directory, pairing_secret):
                    logger.warning(
                        "secure.pairing_refused platform=%s", conn.platform
                    )
                    return _Refusal("pairing_refused", CLOSE_PAIRING_REFUSED)
                record = self._devices.enrol(
                    device_key=conn.device_key,
                    name=conn.device_name,
                    platform=conn.platform,
                    device_id=device_id,
                    added_by=ADDED_BY_PAIRING,
                )
                logger.info(
                    "secure.device_enrolled device=%s name=%r",
                    conn.device_label, conn.device_name,
                )
                if self._on_enrolled is not None:
                    self._on_enrolled(record)
                return None
            record = self._devices.get(conn.device_key)
            if record is None:
                if self.uses_replaced_key(conn):
                    return _Refusal("open_refused", CLOSE_HANDSHAKE_FAILED)
                # A listed device needs no ticket, so a ticket that arrives
                # again after the enrolment changes nothing.
                if approval_ticket is not None and conn.purpose is Purpose.REQUESTS:
                    refusal = self._enrol_by_ticket(conn, device_id, approval_ticket)
                    if refusal is not None:
                        return refusal
                else:
                    return _Refusal("device_not_enrolled", CLOSE_DEVICE_NOT_ENROLLED)
            elif record.platform == "web" and self._settings.refuse_browsers:
                return _Refusal("browsers_refused", CLOSE_OPEN_REFUSED)
            old_name = self._devices.touch(
                conn.device_key, device_id=device_id, name=conn.device_name
            )
            if old_name is not None:
                logger.info("secure.device_renamed device=%s", conn.device_label)
                audit_event(
                    "secure_channel.device_renamed",
                    actor=f"device:{conn.device_key[:16]}",
                    target=conn.device_name,
                    previous=old_name,
                )
        except SecureStoreError as exc:
            logger.error("secure.device_list_unusable: %s", exc)
            return _Refusal("open_refused", CLOSE_OPEN_REFUSED)
        return None

    def _enrol_by_ticket(
        self, conn: SecureConnection, device_id: str, ticket: object
    ) -> _Refusal | None:
        """Enrol the unknown device of ``conn`` when its approval ticket is valid.

        The checks run in the order of PROTOCOL.md, "Secure channel approval
        ticket". Nothing in the ticket is read before its tag is checked,
        except the approver key that selects the device record.
        """

        def refused(reason: str) -> _Refusal:
            logger.warning(
                "secure.approval_refused reason=%s platform=%s", reason, conn.platform
            )
            return _Refusal("approval_refused", CLOSE_PAIRING_REFUSED, reason)

        try:
            sealed = parse_ticket(ticket)
        except ValueError:
            return refused(REASON_INVALID)
        approver_key = sealed.approver_key.hex()
        approver = self._devices.get(approver_key)
        if approver is None:
            return refused(REASON_APPROVER_NOT_ENROLLED)
        if approver.platform == "web":
            return refused(REASON_APPROVER_IS_BROWSER)
        try:
            grant = open_ticket(
                sealed,
                agent_key=self.current_agent_key(),
                agent_id=self._agent_id(),
                device_key=bytes.fromhex(conn.device_key),
            )
        except ValueError:
            return refused(REASON_INVALID)
        if grant.platform != conn.platform or grant.device_id != device_id:
            return refused(REASON_INVALID)
        if not order_in_window(grant.ordered_at, int(self.wall_clock())):
            return refused(REASON_OUT_OF_DATE)
        if self._devices.removed_later(conn.device_key, device_id, grant.ordered_at):
            return refused(REASON_REMOVED_LATER)
        if grant.platform == "web" and self._settings.refuse_browsers:
            # The ticket stays valid: the user can allow browsers again.
            return _Refusal("browsers_refused", CLOSE_OPEN_REFUSED)
        try:
            record, created = self._devices.approve(
                device_key=conn.device_key,
                name=conn.device_name,
                platform=grant.platform,
                device_id=device_id,
                approved_by=approver_key,
                ordered_at=grant.ordered_at,
            )
        except DeviceRemovedLater:
            return refused(REASON_REMOVED_LATER)
        if created:
            logger.info(
                "secure.device_approved_by_ticket device=%s by=%s:%s",
                conn.device_label, approver.platform, approver_key[:12],
            )
            if self._on_enrolled is not None:
                self._on_enrolled(record)
        return None


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def sort_devices(records) -> list[DeviceRecord]:
    return sorted(records, key=lambda r: (r.added_at, r.device_key))


def _list_digest(records, refuse_browsers: bool, strict_mode: bool) -> tuple:
    """What a device list notice shows. The times of use are left out: they
    change with every connection and are no news."""
    return (
        refuse_browsers,
        strict_mode,
        tuple(
            sorted(
                (r.device_key, r.name, r.platform, r.added_by, r.approved_by or "")
                for r in records
            )
        ),
    )


async def _send_quietly(conn: SecureConnection, message: bytes) -> None:
    try:
        await conn.send(message)
    except ConnectionClosed:
        pass


def _parse_json_object(message: bytes | None) -> dict:
    if message is None:
        raise MessageRefused("expected a message")
    return parse_json_object(message)


def parse_json_object(message: bytes) -> dict:
    """A JSON object from a decrypted message, or ``MessageRefused``."""
    try:
        value = json.loads(message.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise MessageRefused("not valid JSON") from exc
    if not isinstance(value, dict):
        raise MessageRefused("not a JSON object")
    return value


__all__ = [
    "CLOSE_AGENT_TRANSIENT",
    "CLOSE_DEVICE_NOT_ENROLLED",
    "CLOSE_HANDSHAKE_FAILED",
    "CLOSE_OPEN_REFUSED",
    "CLOSE_PAIRING_REFUSED",
    "CLOSE_QUEUE_FULL",
    "CLOSE_RECORD_INVALID",
    "CLOSE_TIMEOUT",
    "ConnectionClosed",
    "MessageRefused",
    "PurposeHandler",
    "SecureConnection",
    "SecureConnections",
    "Timings",
    "parse_json_object",
]
