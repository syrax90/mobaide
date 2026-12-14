"""The relay side of strict mode (PROTOCOL.md "Secure channel strict mode").

The agent refuses plaintext by itself; the relay only gives clear answers: a
``4026`` close for a plaintext WebSocket and a ``403`` ``secure_channel_required``
on the proxy route. Secure connections are never touched.
"""
from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from central_server.relay import agent_ws, mobile_proxy, mobile_ws
from central_server.relay.envelope import (
    CH_CONTROL,
    CH_SECURE,
    PROTOCOL_VERSION,
    decode,
    encode,
)
from central_server.relay.mobile_proxy import MobileProxy
from central_server.relay.routing import MobileClient, RoutingTable

from tests.conftest import TEST_VIEWER_EMAIL, TEST_VIEWER_PASSWORD, AsgiWebSocket

REQUIRED = "secure_channel_required"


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


async def _next_status_notice(user_events: AsgiWebSocket) -> dict:
    """The payload of the next ``agent.status_changed`` on a user-events socket."""
    for _ in range(20):
        frame = await user_events.sent()
        envelope = json.loads(frame["text"])
        if envelope["type"] == "agent.status_changed":
            return envelope["payload"]
    raise AssertionError("no agent.status_changed from the relay")


def _until(condition) -> None:
    deadline = time.monotonic() + 5.0
    while not condition():
        assert time.monotonic() < deadline, "the relay did not get there"
        time.sleep(0.01)


async def _until_async(condition) -> None:
    deadline = time.monotonic() + 5.0
    while not condition():
        assert time.monotonic() < deadline, "the relay did not get there"
        await asyncio.sleep(0.01)


class _Socket:
    """A mobile socket; a stalled one never finishes a close, as a peer that
    stopped reading."""

    def __init__(self, *, stalled: bool = False) -> None:
        self.stalled = stalled
        self.closed: tuple[int, str] | None = None

    async def close(self, code: int, reason: str = "") -> None:
        if self.stalled:
            await asyncio.Event().wait()
        self.closed = (code, reason)


class TestTunnelCapabilities:
    @pytest.mark.parametrize(
        ("capabilities", "expected"),
        [
            ({"strict_mode": True, "custom_agent_types": True}, (True, True)),
            ({"strict_mode": "true", "custom_agent_types": 1}, (False, False)),
            ({}, (False, False)),
        ],
        ids=["true", "not true", "absent"],
    )
    async def test_only_an_explicit_true_counts(
        self, app, registered_agent, capabilities, expected
    ):
        agent_id, raw_token = registered_agent

        with TestClient(app).websocket_connect("/ws/agent-tunnel") as tunnel:
            _auth(tunnel, agent_id, raw_token, capabilities=capabilities)
            conn = app.state.routing.get_agent(agent_id)
            flags = (conn.strict_mode, conn.custom_agent_types)

        assert flags == expected

    async def test_only_the_live_tunnel_changes_the_mode(self):
        routing = RoutingTable()
        live, stale = _mock_ws(), _mock_ws()
        conn = routing.register_agent("agent-1", live)

        await agent_ws._handle_control_json(
            stale, "agent-1", {"type": "secure_mode", "strict": True}, routing
        )
        await agent_ws._handle_control_json(
            live, "agent-1", {"type": "secure_mode", "strict": "yes"}, routing
        )
        assert conn.strict_mode is False

        await agent_ws._handle_control_json(
            live, "agent-1", {"type": "secure_mode", "strict": True}, routing
        )
        assert conn.strict_mode is True


class TestStoredMode:
    """The mode is a hint for the clients (PROTOCOL.md "Secure channel strict
    mode", The list hint): the relay stores what the agent last reported, lists
    it also while the agent is offline, and tells the owner's clients at each
    handshake and after each mode change."""

    async def test_a_mode_change_is_live_at_once_and_stored_when_the_tunnel_ends(
        self, app, registered_agent, client, api_auth_headers
    ):
        agent_id, raw_token = registered_agent
        owner = await app.state.db.get_user_by_email(TEST_VIEWER_EMAIL)
        _uid, _role, user_token, _ = await app.state.auth_service.login_user(
            TEST_VIEWER_EMAIL, TEST_VIEWER_PASSWORD
        )

        async def list_entry() -> tuple[bool, bool]:
            resp = await client.get("/api/agents", headers=api_auth_headers)
            entry = {a["agent_id"]: a for a in resp.json()}[agent_id]
            return entry["online"], entry["strict_mode"]

        async def stored_mode() -> bool:
            rows = await app.state.db.list_agents_for_user(owner["id"])
            return bool({r["agent_id"]: r for r in rows}[agent_id]["strict_mode"])

        # Driven straight through ASGI: the TestClient cancels the tunnel task
        # on exit, so its teardown would never run to the end.
        user_events = AsgiWebSocket(app, "/ws/user-events", f"token={user_token}")
        assert (await user_events.sent())["type"] == "websocket.accept"
        await _until_async(lambda: app.state.routing.get_user_clients(owner["id"]))
        tunnel = AsgiWebSocket(app, "/ws/agent-tunnel", "")
        assert (await tunnel.sent())["type"] == "websocket.accept"
        tunnel.client_sends(json.dumps({
            "type": "auth",
            "agent_id": agent_id,
            "token": raw_token,
            "protocol_version": PROTOCOL_VERSION,
            "capabilities": {"strict_mode": True},
        }))
        assert json.loads((await tunnel.sent())["text"])["type"] == "auth_ok"
        notices = [await _next_status_notice(user_events)]

        # The handshake mode again, then a change.
        tunnel.client_sends(json.dumps({"type": "secure_mode", "strict": True}))
        tunnel.client_sends(json.dumps({"type": "secure_mode", "strict": False}))
        notices.append(await _next_status_notice(user_events))
        online = (await list_entry(), await stored_mode())

        tunnel.client_sends(json.dumps({"type": "secure_mode", "strict": False}))
        tunnel.client_closes()
        await tunnel.endpoint_ended()
        notices.append(await _next_status_notice(user_events))
        offline = (await list_entry(), await stored_mode())
        user_events.client_closes()
        await user_events.endpoint_ended()

        live = {"agent_id": agent_id, "online": True, "agent_protocol_version": PROTOCOL_VERSION}
        # A repeated mode sends no notice: the next one is the offline notice.
        assert notices == [
            {**live, "strict_mode": True},
            {**live, "strict_mode": False},
            {"agent_id": agent_id, "online": False},
        ]
        # Online, the list shows the live mode and the store keeps the
        # handshake value; the teardown stores the last reported mode.
        assert online == ((True, False), True)
        assert offline == ((False, False), False)

    async def test_the_live_tunnel_decides_the_listed_mode_of_an_online_agent(
        self, app, registered_agent, client, api_auth_headers
    ):
        agent_id, _ = registered_agent

        async def list_entry() -> tuple[bool, bool]:
            resp = await client.get("/api/agents", headers=api_auth_headers)
            entry = {a["agent_id"]: a for a in resp.json()}[agent_id]
            return entry["online"], entry["strict_mode"]

        await app.state.db.touch_agent_last_seen(agent_id, strict_mode=True)
        offline = await list_entry()
        conn = app.state.routing.register_agent(agent_id, _mock_ws())
        live_off = await list_entry()
        conn.strict_mode = True
        await app.state.db.touch_agent_last_seen(agent_id, strict_mode=False)
        live_on = await list_entry()

        assert [offline, live_off, live_on] == [(False, True), (True, False), (True, True)]


class TestPlaintextWebSockets:
    async def test_a_strict_notice_closes_plaintext_clients_and_keeps_secure_ones(
        self, app, registered_agent
    ):
        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            _auth(tunnel, agent_id, raw_token, capabilities={"secure_channel": True})
            with tc.websocket_connect(
                f"/relay/ws/secure/{agent_id}/events?token={access}"
            ) as secure:
                connection_id = _next_control(tunnel, "secure_open")["connection_id"]
                with pytest.raises(WebSocketDisconnect) as closed:
                    with tc.websocket_connect(
                        f"/relay/ws/events/{agent_id}?token={access}"
                    ) as plaintext:
                        _next_control(tunnel, "request_events_snapshot")
                        tunnel.send_bytes(_control({"type": "secure_mode", "strict": True}))
                        plaintext.receive_text()

                tunnel.send_bytes(encode(CH_SECURE, connection_id, b"still open"))
                assert secure.receive_bytes() == b"still open"

        assert (closed.value.code, closed.value.reason) == (4026, REQUIRED)

    async def test_a_peer_that_stopped_reading_holds_up_neither_the_tunnel_reader_nor_routing(
        self, monkeypatch
    ):
        monkeypatch.setattr(mobile_ws, "_DESYNC_CLOSE_TIMEOUT_S", 0.01)
        routing = RoutingTable()
        stalled, reading, secure = _Socket(stalled=True), _Socket(), _Socket()
        routing.register_mobile("agent-1", "events", MobileClient("d1", stalled))
        routing.register_mobile("agent-1", "session_io:s1", MobileClient("d2", reading))
        secure_client = MobileClient("d3", secure)
        routing.register_mobile("agent-1", "secure:c1", secure_client)
        before = set(mobile_ws._strict_close_tasks)

        # The tunnel reader calls it without an await.
        assert mobile_ws.close_plaintext_for_strict_agent(routing, "agent-1") == 2
        assert routing.get_all_mobile_for_agent("agent-1") == [secure_client]

        closes = mobile_ws._strict_close_tasks - before
        await asyncio.wait_for(asyncio.gather(*closes), 1.0)
        assert (reading.closed, stalled.closed, secure.closed) == ((4026, REQUIRED), None, None)

    async def test_a_strict_agent_refuses_a_new_plaintext_client_until_it_turns_strict_off(
        self, app, registered_agent, monkeypatch
    ):
        agent_id, raw_token = registered_agent
        access = await _mobile_access_token(app, agent_id)
        uses: list[tuple] = []
        monkeypatch.setattr(mobile_ws, "note_channel_use", lambda *args, **kw: uses.append(args))

        tc = TestClient(app)
        with tc.websocket_connect("/ws/agent-tunnel") as tunnel:
            _auth(tunnel, agent_id, raw_token, capabilities={"strict_mode": True})
            with pytest.raises(WebSocketDisconnect) as refused:
                with tc.websocket_connect(
                    f"/relay/ws/events/{agent_id}?token={access}"
                ) as plaintext:
                    plaintext.receive_text()
            # A refused client is no plaintext use of the agent.
            assert uses == []

            tunnel.send_bytes(_control({"type": "secure_mode", "strict": False}))
            _until(lambda: app.state.routing.get_agent(agent_id).strict_mode is False)
            with tc.websocket_connect(f"/relay/ws/events/{agent_id}?token={access}"):
                _next_control(tunnel, "request_events_snapshot")

        assert (refused.value.code, refused.value.reason) == (4026, REQUIRED)
        assert len(uses) == 1


class TestProxyRoute:
    async def test_a_strict_agent_gets_no_proxy_call_and_no_plaintext_use_is_noted(
        self, client, app, registered_agent, monkeypatch
    ):
        agent_id, _ = registered_agent
        access = await _mobile_access_token(app, agent_id)
        app.state.mobile_proxy = MobileProxy(app.state.routing)
        conn = app.state.routing.register_agent(agent_id, _mock_ws())
        conn.strict_mode = True
        forwarded: list[str] = []
        uses: list[tuple] = []

        async def forward(agent_id, method, path, query=None, body=None, timeout=30.0):
            forwarded.append(path)
            return {"status": 200, "body": []}

        app.state.mobile_proxy.forward = forward
        monkeypatch.setattr(mobile_proxy, "note_channel_use", lambda *args, **kw: uses.append(args))

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": "custom_aaaaaaaaaaaa"},
            headers={"Authorization": f"Bearer {access}"},
        )

        assert (resp.status_code, resp.json()) == (403, {"detail": REQUIRED})
        assert forwarded == []
        assert uses == []
