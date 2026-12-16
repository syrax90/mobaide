"""Mobile-facing WebSocket relay endpoints.

Four endpoints that mirror the agent's existing WS API surface:
- /relay/ws/session/{agent_id}/{session_id}  — binary PTY relay
- /relay/ws/sessions/{agent_id}              — session list relay
- /relay/ws/events/{agent_id}                — events relay
- /relay/ws/autoscan/{agent_id}              — per-mobile auto-scan stream

The relay never inspects inner frame content (opaque relay).
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from ..auth.dependencies import (
    WebSocketAuthError,
    token_predates_device_revoke,
    ws_authenticate_mobile,
)
from ..auth.models import MobileTokenPayload
from ..monitoring import record_send_queue_drop
from .channel_stats import MODE_PLAINTEXT, note_channel_use
from .envelope import (
    CH_AUTOSCAN,
    CH_CONTROL,
    CH_SESSION_IO,
    SECURE_CHANNEL_MIN_PROTOCOL_VERSION,
    SECURE_CHANNEL_REQUIRED_CLOSE_CODE,
    SECURE_CHANNEL_REQUIRED_REASON,
    encode,
)
from .routing import (
    WS_CLOSE_AGENT_TRANSIENT_OFFLINE,
    WS_CLOSE_AUTH_FAILED,
    WS_CLOSE_STREAM_DESYNC,
    MobileClient,
    RoutingTable,
    safe_send_reason_and_close,
    try_enqueue_control,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/relay")

# Bound on the desync close: the queue filled because this peer stopped
# reading, so the close frame can stall like the frames before it.
_DESYNC_CLOSE_TIMEOUT_S = 5.0


def _send_session_lifecycle(
    routing: RoutingTable,
    agent_id: str,
    session_id: str,
    event: str,
) -> None:
    """Push a session-lifecycle control frame onto the agent's send queue.

    Best-effort: silently drops when the agent is offline; warns when the
    queue is saturated. A saturated queue requires ~10k pending frames,
    which implies a stuck agent — the agent's next tunnel reconnect will
    replay attach for every still-attached mobile via the loop in
    ``agent_ws.agent_tunnel``.
    """
    conn = routing.get_agent(agent_id)
    if conn is None:
        return
    if not try_enqueue_control(
        conn, {"type": event, "session_id": session_id}
    ):
        logger.warning(
            "relay.session_lifecycle.drop agent=%s session=%s event=%s — agent queue full",
            agent_id,
            session_id,
            event,
        )


def notify_plaintext_streams(routing: RoutingTable, agent_id: str) -> None:
    """Tell the agent how many plaintext clients listen to each of its streams.

    The message holds the full counts, so a lost one is repaired by the next.
    Only a proto-v8 agent gets it.
    """
    conn = routing.get_agent(agent_id)
    if conn is None:
        return
    if (conn.protocol_version or 0) < SECURE_CHANNEL_MIN_PROTOCOL_VERSION:
        # An older agent has no handler for this notice and would log a
        # warning for each one. It sends every stream anyway.
        return
    body = {"type": "plaintext_streams", **routing.plaintext_stream_counts(agent_id)}
    if not try_enqueue_control(conn, body):
        logger.warning(
            "relay.plaintext_streams.drop agent=%s — agent queue full", agent_id
        )


_aside_close_tasks: set[asyncio.Task] = set()


def close_plaintext_for_strict_agent(routing: RoutingTable, agent_id: str) -> int:
    """Close every plaintext connection of an agent in strict mode.

    The agent would refuse what they carry, and the close code tells the
    device why, so it does not wait in silence. The clients leave routing at
    once; each close runs aside with a time limit, because a peer that stopped
    reading can hold a close frame, and the caller is the agent tunnel reader.
    """
    clients = routing.take_plaintext_mobiles(agent_id)
    if not clients:
        return 0
    logger.info(
        "relay.strict_mode.plaintext_closed agent=%s count=%d", agent_id, len(clients)
    )
    notify_plaintext_streams(routing, agent_id)
    for client in clients:
        close_aside(
            client.websocket,
            SECURE_CHANNEL_REQUIRED_CLOSE_CODE,
            SECURE_CHANNEL_REQUIRED_REASON,
        )
    return len(clients)


def close_aside(websocket: WebSocket, code: int, reason: str) -> None:
    """Run ``close_bounded`` as a background task the caller does not await."""
    task = asyncio.create_task(
        close_bounded(websocket, code, reason), name="relay-close-aside"
    )
    _aside_close_tasks.add(task)
    task.add_done_callback(_aside_close_tasks.discard)


async def close_bounded(websocket: WebSocket, code: int, reason: str) -> None:
    """Close the socket, giving up after a time limit and on any error."""
    try:
        await asyncio.wait_for(
            websocket.close(code=code, reason=reason), timeout=_DESYNC_CLOSE_TIMEOUT_S
        )
    except Exception:
        pass


def _unregister_plaintext(
    routing: RoutingTable, agent_id: str, channel_key: str, client: MobileClient
) -> None:
    routing.unregister_mobile(agent_id, channel_key, client)
    notify_plaintext_streams(routing, agent_id)


def _request_events_snapshot(routing: RoutingTable, agent_id: str) -> None:
    """Ask the agent to republish the current sessions / workspaces snapshots.

    The agent forwards only live ``event_bus`` updates to mobiles on the
    ``events`` channel, so a mobile that connects after the last state
    change would otherwise see an empty reactive store. This request tells
    the agent to re-emit a ``sessions.changed`` (and ``projects.changed``)
    envelope now so the fresh mobile seeds its repositories.

    Silent drop on offline agent (mobiles are already being closed with
    code 4012 ``WS_CLOSE_AGENT_TRANSIENT_OFFLINE`` in that case). Warn on
    saturated agent queue — the next agent tunnel reconnect will still
    resend its full snapshot.
    """
    conn = routing.get_agent(agent_id)
    if conn is None:
        return
    if not try_enqueue_control(conn, {"type": "request_events_snapshot"}):
        logger.warning(
            "relay.events_snapshot.drop agent=%s — agent queue full",
            agent_id,
        )


async def _validate_mobile_connection(
    websocket: WebSocket, agent_id: str, *, plaintext: bool = True
) -> MobileTokenPayload | None:
    """Authenticate and validate pairing. Returns the token payload or None on failure."""
    try:
        payload = await ws_authenticate_mobile(websocket)
    except WebSocketAuthError:
        return None

    if payload.agent_id != agent_id:
        await websocket.close(code=4003, reason="Token not valid for this agent")
        return None

    db = websocket.app.state.db
    if not await db.is_agent_owner(agent_id, payload.user_id):
        await websocket.close(code=4003, reason="User does not own this agent")
        return None

    routing: RoutingTable = websocket.app.state.routing
    if not routing.is_agent_online(agent_id):
        await websocket.close(
            code=WS_CLOSE_AGENT_TRANSIENT_OFFLINE,
            reason="Agent is offline",
        )
        return None
    agent = routing.get_agent(agent_id)
    if plaintext and agent is not None and agent.strict_mode:
        await websocket.close(
            code=SECURE_CHANNEL_REQUIRED_CLOSE_CODE,
            reason=SECURE_CHANNEL_REQUIRED_REASON,
        )
        return None

    return payload


async def _register_mobile(
    websocket: WebSocket,
    agent_id: str,
    channel_key: str,
    client: MobileClient,
    payload: MobileTokenPayload,
) -> bool:
    """Register ``client``, then re-check its device was not revoked meanwhile.

    A revoke whose ``disconnect_device`` ran between authentication and
    registration found nothing to close. Registering first and checking
    after closes that gap: a later revoke sees the client in routing, and
    an earlier one is caught here. Returns False (socket closed) on a hit.
    """
    routing: RoutingTable = websocket.app.state.routing
    routing.register_mobile(agent_id, channel_key, client)
    if await token_predates_device_revoke(websocket, payload.sub, payload.iat):
        routing.unregister_mobile(agent_id, channel_key, client)
        await safe_send_reason_and_close(
            websocket, WS_CLOSE_AUTH_FAILED, "device_revoked"
        )
        return False
    if not channel_key.startswith("secure:"):
        note_channel_use(websocket.app, agent_id, payload.sub, MODE_PLAINTEXT)
        # Before the attach or snapshot notice that the caller sends next.
        notify_plaintext_streams(routing, agent_id)
    return True


@router.websocket("/ws/session/{agent_id}/{session_id}")
async def relay_session_io(
    websocket: WebSocket, agent_id: str, session_id: str
) -> None:
    """Binary PTY relay — bidirectional."""
    payload = await _validate_mobile_connection(websocket, agent_id)
    if payload is None:
        return
    device_id = payload.sub

    routing: RoutingTable = websocket.app.state.routing
    client = MobileClient(device_id=device_id, websocket=websocket)
    channel_key = f"session_io:{session_id}"
    if not await _register_mobile(
        websocket, agent_id, channel_key, client, payload
    ):
        return

    _send_session_lifecycle(
        routing, agent_id, session_id, "mobile_session_attach"
    )

    reader_task = asyncio.create_task(
        _session_reader(websocket, agent_id, session_id, routing),
        name=f"mobile-reader-{device_id}-{session_id}",
    )
    writer_task = asyncio.create_task(
        _mobile_writer(websocket, client, binary=True),
        name=f"mobile-writer-{device_id}-{session_id}",
    )
    # Fires when the fan-out could not queue a PTY frame for this client. The
    # stream now has a hole, and only a reconnect (which replays the ring)
    # repairs it.
    desync_task = asyncio.create_task(
        client.desynced.wait(),
        name=f"mobile-desync-{device_id}-{session_id}",
    )

    try:
        done, pending = await asyncio.wait(
            {reader_task, writer_task, desync_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        if desync_task in done:
            await _close_desynced(
                websocket, agent_id, channel_key, session_id, client, routing
            )
    finally:
        _unregister_plaintext(routing, agent_id, channel_key, client)
        _send_session_lifecycle(
            routing, agent_id, session_id, "mobile_session_detach"
        )


@router.websocket("/ws/sessions/{agent_id}")
async def relay_sessions_list(websocket: WebSocket, agent_id: str) -> None:
    """Session list relay — agent-to-mobile only."""
    await _relay_to_mobile_only(websocket, agent_id, "sessions_list")


@router.websocket("/ws/events/{agent_id}")
async def relay_events(websocket: WebSocket, agent_id: str) -> None:
    """Events relay — agent-to-mobile only."""
    await _relay_to_mobile_only(websocket, agent_id, "events")


async def _relay_to_mobile_only(
    websocket: WebSocket, agent_id: str, channel_key: str
) -> None:
    """Relay one agent-to-mobile JSON channel.

    Inbound frames are dropped, but a reader runs beside the writer: uvicorn
    reports a client close only through ``receive()``, so without it the client
    stays registered and graceful shutdown waits on this endpoint.
    """
    payload = await _validate_mobile_connection(websocket, agent_id)
    if payload is None:
        return
    device_id = payload.sub

    routing: RoutingTable = websocket.app.state.routing
    client = MobileClient(device_id=device_id, websocket=websocket)
    if not await _register_mobile(
        websocket, agent_id, channel_key, client, payload
    ):
        return

    _request_events_snapshot(routing, agent_id)

    reader_task = asyncio.create_task(
        _mobile_reader(websocket, client),
        name=f"mobile-{channel_key}-reader-{device_id}",
    )
    writer_task = asyncio.create_task(
        _mobile_writer(websocket, client, binary=False),
        name=f"mobile-{channel_key}-writer-{device_id}",
    )
    try:
        await asyncio.wait(
            {reader_task, writer_task}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        # Cancel both, not only the pending one, so neither outlives the
        # endpoint when the endpoint itself is cancelled.
        reader_task.cancel()
        writer_task.cancel()
        _unregister_plaintext(routing, agent_id, channel_key, client)


@router.websocket("/ws/autoscan/{agent_id}")
async def relay_autoscan(websocket: WebSocket, agent_id: str) -> None:
    """Per-mobile auto-scan stream relay — bidirectional JSON text.

    Allocates a fresh ``subscription_id`` for this connection so each
    mobile owns independent ``resume_from_seq`` / ``subscribe_set`` state
    on the agent side. The agent is notified by a CH_CONTROL
    ``open_autoscan`` message on connect and a ``close_autoscan`` on
    teardown so it can spawn / cancel the matching stream task.
    """
    payload = await _validate_mobile_connection(websocket, agent_id)
    if payload is None:
        return
    device_id = payload.sub

    routing: RoutingTable = websocket.app.state.routing
    subscription_id = uuid.uuid4().hex
    channel_key = f"autoscan:{subscription_id}"
    client = MobileClient(device_id=device_id, websocket=websocket)
    if not await _register_mobile(
        websocket, agent_id, channel_key, client, payload
    ):
        return

    agent_conn = routing.get_agent(agent_id)
    if agent_conn is None:
        routing.unregister_mobile(agent_id, channel_key, client)
        await websocket.close(
            code=WS_CLOSE_AGENT_TRANSIENT_OFFLINE,
            reason="Agent is offline",
        )
        return

    open_msg = json.dumps({
        "type": "open_autoscan",
        "subscription_id": subscription_id,
    }).encode()
    try:
        agent_conn.send_queue.put_nowait(encode(CH_CONTROL, "", open_msg))
    except asyncio.QueueFull:
        record_send_queue_drop("autoscan_open")
        logger.warning(
            "relay.autoscan.open_drop agent=%s device=%s — agent queue full",
            agent_id, device_id,
        )
        routing.unregister_mobile(agent_id, channel_key, client)
        await websocket.close(code=1013, reason="Agent busy")
        return

    reader_task = asyncio.create_task(
        _autoscan_reader(websocket, agent_id, subscription_id, routing),
        name=f"mobile-autoscan-reader-{device_id}-{subscription_id}",
    )
    writer_task = asyncio.create_task(
        _mobile_writer(websocket, client, binary=False),
        name=f"mobile-autoscan-writer-{device_id}-{subscription_id}",
    )

    try:
        done, pending = await asyncio.wait(
            {reader_task, writer_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
    finally:
        routing.unregister_mobile(agent_id, channel_key, client)
        current_agent = routing.get_agent(agent_id)
        if current_agent is not None:
            close_msg = json.dumps({
                "type": "close_autoscan",
                "subscription_id": subscription_id,
            }).encode()
            try:
                current_agent.send_queue.put_nowait(
                    encode(CH_CONTROL, "", close_msg)
                )
            except asyncio.QueueFull:
                record_send_queue_drop("autoscan_close")


async def _autoscan_reader(
    websocket: WebSocket,
    agent_id: str,
    subscription_id: str,
    routing: RoutingTable,
) -> None:
    """Forward mobile text frames to the agent as CH_AUTOSCAN envelopes."""
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            text = msg.get("text")
            if text is None:
                continue
            envelope = encode(CH_AUTOSCAN, subscription_id, text.encode("utf-8"))
            agent_conn = routing.get_agent(agent_id)
            if agent_conn is None:
                return
            try:
                agent_conn.send_queue.put_nowait(envelope)
            except asyncio.QueueFull:
                record_send_queue_drop("mobile_to_agent_autoscan")
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.exception(
            "relay.autoscan.reader_error agent=%s sub=%s: %s",
            agent_id, subscription_id, exc,
        )


async def _session_reader(
    websocket: WebSocket,
    agent_id: str,
    session_id: str,
    routing: RoutingTable,
) -> None:
    """Read binary frames from mobile and forward to agent via envelope."""
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                return
            data = msg.get("bytes")
            if data is None:
                continue
            envelope = encode(CH_SESSION_IO, session_id, data)
            agent_conn = routing.get_agent(agent_id)
            if agent_conn is None:
                return  # Agent disconnected
            try:
                agent_conn.send_queue.put_nowait(envelope)
            except asyncio.QueueFull:
                # Drop frame (slow agent); rate visible in monitoring.sample.
                record_send_queue_drop("mobile_to_agent_session_io")
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.exception(
            "relay.session_reader_error agent=%s session=%s: %s",
            agent_id, session_id, exc,
        )


async def _close_desynced(
    websocket: WebSocket,
    agent_id: str,
    channel_key: str,
    session_id: str,
    client: MobileClient,
    routing: RoutingTable,
) -> None:
    """Drop a holed session_io client and close it with WS_CLOSE_STREAM_DESYNC.

    Unregisters and empties the queue before the close, so no frame from after
    the hole can reach the socket during the close window.
    """
    routing.unregister_mobile(agent_id, channel_key, client)
    while True:
        try:
            client.send_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
    try:
        await asyncio.wait_for(
            websocket.close(
                code=WS_CLOSE_STREAM_DESYNC, reason="Stream desynchronized"
            ),
            timeout=_DESYNC_CLOSE_TIMEOUT_S,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "relay.stream_desync.close_timeout device=%s session=%s",
            client.device_id,
            session_id,
        )
    except Exception:
        # Already closed by the peer; same as safe_send_reason_and_close.
        pass


async def _mobile_reader(websocket: WebSocket, client: MobileClient) -> None:
    """Drop inbound frames and return once the client disconnects."""
    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                return
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.exception(
            "relay.mobile_reader_error device=%s: %s", client.device_id, exc
        )


async def _mobile_writer(
    websocket: WebSocket, client: MobileClient, *, binary: bool
) -> None:
    """Drain the mobile client's send queue and write to WebSocket."""
    try:
        while True:
            data = await client.send_queue.get()
            if binary:
                await websocket.send_bytes(
                    data if isinstance(data, bytes) else data.encode()
                )
            else:
                await websocket.send_text(
                    data if isinstance(data, str) else data.decode()
                )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.exception(
            "relay.mobile_writer_error device=%s: %s", client.device_id, exc
        )
