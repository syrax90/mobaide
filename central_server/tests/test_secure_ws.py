"""The device-facing secure channel route of the relay (proto-v8).

The relay moves handshake messages and records without reading them, tells the
agent when a connection opens and closes, and closes a connection whose queue
is full: a dropped record would break the channel without a word.
"""
from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from central_server.monitoring import SEND_QUEUE_DROPS
from central_server.relay import channel_stats, secure_ws
from central_server.relay.envelope import (
    CH_CONTROL,
    CH_SECURE,
    PROTOCOL_VERSION,
    decode,
    encode,
)
from central_server.relay.routing import (
    WS_CLOSE_AGENT_TRANSIENT_OFFLINE,
    AgentConnection,
    MobileClient,
    RoutingTable,
)
from central_server.relay.secure_ws import SecureClient, secure_channel_key

AGENT = "agent-1"


@pytest.fixture(autouse=True)
def _reset_drop_counters():
    SEND_QUEUE_DROPS.clear()
    yield
    SEND_QUEUE_DROPS.clear()


def _mock_ws() -> MagicMock:
    ws = MagicMock()
    ws.close = AsyncMock()
    return ws


async def _mobile_access_token(app, agent_id: str) -> str:
    owner = await app.state.db.get_user_by_email("viewer@test.local")
    access, _refresh = await app.state.auth_service.create_mobile_tokens(
        owner["id"], agent_id, owner["id"]
    )
    return access


def _secure_agent(app, agent_id: str) -> AgentConnection:
    """An online agent that said it serves secure connections."""
    conn = app.state.routing.register_agent(agent_id, _mock_ws())
    conn.protocol_version = PROTOCOL_VERSION
    conn.secure_channel = True
    return conn


async def _queued_for_agent(
    conn: AgentConnection, count: int
) -> list[tuple[int, str, bytes]]:
    """The next ``count`` envelopes of the agent's tunnel queue, decoded."""
    frames: list[tuple[int, str, bytes]] = []
    deadline = time.monotonic() + 5.0
    while len(frames) < count and time.monotonic() < deadline:
        try:
            frames.append(decode(conn.send_queue.get_nowait()))
        except asyncio.QueueEmpty:
            await asyncio.sleep(0.01)
    return frames


def _auth(ws, agent_id: str, raw_token: str, **extra) -> None:
    ws.send_text(json.dumps({
        "type": "auth",
        "agent_id": agent_id,
        "token": raw_token,
        "protocol_version": PROTOCOL_VERSION,
        **extra,
    }))
    assert json.loads(ws.receive_text())["type"] == "auth_ok"


def _next_control(ws, msg_type: str) -> dict:
    """The next control message of ``msg_type`` that the relay sends the agent."""
    for _ in range(20):
        channel, _sid, payload = decode(ws.receive_bytes())
        if channel == CH_CONTROL:
            msg = json.loads(payload)
            if msg.get("type") == msg_type:
                return msg
    raise AssertionError(f"no {msg_type} notice from the relay")


def _control(body: dict) -> bytes:
    return encode(CH_CONTROL, "", json.dumps(body).encode())


def _registered_client(routing: RoutingTable, connection_id: str) -> SecureClient:
    client = SecureClient(
        device_id="dev-1", websocket=_mock_ws(), connection_id=connection_id
    )
    routing.register_mobile(AGENT, secure_channel_key(connection_id), client)
    return client


async def _daily_counts(app, device_id: str) -> dict[str, int]:
    """The device's rollout gate counts, once the relay wrote them."""
    db = app.state.db
    await channel_stats.flush_daily_counts(db)
    cursor = await db.conn.execute(
        "SELECT event, count FROM secure_channel_daily WHERE device_id = ?",
        (device_id,),
    )
    return {row["event"]: row["count"] for row in await cursor.fetchall()}


def _drain(client: SecureClient) -> list[object]:
    items: list[object] = []
    while not client.send_queue.empty():
        items.append(client.send_queue.get_nowait())
    return items


class TestSecureRoute:
    async def test_device_frames_reach_the_agent_unread_under_one_connection_id(
        self, app, registered_agent
    ):
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)
        handshake = bytes(range(256))
        largest = b"\xff" * secure_ws.MAX_SECURE_FRAME_BYTES

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/secure/{agent_id}/requests?token={access}"
        ) as ws:
            ws.send_bytes(handshake)
            ws.send_bytes(largest)
            opened, first, second = await _queued_for_agent(agent_conn, 3)

            assert opened[0] == CH_CONTROL
            notice = json.loads(opened[2])
            connection_id = notice.pop("connection_id")
            assert notice == {"type": "secure_open", "purpose": "requests"}
            assert len(connection_id) == 32
            assert first == (CH_SECURE, connection_id, handshake)
            assert second == (CH_SECURE, connection_id, largest)

        (closed,) = await _queued_for_agent(agent_conn, 1)
        assert closed[0] == CH_CONTROL
        assert json.loads(closed[2]) == {
            "type": "secure_close",
            "connection_id": connection_id,
        }
        assert app.state.routing.get_all_mobile_for_agent(agent_id) == []

    async def test_a_session_connection_names_its_session_in_the_open_notice(
        self, app, registered_agent
    ):
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/secure/{agent_id}/session_io?token={access}&session_id=s-1"
        ):
            (opened,) = await _queued_for_agent(agent_conn, 1)

        notice = json.loads(opened[2])
        assert notice["purpose"] == "session_io"
        assert notice["session_id"] == "s-1"

    async def test_a_secure_connection_is_never_reported_as_a_plaintext_listener(
        self, app, registered_agent
    ):
        """A plaintext listener count above zero makes the agent send that
        stream in plaintext, so a secure connection must not add to one."""
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect(
            f"/relay/ws/secure/{agent_id}/session_io?token={access}&session_id=s-1"
        ):
            (opened,) = await _queued_for_agent(agent_conn, 1)
            counts = app.state.routing.plaintext_stream_counts(agent_id)
        (closed,) = await _queued_for_agent(agent_conn, 1)

        assert json.loads(opened[2])["type"] == "secure_open"
        assert json.loads(closed[2])["type"] == "secure_close"
        assert counts == {"events": 0, "sessions_list": 0, "sessions": {}}

    @pytest.mark.parametrize(
        "target",
        [
            "terminal",
            "session_io",
            "events?session_id=s-1",
            "session_io?session_id=" + "s" * 256,
        ],
        ids=[
            "unknown purpose",
            "session without an id",
            "session id on another purpose",
            "session id too long",
        ],
    )
    async def test_a_wrong_purpose_is_closed_before_the_agent_hears_of_it(
        self, app, registered_agent, target
    ):
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)
        separator = "&" if "?" in target else "?"

        with pytest.raises(WebSocketDisconnect) as excinfo:
            with TestClient(app).websocket_connect(
                f"/relay/ws/secure/{agent_id}/{target}{separator}token={access}"
            ) as ws:
                ws.receive_bytes()

        assert excinfo.value.code == 1003
        assert agent_conn.send_queue.empty()
        assert app.state.routing.get_all_mobile_for_agent(agent_id) == []

    async def test_a_frame_over_the_noise_limit_closes_and_is_not_forwarded(
        self, app, registered_agent
    ):
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)

        with pytest.raises(WebSocketDisconnect) as excinfo:
            with TestClient(app).websocket_connect(
                f"/relay/ws/secure/{agent_id}/events?token={access}"
            ) as ws:
                ws.send_bytes(b"x" * (secure_ws.MAX_SECURE_FRAME_BYTES + 1))
                ws.receive_bytes()

        assert excinfo.value.code == 1009
        frames = await _queued_for_agent(agent_conn, 2)
        assert [channel for channel, _sid, _payload in frames] == [
            CH_CONTROL,
            CH_CONTROL,
        ]

    async def test_a_full_agent_queue_closes_the_device_with_4025(
        self, app, registered_agent, monkeypatch
    ):
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)
        frame = b"r" * 40
        envelope_len = len(encode(CH_SECURE, "c" * 32, frame))
        monkeypatch.setattr(
            secure_ws, "AGENT_QUEUE_MAX_SECURE_BYTES", envelope_len + 1
        )

        with pytest.raises(WebSocketDisconnect) as excinfo:
            with TestClient(app).websocket_connect(
                f"/relay/ws/secure/{agent_id}/events?token={access}"
            ) as ws:
                ws.send_bytes(frame)
                ws.send_bytes(frame)
                ws.receive_bytes()

        assert excinfo.value.code == 4025
        assert excinfo.value.reason == "secure_channel_queue_full"
        frames = await _queued_for_agent(agent_conn, 3)
        assert [f for f in frames if f[0] == CH_SECURE] == [
            (CH_SECURE, frames[1][1], frame)
        ]
        assert SEND_QUEUE_DROPS["secure_device_to_agent"] == 1


class TestSecureRouteWithATunnel:
    async def test_agent_frames_and_its_close_code_reach_only_that_connection(
        self, app, registered_agent
    ):
        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            _auth(tunnel, agent_id, raw_token, capabilities={"secure_channel": True})
            with tc.websocket_connect(
                f"/relay/ws/secure/{agent_id}/events?token={access}"
            ) as other:
                other_id = _next_control(tunnel, "secure_open")["connection_id"]
                with pytest.raises(WebSocketDisconnect) as excinfo:
                    with tc.websocket_connect(
                        f"/relay/ws/secure/{agent_id}/requests?token={access}"
                    ) as device:
                        opened = _next_control(tunnel, "secure_open")
                        connection_id = opened["connection_id"]
                        assert connection_id != other_id

                        tunnel.send_bytes(encode(CH_SECURE, connection_id, b"message-2"))
                        assert device.receive_bytes() == b"message-2"

                        tunnel.send_bytes(encode(CH_SECURE, connection_id, b"last"))
                        tunnel.send_bytes(_control({
                            "type": "secure_close",
                            "connection_id": connection_id,
                            "code": 4022,
                        }))
                        assert device.receive_bytes() == b"last"
                        device.receive_bytes()

                assert excinfo.value.code == 4022
                closed = _next_control(tunnel, "secure_close")
                assert closed["connection_id"] == connection_id

                tunnel.send_bytes(encode(CH_SECURE, other_id, b"still open"))
                assert other.receive_bytes() == b"still open"

    @pytest.mark.parametrize(
        ("capabilities", "protocol_version"),
        [
            (None, PROTOCOL_VERSION),
            ({"secure_channel": "true"}, PROTOCOL_VERSION),
            ({"secure_channel": True}, 7),
        ],
        ids=["no capability", "capability is not true", "proto-v7 agent"],
    )
    async def test_an_agent_that_cannot_answer_gets_no_secure_connection(
        self, app, registered_agent, capabilities, protocol_version
    ):
        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)
        extra: dict = {"protocol_version": protocol_version}
        if capabilities is not None:
            extra["capabilities"] = capabilities

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            _auth(tunnel, agent_id, raw_token, **extra)
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with tc.websocket_connect(
                    f"/relay/ws/secure/{agent_id}/events?token={access}"
                ) as device:
                    device.receive_bytes()

            assert excinfo.value.code == 4028
            assert excinfo.value.reason == "secure_channel_unavailable"
            assert app.state.routing.get_all_mobile_for_agent(agent_id) == []

    async def test_a_new_tunnel_closes_the_connections_of_the_old_one(
        self, app, registered_agent
    ):
        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as first:
            _auth(first, agent_id, raw_token, capabilities={"secure_channel": True})
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with tc.websocket_connect(
                    f"/relay/ws/secure/{agent_id}/events?token={access}"
                ) as device:
                    _next_control(first, "secure_open")
                    with tc.websocket_connect("/ws/agent-tunnel") as second:
                        _auth(
                            second, agent_id, raw_token,
                            capabilities={"secure_channel": True},
                        )
                        device.receive_bytes()

        assert excinfo.value.code == WS_CLOSE_AGENT_TRANSIENT_OFFLINE


class TestEndCodeCounts:
    """Gate G2 reads the share of secure connections that end in a handshake
    failure (4020), whichever side of the channel saw it."""

    @pytest.fixture(autouse=True)
    def _reset_channel_counts(self):
        channel_stats.reset_for_tests()
        yield
        channel_stats.reset_for_tests()

    @pytest.mark.parametrize(
        ("code", "counts"),
        [
            (4020, {"opened": 1, "close_4020": 1}),
            (1000, {"opened": 1}),
        ],
        ids=["handshake failure", "normal close"],
    )
    async def test_the_device_close_frame_gives_the_end_code(
        self, app, registered_agent, code, counts
    ):
        agent_id, _ = registered_agent
        agent_conn = _secure_agent(app, agent_id)
        access = await _mobile_access_token(app, agent_id)
        # The test token names the viewer's id as its device.
        viewer = await app.state.db.get_user_by_email("viewer@test.local")

        with TestClient(app).websocket_connect(
            f"/relay/ws/secure/{agent_id}/requests?token={access}"
        ) as ws:
            (opened,) = await _queued_for_agent(agent_conn, 1)
            ws.close(code=code)
            # The close notice goes to the agent after the count.
            (closed,) = await _queued_for_agent(agent_conn, 1)

        assert json.loads(opened[2])["type"] == "secure_open"
        assert json.loads(closed[2])["type"] == "secure_close"
        assert await _daily_counts(app, viewer["id"]) == counts

    async def test_the_agent_close_order_gives_the_end_code(
        self, app, registered_agent
    ):
        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)
        viewer = await app.state.db.get_user_by_email("viewer@test.local")

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            _auth(tunnel, agent_id, raw_token, capabilities={"secure_channel": True})
            with pytest.raises(WebSocketDisconnect) as excinfo:
                with tc.websocket_connect(
                    f"/relay/ws/secure/{agent_id}/requests?token={access}"
                ) as ws:
                    connection_id = _next_control(tunnel, "secure_open")[
                        "connection_id"
                    ]
                    tunnel.send_bytes(_control({
                        "type": "secure_close",
                        "connection_id": connection_id,
                        "code": 4020,
                    }))
                    ws.receive_bytes()

            assert excinfo.value.code == 4020
            assert _next_control(tunnel, "secure_close")["connection_id"] == (
                connection_id
            )

        assert await _daily_counts(app, viewer["id"]) == {
            "opened": 1,
            "close_4020": 1,
        }


class TestDeviceQueue:
    @pytest.mark.parametrize(
        ("limit", "value"),
        [("DEVICE_QUEUE_MAX_BYTES", 10), ("DEVICE_QUEUE_MAX_FRAMES", 2)],
    )
    def test_a_full_queue_closes_with_4025_instead_of_a_gap(
        self, monkeypatch, limit, value
    ):
        monkeypatch.setattr(secure_ws, limit, value)
        routing = RoutingTable()
        client = _registered_client(routing, "c1")

        for _ in range(3):
            secure_ws.deliver_to_device(routing, AGENT, "c1", b"12345")
        secure_ws.deliver_to_device(routing, AGENT, "c1", b"late")

        (order,) = _drain(client)
        assert (order.code, order.reason) == (4025, "secure_channel_queue_full")
        assert client.queued_bytes == 0
        assert SEND_QUEUE_DROPS["secure_agent_to_device"] == 1

    def test_a_frame_goes_only_to_the_connection_it_names(self):
        routing = RoutingTable()
        first = _registered_client(routing, "c1")
        second = _registered_client(routing, "c2")
        plaintext = MobileClient(device_id="dev-1", websocket=_mock_ws())
        routing.register_mobile(AGENT, "events", plaintext)

        secure_ws.deliver_to_device(routing, AGENT, "c2", b"record")
        secure_ws.deliver_to_device(routing, AGENT, "events", b"record")
        secure_ws.deliver_to_device(routing, "agent-2", "c1", b"record")

        assert _drain(second) == [b"record"]
        assert first.send_queue.empty()
        assert plaintext.send_queue.empty()

    @pytest.mark.parametrize(
        ("asked", "sent"),
        [
            (4020, 4020),
            (4027, 4027),
            (WS_CLOSE_AGENT_TRANSIENT_OFFLINE, WS_CLOSE_AGENT_TRANSIENT_OFFLINE),
            (4028, 1000),
            (4003, 1000),
            (1008, 1000),
            (True, 1000),
            ("4022", 1000),
            (None, 1000),
        ],
    )
    def test_the_agent_can_ask_only_for_a_secure_channel_close_code(
        self, asked, sent
    ):
        routing = RoutingTable()
        client = _registered_client(routing, "c1")
        secure_ws.deliver_to_device(routing, AGENT, "c1", b"open result")

        secure_ws.close_from_agent(routing, AGENT, "c1", asked)
        secure_ws.deliver_to_device(routing, AGENT, "c1", b"after the close")

        record, order = _drain(client)
        assert record == b"open result"
        assert order.code == sent

    def test_a_replaced_tunnel_closes_secure_connections_only(self):
        routing = RoutingTable()
        secure = _registered_client(routing, "c1")
        secure_ws.deliver_to_device(routing, AGENT, "c1", b"of the old tunnel")
        plaintext = MobileClient(device_id="dev-1", websocket=_mock_ws())
        routing.register_mobile(AGENT, "session_io:s1", plaintext)

        assert secure_ws.close_all_for_agent(routing, AGENT) == 1

        (order,) = _drain(secure)
        assert order.code == WS_CLOSE_AGENT_TRANSIENT_OFFLINE
        assert plaintext.send_queue.empty()


class TestAgentQueueBudget:
    def test_secure_bytes_count_until_the_tunnel_writer_sends_them(
        self, monkeypatch
    ):
        conn = AgentConnection(agent_id=AGENT, websocket=_mock_ws())
        envelope = encode(CH_SECURE, "c1", b"r" * 30)
        monkeypatch.setattr(
            secure_ws, "AGENT_QUEUE_MAX_SECURE_BYTES", 2 * len(envelope)
        )

        assert secure_ws._enqueue_for_agent(conn, envelope) is True
        assert secure_ws._enqueue_for_agent(conn, envelope) is True
        assert secure_ws._enqueue_for_agent(conn, envelope) is False
        assert conn.send_queue.qsize() == 2

        secure_ws.note_secure_frame_sent(conn, _control({"type": "heartbeat"}))
        assert secure_ws._enqueue_for_agent(conn, envelope) is False

        secure_ws.note_secure_frame_sent(conn, conn.send_queue.get_nowait())
        assert secure_ws._enqueue_for_agent(conn, envelope) is True
        assert conn.secure_bytes_queued == 2 * len(envelope)
