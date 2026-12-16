"""Integration tests for the relay WebSocket endpoints.

These tests verify the agent tunnel and mobile relay work together.
Uses Starlette's TestClient for synchronous WebSocket testing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.testclient import TestClient

from central_server.relay.envelope import (
    CH_CONTROL,
    CH_SESSION_IO,
    CH_SESSIONS_LIST,
    PROTOCOL_VERSION,
    SECURE_CHANNEL_MIN_PROTOCOL_VERSION,
    decode,
    encode,
)
from central_server.relay.routing import AgentConnection

from tests.conftest import AsgiWebSocket


def _mock_agent_ws() -> MagicMock:
    ws = MagicMock()
    ws.close = AsyncMock()
    return ws


async def _mobile_access_token(app, agent_id: str) -> str:
    """Mint a mobile_access JWT for the viewer user bound to ``agent_id``."""
    owner = await app.state.db.get_user_by_email("viewer@test.local")
    access, _refresh = await app.state.auth_service.create_mobile_tokens(
        owner["id"], agent_id, owner["id"]
    )
    return access


def _drain_control_msgs(agent_conn: AgentConnection) -> list[dict]:
    """Drain ``agent_conn.send_queue`` and return every CH_CONTROL message."""
    out: list[dict] = []
    while True:
        try:
            envelope = agent_conn.send_queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        try:
            channel, _sid, payload = decode(envelope)
        except ValueError:
            continue
        if channel != CH_CONTROL:
            continue
        try:
            out.append(json.loads(payload))
        except json.JSONDecodeError:
            continue
    return out


async def _wait_control_msgs(agent_conn: AgentConnection, count: int) -> list[dict]:
    """The next ``count`` CH_CONTROL messages of the agent's tunnel queue, in order."""
    msgs: list[dict] = []
    deadline = time.monotonic() + 5.0
    while len(msgs) < count and time.monotonic() < deadline:
        msgs.extend(_drain_control_msgs(agent_conn))
        if len(msgs) < count:
            await asyncio.sleep(0.01)
    return msgs


def _register_proto_v8_agent(app, agent_id: str) -> AgentConnection:
    """A tunnel in routing, as after an ``auth`` with the current version."""
    conn = app.state.routing.register_agent(agent_id, _mock_agent_ws())
    conn.protocol_version = PROTOCOL_VERSION
    return conn


def _plaintext_streams(
    *, events: int = 0, sessions_list: int = 0, sessions: dict[str, int] | None = None
) -> dict:
    return {
        "type": "plaintext_streams",
        "events": events,
        "sessions_list": sessions_list,
        "sessions": sessions or {},
    }


class TestAgentTunnel:
    """Tests for /ws/agent-tunnel."""

    def test_agent_registers_in_routing(self, app, registered_agent):
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            ws.receive_text()  # auth_ok
            # Agent should be online
            assert app.state.routing.is_agent_online(agent_id) is True
        # After disconnect, agent should be offline
        # (TestClient closes WS on exit, but routing cleanup may be async)


class TestSessionLifecycleSignals:
    """Regression guards for the "keyboard grayed out on reopen" bug.

    The central server used to be an *opaque* relay: when a mobile
    connected to a session the agent was never told, so the agent's lazy
    first-input-triggers-handshake path cached ``_handshake_sent[sid]``
    and skipped the handshake on every subsequent mobile reconnect.  The
    state frame never re-arrived at the mobile and the keyboard stayed
    grayed out.  The fix emits ``mobile_session_attach`` / ``..._detach``
    CH_CONTROL frames on every mobile connect/disconnect, and replays
    attach on agent reconnect for every still-attached mobile — these
    tests pin that contract.
    """

    async def test_mobile_connect_emits_attach_to_agent(
        self, app, registered_agent
    ):
        """Happy path: a mobile connecting to ``/relay/ws/session/{aid}/{sid}``
        must enqueue exactly one ``mobile_session_attach`` CH_CONTROL frame
        with the right session_id onto the agent's tunnel send_queue.
        """
        agent_id, _ = registered_agent
        agent_conn = app.state.routing.register_agent(agent_id, _mock_agent_ws())

        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/session/{agent_id}/session-abc?token={access}",
        ):
            await asyncio.sleep(0.05)

            attach_msgs = [
                m for m in _drain_control_msgs(agent_conn)
                if m.get("type") == "mobile_session_attach"
            ]
            assert len(attach_msgs) == 1
            assert attach_msgs[0]["session_id"] == "session-abc"

    async def test_mobile_disconnect_emits_detach_to_agent(
        self, app, registered_agent
    ):
        """After a mobile's WebSocket closes, the handler's ``finally`` must
        push one ``mobile_session_detach`` frame so the agent can (today:
        debug-log; tomorrow: drop per-device state) unwind the attach.
        """
        agent_id, _ = registered_agent
        agent_conn = app.state.routing.register_agent(agent_id, _mock_agent_ws())

        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/session/{agent_id}/session-xyz?token={access}",
        ):
            await asyncio.sleep(0.05)
            _drain_control_msgs(agent_conn)

        detach_msgs = [
            m for m in _drain_control_msgs(agent_conn)
            if m.get("type") == "mobile_session_detach"
        ]
        assert len(detach_msgs) == 1
        assert detach_msgs[0]["session_id"] == "session-xyz"

    async def test_mobile_connect_is_noop_when_agent_offline(
        self, app, registered_agent
    ):
        """If the agent is not registered in routing, ``_validate_mobile_connection``
        closes the socket with 4012 (``WS_CLOSE_AGENT_TRANSIENT_OFFLINE``)
        before ``register_mobile`` runs — so no attach is produced.
        Prevents a queue-overflow/noisy warning storm during agent
        downtime. 4012 (not 4010) so the mobile keeps reconnecting.
        """
        agent_id, _ = registered_agent
        assert app.state.routing.get_agent(agent_id) is None

        access = await _mobile_access_token(app, agent_id)
        tc = TestClient(app)
        with pytest.raises(Exception):
            with tc.websocket_connect(
                f"/relay/ws/session/{agent_id}/session-foo?token={access}",
            ) as ws:
                ws.receive_bytes()

    async def test_agent_reconnect_replays_attach_for_attached_mobiles(
        self, app, registered_agent
    ):
        """On agent reconnect, the tunnel handler must emit one
        ``mobile_session_attach`` per currently-registered ``session_io:*``
        channel. Without this, mobiles that stayed connected across an
        agent bounce would not receive a fresh handshake and would get
        stuck grayed out exactly as on exit/reopen before the fix.
        """
        agent_id, raw_token = registered_agent
        # Simulate mobiles already attached before the agent comes online
        # by manually populating routing.  We don't need live mobile
        # sockets — just the channel keys.
        from central_server.relay.routing import MobileClient
        c1 = MobileClient(device_id="dev-1", websocket=_mock_agent_ws())
        c2 = MobileClient(device_id="dev-2", websocket=_mock_agent_ws())
        app.state.routing.register_mobile(agent_id, "session_io:s1", c1)
        app.state.routing.register_mobile(agent_id, "session_io:s2", c2)
        # Non-session channels must NOT trigger attach replay.
        app.state.routing.register_mobile(
            agent_id, "events",
            MobileClient(device_id="dev-1", websocket=_mock_agent_ws()),
        )

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            resp = json.loads(ws.receive_text())
            assert resp["type"] == "auth_ok"

            # Two attach replays are queued on the agent's writer; the
            # writer task drains them as frames. Read them back.
            # Other notices for a new tunnel can come before them.
            attach_sids = set()
            for _ in range(6):
                if len(attach_sids) == 2:
                    break
                raw = ws.receive_bytes()
                channel, _sid, payload = decode(raw)
                if channel != CH_CONTROL:
                    continue
                msg = json.loads(payload)
                if msg["type"] != "mobile_session_attach":
                    continue
                attach_sids.add(msg["session_id"])

            assert attach_sids == {"s1", "s2"}


class TestPlaintextStreamsNotice:
    """The relay tells the agent how many plaintext clients listen to each
    stream, and the agent sends a stream in plaintext only while that count
    is above zero.

    The count must reach the agent before the attach or snapshot notice of
    the same client: the agent answers those at once, and a late count would
    lose the answer. It must also come after each leave, or the agent keeps
    sending session output in plaintext to a relay with nobody to read it.
    """

    async def test_session_counts_come_before_the_attach_and_after_each_leave(
        self, app, registered_agent
    ):
        agent_id, _ = registered_agent
        agent_conn = _register_proto_v8_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)
        url = f"/relay/ws/session/{agent_id}/s1?token={access}"

        tc = TestClient(app)
        with tc.websocket_connect(url):
            first_joined = await _wait_control_msgs(agent_conn, 2)
            with tc.websocket_connect(url):
                second_joined = await _wait_control_msgs(agent_conn, 2)
            one_left = await _wait_control_msgs(agent_conn, 2)
        none_left = await _wait_control_msgs(agent_conn, 2)

        attach = {"type": "mobile_session_attach", "session_id": "s1"}
        detach = {"type": "mobile_session_detach", "session_id": "s1"}
        assert first_joined == [_plaintext_streams(sessions={"s1": 1}), attach]
        assert second_joined == [_plaintext_streams(sessions={"s1": 2}), attach]
        assert one_left == [_plaintext_streams(sessions={"s1": 1}), detach]
        assert none_left == [_plaintext_streams(), detach]

    @pytest.mark.parametrize(
        ("route", "stream"),
        [("events", "events"), ("sessions", "sessions_list")],
    )
    async def test_a_stream_count_comes_before_the_snapshot_request_and_after_the_leave(
        self, app, registered_agent, route, stream
    ):
        agent_id, _ = registered_agent
        agent_conn = _register_proto_v8_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(f"/relay/ws/{route}/{agent_id}?token={access}"):
            joined = await _wait_control_msgs(agent_conn, 2)
        left = await _wait_control_msgs(agent_conn, 1)

        assert joined == [
            _plaintext_streams(**{stream: 1}),
            {"type": "request_events_snapshot"},
        ]
        assert left == [_plaintext_streams()]

    async def test_a_new_tunnel_gets_the_counts_before_the_attach_replay(
        self, app, registered_agent
    ):
        """An agent starts each tunnel with every count at zero. Clients that
        stayed connected while the agent was away must be counted for it
        again, before the attach that makes it send them the handshake."""
        from central_server.relay.routing import MobileClient

        agent_id, raw_token = registered_agent
        routing = app.state.routing
        for channel_key in ("session_io:s1", "events"):
            routing.register_mobile(
                agent_id, channel_key,
                MobileClient(device_id="dev-1", websocket=_mock_agent_ws()),
            )

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

            notices: list[dict] = []
            for _ in range(6):
                if len(notices) == 2:
                    break
                channel, _sid, payload = decode(ws.receive_bytes())
                if channel != CH_CONTROL:
                    continue
                msg = json.loads(payload)
                if msg["type"] in ("plaintext_streams", "mobile_session_attach"):
                    notices.append(msg)

        assert notices == [
            _plaintext_streams(events=1, sessions={"s1": 1}),
            {"type": "mobile_session_attach", "session_id": "s1"},
        ]

    async def test_an_agent_from_before_proto_v8_gets_no_counts(
        self, app, registered_agent
    ):
        """It has no handler for the notice, and it sends every stream anyway.
        The attach must still reach it."""
        from central_server.relay.routing import MobileClient

        agent_id, raw_token = registered_agent
        routing = app.state.routing
        for channel_key in ("session_io:s1", "events"):
            routing.register_mobile(
                agent_id, channel_key,
                MobileClient(device_id="dev-1", websocket=_mock_agent_ws()),
            )

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": SECURE_CHANNEL_MIN_PROTOCOL_VERSION - 1,
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

            def next_notice() -> dict:
                while True:
                    channel, _sid, payload = decode(ws.receive_bytes())
                    if channel != CH_CONTROL:
                        continue
                    msg = json.loads(payload)
                    if msg["type"] != "ping":
                        return msg

            on_the_new_tunnel = next_notice()
            access = await _mobile_access_token(app, agent_id)
            with tc.websocket_connect(f"/relay/ws/events/{agent_id}?token={access}"):
                on_a_join = next_notice()

        assert on_the_new_tunnel == {"type": "mobile_session_attach", "session_id": "s1"}
        assert on_a_join == {"type": "request_events_snapshot"}


class TestSendSessionLifecycleHelper:
    """Unit-level guards for ``mobile_ws._send_session_lifecycle``.

    The helper's docstring promises two best-effort silent drops: when the
    agent has already gone offline, and when the agent's send queue is
    saturated. Both branches are reached through the ``finally`` block of
    ``relay_session_io`` after a mid-session agent crash; neither path is
    directly exercised by the integration-level tests above, because the
    pre-validation layer closes the socket with 4012
    (``WS_CLOSE_AGENT_TRANSIENT_OFFLINE``) before it can ever call the
    helper with an offline agent.
    """

    def test_full_queue_does_not_raise(self):
        """Saturate the agent queue, then invoke the helper — it must
        swallow ``asyncio.QueueFull`` and leave the queue untouched. This
        is the documented drop-on-full contract that spares the relay
        from crashing when an agent is wedged.
        """
        import asyncio as _asyncio

        from central_server.relay.mobile_ws import _send_session_lifecycle
        from central_server.relay.routing import RoutingTable

        routing = RoutingTable()
        conn = routing.register_agent("agent-1", _mock_agent_ws())
        conn.send_queue = _asyncio.Queue(maxsize=1)
        conn.send_queue.put_nowait(b"already-full")

        _send_session_lifecycle(
            routing, "agent-1", "s1", "mobile_session_attach"
        )

        assert conn.send_queue.qsize() == 1
        assert conn.send_queue.get_nowait() == b"already-full"


class TestEnqueueAttachHelper:
    """Unit-level guard for ``agent_ws._enqueue_attach``.

    Sibling to ``_send_session_lifecycle`` but lives on the agent-tunnel
    side and targets an ``AgentConnection`` directly. Fires on agent
    reconnect inside ``agent_tunnel``; the replay loop calls it once per
    ``session_io:*`` channel and must not blow up if the very connection
    it is queuing onto has a saturated outbound queue (e.g. the previous
    tunnel's drain never completed).
    """

    def test_full_queue_does_not_raise(self):
        import asyncio as _asyncio

        from central_server.relay.agent_ws import _enqueue_attach
        from central_server.relay.routing import RoutingTable

        routing = RoutingTable()
        conn = routing.register_agent("agent-1", _mock_agent_ws())
        conn.send_queue = _asyncio.Queue(maxsize=1)
        conn.send_queue.put_nowait(b"already-full")

        _enqueue_attach(conn, "s1")

        assert conn.send_queue.qsize() == 1
        assert conn.send_queue.get_nowait() == b"already-full"


class TestEventsSnapshotRequest:
    """Regression guards for the "sessions closed after app restart" bug in
    relay mode.

    Before the fix, ``relay_events`` and ``relay_sessions_list`` opened the
    mobile socket, registered it on its channel, and blocked in
    ``_mobile_writer`` — never asking the agent to replay the current
    snapshot.  ``_forward_events`` on the agent only forwards live
    ``event_bus`` deltas going forward, so the mobile's reactive store
    stayed empty until the next real change.

    The fix emits a ``request_events_snapshot`` CH_CONTROL frame onto the
    agent's send queue every time a mobile connects to either of the two
    events-like channels. The agent's ``_handle_request_events_snapshot``
    handler then republishes fresh ``sessions.changed`` + ``projects.changed``
    envelopes on its bus.  These tests pin the CH_CONTROL emission at the
    central-server boundary — the agent-side half is covered by
    ``mobaide_agent/tests/test_relay_client.py::TestHandleRequestEventsSnapshot``.
    """

    async def test_mobile_events_connect_emits_snapshot_request_to_agent(
        self, app, registered_agent
    ):
        """Happy path for ``/relay/ws/events/{aid}``: exactly one
        ``request_events_snapshot`` CH_CONTROL frame lands on the agent's
        tunnel send queue after the mobile authenticates."""
        agent_id, _ = registered_agent
        agent_conn = app.state.routing.register_agent(agent_id, _mock_agent_ws())

        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/events/{agent_id}?token={access}",
        ):
            await asyncio.sleep(0.05)

            snapshot_msgs = [
                m for m in _drain_control_msgs(agent_conn)
                if m.get("type") == "request_events_snapshot"
            ]
            assert len(snapshot_msgs) == 1
            # The snapshot-request frame is parameter-less — exactly one key.
            assert set(snapshot_msgs[0].keys()) == {"type"}

    async def test_mobile_sessions_list_connect_emits_snapshot_request_to_agent(
        self, app, registered_agent
    ):
        """Parallel guarantee for ``/relay/ws/sessions/{aid}``: the legacy
        sessions-list channel also gets a fresh snapshot on connect so
        mobiles that bypass the events channel aren't left with stale
        state.
        """
        agent_id, _ = registered_agent
        agent_conn = app.state.routing.register_agent(agent_id, _mock_agent_ws())

        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/sessions/{agent_id}?token={access}",
        ):
            await asyncio.sleep(0.05)

            snapshot_msgs = [
                m for m in _drain_control_msgs(agent_conn)
                if m.get("type") == "request_events_snapshot"
            ]
            assert len(snapshot_msgs) == 1


class TestRequestEventsSnapshotHelper:
    """Unit-level guards for ``mobile_ws._request_events_snapshot``.

    The helper must drop silently when the agent is offline (mobiles are
    already closed with 4012 ``WS_CLOSE_AGENT_TRANSIENT_OFFLINE`` upstream)
    and must not raise on a saturated agent queue — the next tunnel
    reconnect will resend the snapshot.
    """

    def test_full_queue_does_not_raise(self):
        """Saturate the agent queue, then invoke the helper — it must
        swallow ``asyncio.QueueFull`` and leave the queue untouched. This
        is the documented drop-on-full contract.
        """
        import asyncio as _asyncio

        from central_server.relay.mobile_ws import _request_events_snapshot
        from central_server.relay.routing import RoutingTable

        routing = RoutingTable()
        conn = routing.register_agent("agent-1", _mock_agent_ws())
        conn.send_queue = _asyncio.Queue(maxsize=1)
        conn.send_queue.put_nowait(b"already-full")

        _request_events_snapshot(routing, "agent-1")

        assert conn.send_queue.qsize() == 1
        assert conn.send_queue.get_nowait() == b"already-full"


class TestHealthEndpoint:
    async def test_health(self, client):
        """Anonymous callers get the bare status only — no agent counts."""
        resp = await client.get("/api/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "agents_online" not in data
        assert "agents_registered" not in data

    async def test_health_admin_bearer_token(self, client, admin_api_auth_headers):
        resp = await client.get("/api/health", headers=admin_api_auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "agents_online" in data
        assert "agents_registered" in data

    async def test_health_viewer_bearer_token_no_counts(self, client, api_auth_headers):
        """A non-admin bearer token authenticates but does not unlock counts."""
        resp = await client.get("/api/health", headers=api_auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "agents_online" not in data
        assert "agents_registered" not in data

    async def test_health_invalid_bearer_degrades(self, client):
        """A malformed token must never turn an uptime probe into a 401."""
        resp = await client.get(
            "/api/health", headers={"Authorization": "Bearer bogus"}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "agents_online" not in data


class TestOrderedStreamDesync:
    """The slow-consumer policy on the PTY channel drops the *connection*.

    A ``session_io`` stream is ordered bytes with no sequence number, and the
    protocol has no resync frame, so one silently dropped frame is
    unrecoverable. The JSON channels keep their silent-drop contract.
    """

    @staticmethod
    def _saturated_client(device_id: str = "dev-slow"):
        """A mobile client whose send queue has stopped being drained."""
        from central_server.relay.routing import MobileClient

        client = MobileClient(device_id=device_id, websocket=_mock_agent_ws())
        client.send_queue = asyncio.Queue(maxsize=1)
        client.send_queue.put_nowait(b"already-full")
        return client

    @staticmethod
    def _auth_tunnel(tunnel, agent_id: str, raw_token: str) -> None:
        tunnel.send_text(json.dumps({
            "type": "auth",
            "agent_id": agent_id,
            "token": raw_token,
            "protocol_version": PROTOCOL_VERSION,
        }))
        tunnel.receive_text()  # auth_ok

    def test_no_ordered_frame_after_the_first_drop_reaches_the_queue(self):
        """``desynced.set()`` only wakes the endpoint on a later loop turn.
        If the writer frees a slot in between, a frame from after the hole
        must still not be queued for the socket.
        """
        from central_server.monitoring import SEND_QUEUE_DROPS
        from central_server.relay.agent_ws import _try_enqueue

        client = self._saturated_client()
        _try_enqueue(client, b"lost", binary=True, ordered=True)
        assert client.desynced.is_set()

        # The writer drains the frame from before the hole: a slot is free.
        assert client.send_queue.get_nowait() == b"already-full"
        before = SEND_QUEUE_DROPS["agent_to_mobile"]

        _try_enqueue(client, b"after-hole-1", binary=True, ordered=True)
        _try_enqueue(client, b"after-hole-2", binary=True, ordered=True)

        assert client.send_queue.empty()
        assert SEND_QUEUE_DROPS["agent_to_mobile"] == before + 2

    def test_unordered_drop_counts_without_marking_desynced(self, caplog):
        """The JSON channels reseed from the snapshot they get on connect, so
        closing the socket would buy a reconnect storm for nothing.
        """
        import logging

        from central_server.monitoring import SEND_QUEUE_DROPS
        from central_server.relay.agent_ws import _try_enqueue

        client = self._saturated_client()
        frames_before = SEND_QUEUE_DROPS["agent_to_mobile"]
        closes_before = SEND_QUEUE_DROPS["stream_desync_close"]

        with caplog.at_level(
            logging.WARNING, logger="central_server.relay.agent_ws"
        ):
            for _ in range(3):
                _try_enqueue(client, b'[{"session_id": "s1"}]', binary=False)

        assert not client.desynced.is_set()
        assert SEND_QUEUE_DROPS["agent_to_mobile"] == frames_before + 3
        assert SEND_QUEUE_DROPS["stream_desync_close"] == closes_before
        assert not any(
            "relay.stream_desync" in r.getMessage() for r in caplog.records
        )
        assert client.send_queue.get_nowait() == b"already-full"

    def test_burst_of_ordered_drops_warns_and_counts_close_once(self, caplog):
        """``agent_to_mobile`` counts frames; ``stream_desync_close``
        counts connections, with one WARN per connection.
        """
        import logging

        from central_server.monitoring import SEND_QUEUE_DROPS
        from central_server.relay.agent_ws import _try_enqueue

        client = self._saturated_client()
        frames_before = SEND_QUEUE_DROPS["agent_to_mobile"]
        closes_before = SEND_QUEUE_DROPS["stream_desync_close"]

        with caplog.at_level(
            logging.WARNING, logger="central_server.relay.agent_ws"
        ):
            for _ in range(5):
                _try_enqueue(client, b"pty-bytes", binary=True, ordered=True)

        assert client.desynced.is_set()
        assert SEND_QUEUE_DROPS["agent_to_mobile"] == frames_before + 5
        assert SEND_QUEUE_DROPS["stream_desync_close"] == closes_before + 1
        desync_warnings = [
            r for r in caplog.records
            if r.levelno >= logging.WARNING
            and "relay.stream_desync" in r.getMessage()
        ]
        assert len(desync_warnings) == 1

    async def test_session_io_overflow_leaves_other_clients_on_session_intact(
        self, app, registered_agent
    ):
        """One frozen phone must not cost a healthy phone on the same session
        any frame, nor flag it desynced.
        """
        from central_server.relay.routing import MobileClient

        agent_id, raw_token = registered_agent
        slow = self._saturated_client("dev-slow")
        healthy = MobileClient(device_id="dev-ok", websocket=_mock_agent_ws())
        app.state.routing.register_mobile(agent_id, "session_io:s-shared", slow)
        app.state.routing.register_mobile(
            agent_id, "session_io:s-shared", healthy
        )

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            self._auth_tunnel(tunnel, agent_id, raw_token)
            for frame in (b"one", b"two", b"three"):
                tunnel.send_bytes(encode(CH_SESSION_IO, "s-shared", frame))
            await asyncio.sleep(0.05)

        assert slow.desynced.is_set()
        assert slow.send_queue.get_nowait() == b"already-full"
        assert slow.send_queue.empty()
        assert not healthy.desynced.is_set()
        assert [healthy.send_queue.get_nowait() for _ in range(3)] == [
            b"one", b"two", b"three",
        ]

    async def test_sessions_list_frame_to_full_queue_keeps_client(
        self, app, registered_agent
    ):
        agent_id, raw_token = registered_agent
        client = self._saturated_client()
        app.state.routing.register_mobile(agent_id, "sessions_list", client)

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            self._auth_tunnel(tunnel, agent_id, raw_token)
            tunnel.send_bytes(
                encode(CH_SESSIONS_LIST, "", b'[{"session_id": "s1"}]')
            )
            await asyncio.sleep(0.05)

        assert not client.desynced.is_set()
        assert client.send_queue.get_nowait() == b"already-full"

    async def test_session_io_frame_to_full_queue_closes_mobile_with_4013(
        self, app, registered_agent
    ):
        """Both real sockets: the agent pushes a PTY frame for a mobile that
        stopped reading. The endpoint closes with ``WS_CLOSE_STREAM_DESYNC``,
        releases the stranded backlog, and unregisters the client.
        """
        from starlette.websockets import WebSocketDisconnect

        from central_server.relay.routing import WS_CLOSE_STREAM_DESYNC

        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            self._auth_tunnel(tunnel, agent_id, raw_token)

            with pytest.raises(WebSocketDisconnect) as excinfo:
                with tc.websocket_connect(
                    f"/relay/ws/session/{agent_id}/s-desync?token={access}",
                ) as mobile:
                    await asyncio.sleep(0.05)
                    clients = app.state.routing.get_mobile_clients(
                        agent_id, "session_io:s-desync"
                    )
                    assert len(clients) == 1
                    client = next(iter(clients))
                    # The writer is parked on the queue it was handed at
                    # connect, so a full replacement models a peer that has
                    # stopped draining.
                    client.send_queue = asyncio.Queue(maxsize=2)
                    client.send_queue.put_nowait(b"stranded-1")
                    client.send_queue.put_nowait(b"stranded-2")

                    tunnel.send_bytes(
                        encode(CH_SESSION_IO, "s-desync", b"pty-bytes")
                    )
                    mobile.receive_bytes()

            assert excinfo.value.code == WS_CLOSE_STREAM_DESYNC
            assert client.send_queue.empty()
            assert client not in app.state.routing.get_mobile_clients(
                agent_id, "session_io:s-desync"
            )


class TestCloseDesyncedHelper:
    """Unit tests for ``mobile_ws._close_desynced`` against a fake socket."""

    @staticmethod
    def _registered_client(routing, agent_id: str, channel_key: str):
        from central_server.relay.routing import MobileClient

        client = MobileClient(device_id="dev-slow", websocket=_mock_agent_ws())
        client.send_queue.put_nowait(b"stranded-1")
        client.send_queue.put_nowait(b"stranded-2")
        client.desynced.set()
        routing.register_mobile(agent_id, channel_key, client)
        return client

    async def test_unregisters_drains_then_closes_with_4013(self):
        from central_server.relay.mobile_ws import _close_desynced
        from central_server.relay.routing import (
            WS_CLOSE_STREAM_DESYNC,
            RoutingTable,
        )

        routing = RoutingTable()
        client = self._registered_client(routing, "agent-1", "session_io:s1")
        seen_at_close: dict = {}

        class _FakeSocket:
            async def close(self, code: int, reason: str = "") -> None:
                seen_at_close["code"] = code
                seen_at_close["queue_empty"] = client.send_queue.empty()
                seen_at_close["registered"] = client in routing.get_mobile_clients(
                    "agent-1", "session_io:s1"
                )

        await _close_desynced(
            _FakeSocket(), "agent-1", "session_io:s1", "s1", client, routing
        )

        assert seen_at_close == {
            "code": WS_CLOSE_STREAM_DESYNC,
            "queue_empty": True,
            "registered": False,
        }

    async def test_close_that_never_completes_times_out_with_warning(
        self, monkeypatch, caplog
    ):
        """The queue filled because the peer stopped reading, so the close
        frame can stall too; the bound keeps the endpoint from hanging.
        """
        import logging

        from central_server.relay import mobile_ws
        from central_server.relay.routing import RoutingTable, WS_CLOSE_STREAM_DESYNC

        monkeypatch.setattr(mobile_ws, "_DESYNC_CLOSE_TIMEOUT_S", 0.01)
        routing = RoutingTable()
        client = self._registered_client(routing, "agent-1", "session_io:s1")

        class _StalledSocket:
            def __init__(self) -> None:
                self.release = asyncio.Event()
                self.closed: int | None = None

            async def close(self, code: int, reason: str = "") -> None:
                await self.release.wait()
                self.closed = code

        stalled = _StalledSocket()
        with caplog.at_level(logging.WARNING, logger=mobile_ws.logger.name):
            await mobile_ws._close_desynced(
                stalled, "agent-1", "session_io:s1", "s1", client, routing,
            )

        assert client.send_queue.empty()
        assert [
            r for r in caplog.records
            if "relay.stream_desync.close_timeout" in r.getMessage()
        ]

        # The close is not cancelled at the bound: the peer gets it once it
        # reads again, so the endpoint still ends.
        assert stalled.closed is None
        stalled.release.set()
        for _ in range(100):
            if stalled.closed is not None:
                break
            await asyncio.sleep(0.01)
        assert stalled.closed == WS_CLOSE_STREAM_DESYNC

    async def test_close_on_already_closed_socket_is_swallowed(self):
        from central_server.relay.mobile_ws import _close_desynced
        from central_server.relay.routing import RoutingTable

        routing = RoutingTable()
        client = self._registered_client(routing, "agent-1", "session_io:s1")

        class _ClosedSocket:
            async def close(self, code: int, reason: str = "") -> None:
                raise RuntimeError("already closed")

        await _close_desynced(
            _ClosedSocket(), "agent-1", "session_io:s1", "s1", client, routing
        )

        assert client.send_queue.empty()
        assert client not in routing.get_mobile_clients(
            "agent-1", "session_io:s1"
        )


class TestReleaseOnClientClose:
    """The agent-to-mobile-only channels never expect a client frame, yet a
    client close must still end the endpoint and unregister the client at
    once, not when a later frame fails to send."""

    @pytest.mark.parametrize(
        ("route", "channel_key"),
        [("events", "events"), ("sessions", "sessions_list")],
    )
    async def test_close_unregisters_client_and_tells_the_agent(
        self, app, registered_agent, caplog, route, channel_key
    ):
        caplog.set_level(logging.INFO, logger="central_server.relay.mobile_ws")
        agent_id, _ = registered_agent
        agent_conn = _register_proto_v8_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)
        routing = app.state.routing

        sock = AsgiWebSocket(
            app, f"/relay/ws/{route}/{agent_id}", f"token={access}"
        )
        assert (await sock.sent())["type"] == "websocket.accept"
        joined = await _wait_control_msgs(agent_conn, 2)
        assert joined[-1] == {"type": "request_events_snapshot"}
        (client,) = routing.get_mobile_clients(agent_id, channel_key)

        # An inbound frame is dropped; it must not end the stream. The second
        # frame only arrives if the writer outlived the reader's turn on it.
        sock.client_sends("hello")
        for body in ('{"seq": 1}', '{"seq": 2}'):
            client.send_queue.put_nowait(body)
            assert await sock.sent() == {"type": "websocket.send", "text": body}
        assert routing.get_mobile_clients(agent_id, channel_key) == {client}

        # Close with no frame in flight.
        sock.client_closes()
        await sock.endpoint_ended()

        assert routing.get_mobile_clients(agent_id, channel_key) == set()
        assert await _wait_control_msgs(agent_conn, 1) == [_plaintext_streams()]
        messages = [r.getMessage() for r in caplog.records]
        assert not any("relay.mobile_writer_error" in m for m in messages)
        assert not any("relay.mobile_reader_error" in m for m in messages)
