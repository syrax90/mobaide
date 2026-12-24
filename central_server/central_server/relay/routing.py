"""In-memory routing table for connected agents and mobile clients.

All operations are synchronous dict mutations — safe within a single
asyncio event loop without locks.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Coroutine, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket

from ..monitoring import record_send_queue_drop
from .envelope import CH_CONTROL, encode

logger = logging.getLogger(__name__)

# Application-defined WebSocket close codes in the 4000-4999 range
# (RFC 6455 §7.4.2). Documented here so the Android client and the
# server share one source of truth.
#
# 4001/4002/4003 are reserved by the Android WebSocketConnection for
# auth-failure / protocol-incompatibility / token-not-valid-for-agent
# semantics — admin force-disconnect must NOT collide with those or the
# client will wipe its session on what should be a transient boot.
WS_CLOSE_AUTH_FAILED = 4001  # credentials rejected (e.g. device revoked)
WS_CLOSE_ADMIN_FORCE_DISCONNECT = 4011  # non-destructive admin boot
WS_CLOSE_ADMIN_REVOKED = 4010  # admin unregistered the user/agent

# Transient agent-offline at relay-attach time. Distinct from
# WS_CLOSE_ADMIN_REVOKED (4010) because the agent may come back online at
# any moment — the mobile client SHOULD continue its normal exponential-
# backoff reconnect loop instead of treating the channel as permanently
# dead. Collapsing the two onto code 4010 used to be a latent bug: the
# Android side fell through unknown codes to scheduleReconnect(), so the
# protocol violation was invisible; once the client started honouring
# 4010 as "admin destructively unregistered", a transient agent restart
# would have permanently killed every per-agent socket on the device.
WS_CLOSE_AGENT_TRANSIENT_OFFLINE = 4012
# A session_io frame could not be queued for this mobile client. The byte
# stream has no sequence numbers, so the hole cannot be repaired in place: the
# relay closes the socket and the client's reconnect replays the ring.
WS_CLOSE_STREAM_DESYNC = 4013

# Control-frame type telling a removed agent to leave, on the live tunnel or as
# its auth reply. An agent from UNLINK_MIN_PROTOCOL_VERSION on only unlinks; an
# older one deletes itself from its host.
AGENT_UNINSTALL_TYPE = "agent_uninstall"
UNLINK_MIN_PROTOCOL_VERSION = 9


# How long a disconnect waits for its frames: a peer that stopped reading holds
# a send or a close until TCP gives up, which takes minutes.
_SEND_CLOSE_TIMEOUT_S = 5.0

_late_closes: set[asyncio.Task] = set()


async def wait_close_bounded(close: Coroutine[Any, Any, None], timeout: float) -> bool:
    """Wait up to ``timeout`` for ``close``; return False when the time ran out.

    The close is not cancelled at the limit: it goes on in the background, so
    a peer that reads again still gets the close and its endpoint ends. A
    cancelled close would leave that socket open with no routing entry.
    ``close`` must not raise.
    """
    task = asyncio.ensure_future(close)
    _late_closes.add(task)
    task.add_done_callback(_late_closes.discard)
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    except TimeoutError:
        return False
    return True


async def close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:
        pass


async def _send_reason_and_close(
    websocket: WebSocket, code: int, reason_code: str
) -> None:
    try:
        await websocket.send_text(json.dumps({"reason": reason_code}))
    except Exception:
        pass
    await close_quietly(websocket, code, reason_code)


async def safe_send_reason_and_close(
    websocket: WebSocket, code: int, reason_code: str
) -> None:
    """Send ``{"reason": reason_code}`` as a text frame, then close the WS.

    Both the send and the close are wrapped in try/except so an
    already-closed or never-accepted socket is a no-op rather than a
    raise (FastAPI issue #4672 — receiving a ``WebSocketDisconnect``
    on an already-closed socket is a known footgun). The caller waits at
    most ``_SEND_CLOSE_TIMEOUT_S``; the close goes on after that.
    """
    await wait_close_bounded(
        _send_reason_and_close(websocket, code, reason_code), _SEND_CLOSE_TIMEOUT_S
    )


async def _close_all(
    clients: Iterable[MobileClient | UserClient], code: int, reason_code: str
) -> None:
    """Close the sockets in parallel, so one stalled peer delays none of the rest."""
    await asyncio.gather(*(
        safe_send_reason_and_close(client.websocket, code, reason_code)
        for client in clients
    ))


def try_enqueue_control(
    conn: "AgentConnection | None", body: dict
) -> bool:
    """Encode a JSON ``body`` as a CH_CONTROL envelope and enqueue on ``conn``.

    Returns ``True`` if the frame was accepted by the queue, ``False`` if
    ``conn`` is ``None`` (agent offline) or the queue is saturated.
    Callers log their own context-specific warning on ``False`` because
    the two places this helper is called from (mobile connect in
    ``mobile_ws`` vs. agent reconnect replay in ``agent_ws``) want
    different operator-facing log messages.
    """
    if conn is None:
        return False
    envelope = encode(CH_CONTROL, "", json.dumps(body).encode())
    try:
        conn.send_queue.put_nowait(envelope)
        return True
    except asyncio.QueueFull:
        record_send_queue_drop("control")
        return False


def broadcast_user_event(
    routing: "RoutingTable",
    user_id: str,
    event_type: str,
    payload: dict,
) -> None:
    """Push a JSON envelope ``{"type": event_type, "payload": payload}`` to
    every user-scoped client of ``user_id``. Non-blocking; drops on a full
    queue with a WARN log because the client re-syncs via REST on its next
    reconnect.

    This is the single fan-out helper for user-scoped events
    (``agent.status_changed``, ``template.*``, ...). New event types add a
    caller, never a copy of this loop.
    """
    envelope = json.dumps({"type": event_type, "payload": payload})
    for client in routing.get_user_clients(user_id):
        try:
            client.send_queue.put_nowait(envelope)
        except asyncio.QueueFull:
            record_send_queue_drop("user_event")
            logger.warning(
                "user_events.queue_full user_id=%s device=%s — "
                "dropping %s event",
                user_id,
                client.device_id,
                event_type,
            )

# Bounded queues to prevent memory exhaustion from slow clients.
_AGENT_QUEUE_SIZE = 10_000
_MOBILE_QUEUE_SIZE = 5_000


@dataclass
class AgentConnection:
    agent_id: str
    websocket: WebSocket
    conn_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Owner resolved at registration time so status broadcasts don't require
    # an async DB hit on the disconnect path.
    owner_user_id: str | None = None
    # Negotiated wire-protocol version of THIS tunnel, stamped synchronously
    # at registration. Gates that must match the live connection (e.g. the
    # custom-agent-type resolved_command injection) read this instead of the
    # DB row, which two overlapping tunnels can leave describing the other
    # connection.
    protocol_version: int | None = None
    # The version string of THIS tunnel's auth message, for the rollout counts.
    agent_version: str | None = None
    # The agent said in its auth message that it serves secure connections.
    secure_channel: bool = False
    # The agent is in strict mode (auth capability, then ``secure_mode``
    # notices). Only a hint for clear answers: the agent refuses by itself.
    strict_mode: bool = False
    # The agent keeps its own custom agent types and resolves their commands.
    custom_agent_types: bool = False
    # The agent serves dev-server previews (PROTOCOL.md, "Dev-server preview").
    preview: bool = False
    send_queue: asyncio.Queue[bytes] = field(
        default_factory=lambda: asyncio.Queue(maxsize=_AGENT_QUEUE_SIZE)
    )
    # Bytes of CH_SECURE envelopes waiting in ``send_queue`` (relay/secure_ws.py).
    secure_bytes_queued: int = 0
    connected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_heartbeat: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


@dataclass(eq=False)
class MobileClient:
    """Mobile client connection with identity-based equality so instances can be stored in sets despite mutable Queue fields."""

    device_id: str
    websocket: WebSocket
    send_queue: asyncio.Queue[bytes | str] = field(
        default_factory=lambda: asyncio.Queue(maxsize=_MOBILE_QUEUE_SIZE)
    )
    # Set once a frame on an ordered channel could not be queued; the
    # channel's endpoint waits on it and closes with WS_CLOSE_STREAM_DESYNC.
    desynced: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(eq=False)
class UserClient:
    """User-scoped connection for events spanning all of a user's agents (presence, ownership changes).

    Payload is text-only (JSON envelopes); uses identity-based equality so instances can be stored
    in sets despite the mutable Queue field.
    """

    user_id: str
    device_id: str
    websocket: WebSocket
    # Registered device this socket speaks for, verified at connect against the
    # caller's own device rows. None when the client sent no hint or one that
    # did not verify; such a socket never suppresses a push, because there is no
    # way to tell which device it would be suppressing for.
    bound_device_id: str | None = None
    # Device named by the JWT's ``device_id`` claim; None for unbound sessions.
    token_device_id: str | None = None
    send_queue: asyncio.Queue[str] = field(
        default_factory=lambda: asyncio.Queue(maxsize=_MOBILE_QUEUE_SIZE)
    )


class RoutingTable:
    """Tracks connected agents and their paired mobile clients."""

    def __init__(self) -> None:
        self._agents: dict[str, AgentConnection] = {}
        self._mobile_clients: dict[str, dict[str, set[MobileClient]]] = {}
        self._user_clients: dict[str, set[UserClient]] = {}

    def register_agent(self, agent_id: str, ws: WebSocket) -> AgentConnection:
        conn = AgentConnection(agent_id=agent_id, websocket=ws)
        self._agents[agent_id] = conn
        self._mobile_clients.setdefault(agent_id, {})
        logger.info("routing.agent_registered agent_id=%s", agent_id)
        return conn

    def unregister_agent(
        self, agent_id: str, conn_id: str | None = None
    ) -> list[MobileClient]:
        """Remove agent and return all its mobile clients (for cleanup).

        If *conn_id* is provided, the removal is a no-op when the current
        connection has a different ID (prevents a stale disconnect handler
        from evicting a newer re-connection).
        """
        current = self._agents.get(agent_id)
        if current is None:
            return []
        if conn_id is not None and current.conn_id != conn_id:
            logger.debug(
                "routing.unregister_skipped agent_id=%s stale_conn=%s current_conn=%s",
                agent_id,
                conn_id,
                current.conn_id,
            )
            return []
        self._agents.pop(agent_id, None)
        channels = self._mobile_clients.pop(agent_id, {})
        all_clients = []
        for clients in channels.values():
            all_clients.extend(clients)
        logger.info(
            "routing.agent_unregistered agent_id=%s mobile_clients=%d",
            agent_id,
            len(all_clients),
        )
        return all_clients

    def get_agent(self, agent_id: str) -> AgentConnection | None:
        return self._agents.get(agent_id)

    def is_agent_online(self, agent_id: str) -> bool:
        return agent_id in self._agents

    def agent_heartbeat(self, agent_id: str) -> None:
        conn = self._agents.get(agent_id)
        if conn:
            conn.last_heartbeat = datetime.now(timezone.utc)

    def list_online_agents(self) -> list[AgentConnection]:
        return list(self._agents.values())

    def gauges(self) -> dict[str, int]:
        """Connection-count snapshot for the monitoring.sample log line.

        O(connections) walk; fine at the 60 s monitoring cadence. Queue
        depths cover agent send queues only — they are the relay's shared
        fan-in points, so depth there is the earliest saturation signal,
        while per-mobile queues drain into exactly one socket each.
        """
        mobile_sockets = attached_sessions = 0
        for channels in self._mobile_clients.values():
            for key, clients in channels.items():
                mobile_sockets += len(clients)
                if key.startswith("session_io:") and clients:
                    attached_sessions += 1
        queue_total = queue_max = 0
        for conn in self._agents.values():
            depth = conn.send_queue.qsize()
            queue_total += depth
            queue_max = max(queue_max, depth)
        return {
            "agents_online": len(self._agents),
            "mobile_sockets": mobile_sockets,
            "attached_sessions": attached_sessions,
            "users_connected": len(self._user_clients),
            "user_sockets": sum(
                len(clients) for clients in self._user_clients.values()
            ),
            "agent_queue_depth_max": queue_max,
            "agent_queue_depth_total": queue_total,
        }

    def register_mobile(
        self, agent_id: str, channel_key: str, client: MobileClient
    ) -> None:
        channels = self._mobile_clients.setdefault(agent_id, {})
        clients = channels.setdefault(channel_key, set())
        clients.add(client)
        logger.debug(
            "routing.mobile_registered agent_id=%s channel=%s device=%s",
            agent_id,
            channel_key,
            client.device_id,
        )

    def unregister_mobile(
        self, agent_id: str, channel_key: str, client: MobileClient
    ) -> None:
        channels = self._mobile_clients.get(agent_id)
        if channels is None:
            return
        clients = channels.get(channel_key)
        if clients is None:
            return
        clients.discard(client)
        if not clients:
            channels.pop(channel_key, None)

    def get_mobile_clients(
        self, agent_id: str, channel_key: str
    ) -> set[MobileClient]:
        channels = self._mobile_clients.get(agent_id, {})
        return channels.get(channel_key, set())

    def get_all_mobile_for_agent(self, agent_id: str) -> list[MobileClient]:
        """All mobile clients across all channels for an agent."""
        channels = self._mobile_clients.get(agent_id, {})
        result = []
        for clients in channels.values():
            result.extend(clients)
        return result

    def plaintext_stream_counts(self, agent_id: str) -> dict[str, object]:
        """How many plaintext clients listen to each stream of an agent.

        The agent sends session output, the session list and events in
        plaintext only while a count here is above zero.
        """
        channels = self._mobile_clients.get(agent_id, {})
        prefix = "session_io:"
        return {
            "events": len(channels.get("events", ())),
            "sessions_list": len(channels.get("sessions_list", ())),
            "sessions": {
                key[len(prefix):]: len(clients)
                for key, clients in channels.items()
                if key.startswith(prefix) and clients
            },
        }

    def take_plaintext_mobiles(self, agent_id: str) -> list[MobileClient]:
        """Remove and return the plaintext clients of an agent, so the caller
        can close them. Secure connections stay."""
        channels = self._mobile_clients.get(agent_id, {})
        taken: list[MobileClient] = []
        for key in [k for k in channels if not k.startswith("secure:")]:
            taken.extend(channels.pop(key))
        return taken

    def list_attached_sessions(self, agent_id: str) -> list[str]:
        """Session ids with at least one mobile attached on ``session_io:*``.

        Used on agent reconnect to replay ``mobile_session_attach`` control
        frames so the agent re-sends the PTY handshake and the mobile's
        keyboard is unblocked without waiting for another first-input frame.
        """
        channels = self._mobile_clients.get(agent_id, {})
        prefix = "session_io:"
        return [
            key[len(prefix) :]
            for key, clients in channels.items()
            if key.startswith(prefix) and clients
        ]

    def register_user_client(self, user_id: str, client: UserClient) -> None:
        clients = self._user_clients.setdefault(user_id, set())
        clients.add(client)
        logger.debug(
            "routing.user_client_registered user_id=%s device=%s",
            user_id,
            client.device_id,
        )

    def unregister_user_client(self, user_id: str, client: UserClient) -> None:
        clients = self._user_clients.get(user_id)
        if clients is None:
            return
        clients.discard(client)
        if not clients:
            self._user_clients.pop(user_id, None)

    def get_user_clients(self, user_id: str) -> set[UserClient]:
        return self._user_clients.get(user_id, set())

    def get_user_device_ids(self, user_id: str) -> set[str]:
        """Registered devices of ``user_id`` that hold a live user-events
        socket, i.e. the ones WebSocket delivery already reaches.

        Only verified bindings count: an unbound socket cannot stand in for any
        particular device, so it must not keep that device from being pushed.
        """
        return {
            client.bound_device_id
            for client in self._user_clients.get(user_id, ())
            if client.bound_device_id is not None
        }

    async def disconnect_user(
        self,
        user_id: str,
        code: int = WS_CLOSE_ADMIN_REVOKED,
        reason_code: str = "admin_revoked",
    ) -> int:
        """Close every user-scoped WS for ``user_id`` after a reason frame.

        Pops the user_id from ``_user_clients`` atomically, then for each
        snapshot client sends a ``{"reason": reason_code}`` text frame and
        closes the underlying WebSocket. Returns the number of clients
        that were closed (zero when the user has no live sessions).
        """
        clients = self._user_clients.pop(user_id, set())
        await _close_all(clients, code, reason_code)
        if clients:
            logger.info(
                "routing.user_clients_disconnected user_id=%s count=%d "
                "code=%d reason=%s",
                user_id,
                len(clients),
                code,
                reason_code,
            )
        return len(clients)

    async def disconnect_device(
        self,
        user_id: str,
        device_id: str,
        code: int = WS_CLOSE_AUTH_FAILED,
        reason_code: str = "device_revoked",
    ) -> int:
        """Close every live socket a revoked device holds.

        Code 4001 rather than 4010: the clients render 4010 on the user socket as
        "account removed", while 4001 is the "credentials rejected" path a
        revoked device's REST calls already take. Returns the number of
        sockets closed.
        """
        mobiles: list[MobileClient] = []
        for channels in self._mobile_clients.values():
            for clients in channels.values():
                matched = [c for c in clients if c.device_id == device_id]
                clients.difference_update(matched)
                mobiles.extend(matched)
        user_clients = self._user_clients.get(user_id, set())
        users = [
            c
            for c in user_clients
            if device_id in (c.token_device_id, c.bound_device_id)
        ]
        user_clients.difference_update(users)
        if not user_clients:
            self._user_clients.pop(user_id, None)
        await _close_all([*mobiles, *users], code, reason_code)
        closed = len(mobiles) + len(users)
        if closed:
            logger.info(
                "routing.device_disconnected user_id=%s device_id=%s "
                "mobile=%d user=%d",
                user_id,
                device_id,
                len(mobiles),
                len(users),
            )
        return closed

    async def disconnect_agent(
        self,
        agent_id: str,
        code: int = WS_CLOSE_ADMIN_REVOKED,
        reason_code: str = "admin_revoked",
        *,
        agent_control: dict | None = None,
        agent_reason_code: str | None = None,
    ) -> int:
        """Close an agent's WS plus every paired mobile-client WS.

        No-op when the agent is not online. Returns the total number of
        sockets closed (agent + mobiles). Uses ``unregister_agent`` to
        atomically pop the agent and its mobile-client list out of the
        routing tables, then closes each WS with a reason frame.

        ``agent_control`` is written to the agent as a CH_CONTROL envelope
        straight on the socket, not through ``send_queue``: the writer task
        is torn down with the close, so a queued frame could be dropped.
        ``agent_reason_code`` overrides ``reason_code`` for the agent only.
        """
        conn = self._agents.get(agent_id)
        if conn is None:
            return 0
        mobiles = self.unregister_agent(agent_id, conn.conn_id)
        await asyncio.gather(
            self._close_agent_socket(
                conn, code, agent_reason_code or reason_code, agent_control
            ),
            _close_all(mobiles, code, reason_code),
        )
        return 1 + len(mobiles)

    async def disconnect_removed_agent(
        self,
        agent_id: str,
        reason_code: str = "admin_revoked",
        *,
        min_protocol_version: int = UNLINK_MIN_PROTOCOL_VERSION,
    ) -> int:
        """``disconnect_agent`` for an agent that left its account for good.

        Tells it so with ``agent_uninstall`` first, or it would dial on with
        dead credentials. An agent whose live tunnel speaks a protocol below
        ``min_protocol_version`` gets only the close.
        """
        conn = self._agents.get(agent_id)
        if conn is None or (conn.protocol_version or 0) < min_protocol_version:
            return await self.disconnect_agent(
                agent_id, WS_CLOSE_ADMIN_REVOKED, reason_code
            )
        return await self.disconnect_agent(
            agent_id,
            WS_CLOSE_ADMIN_REVOKED,
            reason_code,
            agent_control={"type": AGENT_UNINSTALL_TYPE},
            agent_reason_code="agent_uninstalled",
        )

    @staticmethod
    async def _close_agent_socket(
        conn: AgentConnection,
        code: int,
        reason_code: str,
        agent_control: dict | None,
    ) -> None:
        async def control_then_close() -> None:
            if agent_control is not None:
                try:
                    await conn.websocket.send_bytes(
                        encode(CH_CONTROL, "", json.dumps(agent_control).encode())
                    )
                except Exception:
                    pass
            await _send_reason_and_close(conn.websocket, code, reason_code)

        await wait_close_bounded(control_then_close(), _SEND_CLOSE_TIMEOUT_S)
