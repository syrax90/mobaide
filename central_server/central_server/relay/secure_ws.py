"""Device-facing relay endpoint for secure channel connections (proto-v8).

One route carries every purpose. The relay gives each connection a
connection ID, tells the agent when the connection opens and closes, and moves
binary messages in both directions as ``CH_SECURE`` envelopes. It never reads
them: each one is a handshake message or an encrypted record.

A record must never be dropped, because the receiver counts records. So a full
queue closes the connection with 4025 instead; the device then reconnects with
a new handshake.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from ..monitoring import record_send_queue_drop
from .channel_stats import MODE_SECURE, note_channel_use, note_secure_close
from .envelope import (
    CH_SECURE,
    SECURE_CHANNEL_CLOSE_CODE_MAX,
    SECURE_CHANNEL_CLOSE_CODE_MIN,
    SECURE_CHANNEL_MIN_PROTOCOL_VERSION,
    SECURE_CHANNEL_QUEUE_FULL_CLOSE_CODE,
    SECURE_CHANNEL_UNAVAILABLE_CLOSE_CODE,
    encode,
)
from .mobile_ws import _register_mobile, _validate_mobile_connection
from .routing import (
    WS_CLOSE_AGENT_TRANSIENT_OFFLINE,
    AgentConnection,
    MobileClient,
    RoutingTable,
    try_enqueue_control,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/relay")

SECURE_PURPOSES = frozenset(
    {"session_io", "sessions_list", "events", "autoscan", "requests"}
)
# The Noise limit: one handshake message or one record.
MAX_SECURE_FRAME_BYTES = 65_535
_MAX_SESSION_ID_BYTES = 255

# Agent → device queue of one connection. Sized for one 16 MiB message plus
# a terminal replay behind it.
DEVICE_QUEUE_MAX_FRAMES = 4096
DEVICE_QUEUE_MAX_BYTES = 24 * 1024 * 1024
# Device → agent: bytes of secure frames waiting in one agent's tunnel queue,
# over all of its secure connections.
AGENT_QUEUE_MAX_SECURE_BYTES = 32 * 1024 * 1024

_WS_CLOSE_MESSAGE_TOO_BIG = 1009
_WS_CLOSE_UNSUPPORTED_DATA = 1003


@dataclass(eq=False)
class _CloseOrder:
    """Queued behind the records that the agent sent before it."""

    code: int
    reason: str


@dataclass(eq=False)
class SecureClient(MobileClient):
    """One secure connection of a device."""

    connection_id: str = ""
    queued_bytes: int = 0
    closing: bool = False
    # The code that ended the connection: the close that the relay ordered
    # (its own, or the agent's), else the device's close frame.
    close_code: int | None = None
    device_close_code: int | None = None
    # One slot more than the frame limit, so a close order always fits.
    send_queue: asyncio.Queue = field(
        default_factory=lambda: asyncio.Queue(maxsize=DEVICE_QUEUE_MAX_FRAMES + 1)
    )


def secure_channel_key(connection_id: str) -> str:
    return f"secure:{connection_id}"


def _find_client(
    routing: RoutingTable, agent_id: str, connection_id: str
) -> SecureClient | None:
    for client in routing.get_mobile_clients(
        agent_id, secure_channel_key(connection_id)
    ):
        if isinstance(client, SecureClient):
            return client
    return None


def _order_close(client: SecureClient, code: int, reason: str) -> None:
    """Close the device socket after the frames already queued for it."""
    if client.closing:
        return
    client.closing = True
    client.close_code = code
    client.send_queue.put_nowait(_CloseOrder(code, reason))


def _drop_queue_and_close(client: SecureClient, code: int, reason: str) -> None:
    """Close now, without the queued frames: a gap breaks the channel anyway."""
    client.closing = True
    while True:
        try:
            client.send_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
    client.queued_bytes = 0
    client.close_code = code
    client.send_queue.put_nowait(_CloseOrder(code, reason))


def deliver_to_device(
    routing: RoutingTable, agent_id: str, connection_id: str, payload: bytes
) -> None:
    """Queue one agent frame for its device connection, or close that connection."""
    client = _find_client(routing, agent_id, connection_id)
    if client is None or client.closing:
        return
    if (
        client.send_queue.qsize() >= DEVICE_QUEUE_MAX_FRAMES
        or client.queued_bytes + len(payload) > DEVICE_QUEUE_MAX_BYTES
    ):
        record_send_queue_drop("secure_agent_to_device")
        logger.warning(
            "relay.secure.queue_full direction=agent_to_device agent=%s "
            "connection=%s queued_bytes=%d",
            agent_id, connection_id, client.queued_bytes,
        )
        _drop_queue_and_close(
            client, SECURE_CHANNEL_QUEUE_FULL_CLOSE_CODE, "secure_channel_queue_full"
        )
        return
    client.queued_bytes += len(payload)
    client.send_queue.put_nowait(payload)


def close_from_agent(
    routing: RoutingTable, agent_id: str, connection_id: object, code: object
) -> None:
    """The agent asked the relay to close one device connection with ``code``."""
    if not isinstance(connection_id, str) or not connection_id:
        return
    client = _find_client(routing, agent_id, connection_id)
    if client is None:
        return
    close_code = 1000
    if (
        isinstance(code, int)
        and not isinstance(code, bool)
        and (
            SECURE_CHANNEL_CLOSE_CODE_MIN <= code <= SECURE_CHANNEL_CLOSE_CODE_MAX
            or code == WS_CLOSE_AGENT_TRANSIENT_OFFLINE
        )
    ):
        close_code = code
    _order_close(client, close_code, "secure_channel_closed")


def close_all_for_agent(routing: RoutingTable, agent_id: str) -> int:
    """Close every secure connection of an agent whose tunnel was replaced.

    The new tunnel knows none of the old connection IDs.
    """
    closed = 0
    for client in routing.get_all_mobile_for_agent(agent_id):
        if isinstance(client, SecureClient) and not client.closing:
            _drop_queue_and_close(
                client, WS_CLOSE_AGENT_TRANSIENT_OFFLINE, "Agent reconnected"
            )
            closed += 1
    return closed


def note_secure_frame_sent(conn: AgentConnection, envelope: bytes) -> None:
    """Called by the tunnel writer for each envelope that left the agent queue."""
    if envelope[:1] == bytes([CH_SECURE]):
        conn.secure_bytes_queued = max(0, conn.secure_bytes_queued - len(envelope))


def _enqueue_for_agent(conn: AgentConnection, envelope: bytes) -> bool:
    if conn.secure_bytes_queued + len(envelope) > AGENT_QUEUE_MAX_SECURE_BYTES:
        return False
    try:
        conn.send_queue.put_nowait(envelope)
    except asyncio.QueueFull:
        return False
    conn.secure_bytes_queued += len(envelope)
    return True


@router.websocket("/ws/secure/{agent_id}/{purpose}")
async def relay_secure(websocket: WebSocket, agent_id: str, purpose: str) -> None:
    """One secure channel connection: opaque binary frames in both directions."""
    payload = await _validate_mobile_connection(websocket, agent_id, plaintext=False)
    if payload is None:
        return
    device_id = payload.sub

    session_id = websocket.query_params.get("session_id", "")
    if (
        purpose not in SECURE_PURPOSES
        or (purpose == "session_io") != bool(session_id)
        or len(session_id.encode("utf-8")) > _MAX_SESSION_ID_BYTES
    ):
        await websocket.close(
            code=_WS_CLOSE_UNSUPPORTED_DATA, reason="Unknown secure channel purpose"
        )
        return

    routing: RoutingTable = websocket.app.state.routing
    agent_conn = routing.get_agent(agent_id)
    if agent_conn is None:
        await websocket.close(
            code=WS_CLOSE_AGENT_TRANSIENT_OFFLINE, reason="Agent is offline"
        )
        return
    if (
        not agent_conn.secure_channel
        or (agent_conn.protocol_version or 0) < SECURE_CHANNEL_MIN_PROTOCOL_VERSION
    ):
        await websocket.close(
            code=SECURE_CHANNEL_UNAVAILABLE_CLOSE_CODE,
            reason="secure_channel_unavailable",
        )
        return

    connection_id = uuid.uuid4().hex
    channel_key = secure_channel_key(connection_id)
    client = SecureClient(
        device_id=device_id, websocket=websocket, connection_id=connection_id
    )
    if not await _register_mobile(websocket, agent_id, channel_key, client, payload):
        return

    # The agent may have reconnected during the revoke check above.
    agent_conn = routing.get_agent(agent_id)
    open_notice: dict[str, object] = {
        "type": "secure_open",
        "connection_id": connection_id,
        "purpose": purpose,
    }
    if session_id:
        open_notice["session_id"] = session_id
    if agent_conn is None or not try_enqueue_control(agent_conn, open_notice):
        routing.unregister_mobile(agent_id, channel_key, client)
        await websocket.close(
            code=SECURE_CHANNEL_QUEUE_FULL_CLOSE_CODE,
            reason="secure_channel_queue_full",
        )
        return

    note_channel_use(websocket.app, agent_id, device_id, MODE_SECURE)

    reader_task = asyncio.create_task(
        _device_reader(websocket, agent_id, client, routing),
        name=f"secure-reader-{connection_id}",
    )
    writer_task = asyncio.create_task(
        _device_writer(websocket, client),
        name=f"secure-writer-{connection_id}",
    )
    try:
        await asyncio.wait(
            {reader_task, writer_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if reader_task.done() and not writer_task.done() and client.closing:
            # The reader ordered a close: let the writer send it.
            try:
                await asyncio.wait_for(writer_task, timeout=5.0)
            except (asyncio.TimeoutError, Exception):
                pass
    finally:
        for task in (reader_task, writer_task):
            task.cancel()
        routing.unregister_mobile(agent_id, channel_key, client)
        end_code = (
            client.close_code
            if client.close_code is not None
            else client.device_close_code
        )
        if end_code is not None:
            note_secure_close(websocket.app, device_id, end_code)
        current_agent = routing.get_agent(agent_id)
        if current_agent is not None and not try_enqueue_control(
            current_agent, {"type": "secure_close", "connection_id": connection_id}
        ):
            # The agent's own liveness limit frees the connection.
            logger.warning(
                "relay.secure.close_notice_drop agent=%s connection=%s",
                agent_id, connection_id,
            )
        try:
            await websocket.close()
        except Exception:
            pass


async def _device_reader(
    websocket: WebSocket,
    agent_id: str,
    client: SecureClient,
    routing: RoutingTable,
) -> None:
    """Forward device frames to the agent. A frame that cannot be queued closes."""
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                code = msg.get("code")
                if isinstance(code, int):
                    client.device_close_code = code
                return
            data = msg.get("bytes")
            if data is None:
                continue
            if len(data) > MAX_SECURE_FRAME_BYTES:
                _drop_queue_and_close(
                    client, _WS_CLOSE_MESSAGE_TOO_BIG, "Secure frame too long"
                )
                return
            agent_conn = routing.get_agent(agent_id)
            if agent_conn is None:
                return
            if not _enqueue_for_agent(
                agent_conn, encode(CH_SECURE, client.connection_id, data)
            ):
                record_send_queue_drop("secure_device_to_agent")
                logger.warning(
                    "relay.secure.queue_full direction=device_to_agent agent=%s "
                    "connection=%s",
                    agent_id, client.connection_id,
                )
                _drop_queue_and_close(
                    client,
                    SECURE_CHANNEL_QUEUE_FULL_CLOSE_CODE,
                    "secure_channel_queue_full",
                )
                return
    except WebSocketDisconnect as exc:
        client.device_close_code = exc.code
    except Exception as exc:
        logger.exception(
            "relay.secure.reader_error agent=%s connection=%s: %s",
            agent_id, client.connection_id, exc,
        )


async def _device_writer(websocket: WebSocket, client: SecureClient) -> None:
    """Drain the connection's queue to the device; a close order ends it."""
    try:
        while True:
            item = await client.send_queue.get()
            if isinstance(item, _CloseOrder):
                await websocket.close(code=item.code, reason=item.reason)
                return
            client.queued_bytes = max(0, client.queued_bytes - len(item))
            await websocket.send_bytes(item)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug(
            "relay.secure.writer_error connection=%s: %s", client.connection_id, exc
        )
