"""Tests for the in-memory RoutingTable."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from central_server.relay import routing as routing_mod
from central_server.relay.envelope import CH_CONTROL, decode
from central_server.relay.routing import (
    MobileClient,
    RoutingTable,
    UserClient,
    safe_send_reason_and_close,
    try_enqueue_control,
)


@pytest.fixture
def routing() -> RoutingTable:
    return RoutingTable()


def _mock_ws() -> MagicMock:
    ws = MagicMock()
    ws.close = AsyncMock()
    return ws


class TestAgentOps:
    def test_unregister_returns_mobile_clients(self, routing: RoutingTable):
        ws = _mock_ws()
        routing.register_agent("agent-1", ws)
        client = MobileClient(device_id="dev-1", websocket=_mock_ws())
        routing.register_mobile("agent-1", "session_io:s1", client)
        clients = routing.unregister_agent("agent-1")
        assert len(clients) == 1
        assert clients[0].device_id == "dev-1"


class TestListAttachedSessions:
    """``list_attached_sessions`` is used on agent reconnect to replay
    ``mobile_session_attach`` for every mobile that was already wired up
    before the tunnel died. It must:

    - project only ``session_io:*`` channels (not events, sessions_list, or autoscan);
    - return the raw session id with the channel-key prefix stripped;
    - ignore channels whose client set has been fully drained.
    """

    def test_returns_ids_for_session_io_channels(self, routing: RoutingTable):
        routing.register_agent("agent-1", _mock_ws())
        c1 = MobileClient(device_id="dev-1", websocket=_mock_ws())
        c2 = MobileClient(device_id="dev-2", websocket=_mock_ws())
        routing.register_mobile("agent-1", "session_io:s1", c1)
        routing.register_mobile("agent-1", "session_io:s2", c2)

        sids = sorted(routing.list_attached_sessions("agent-1"))
        assert sids == ["s1", "s2"]

    def test_excludes_non_session_io_channels(self, routing: RoutingTable):
        routing.register_agent("agent-1", _mock_ws())
        routing.register_mobile(
            "agent-1", "events",
            MobileClient(device_id="dev-1", websocket=_mock_ws()),
        )
        routing.register_mobile(
            "agent-1", "sessions_list",
            MobileClient(device_id="dev-1", websocket=_mock_ws()),
        )
        routing.register_mobile(
            "agent-1", "autoscan:sub-1",
            MobileClient(device_id="dev-1", websocket=_mock_ws()),
        )
        routing.register_mobile(
            "agent-1", "session_io:s1",
            MobileClient(device_id="dev-1", websocket=_mock_ws()),
        )

        assert list(routing.list_attached_sessions("agent-1")) == ["s1"]

    def test_drops_ids_after_last_client_unregistered(
        self, routing: RoutingTable,
    ):
        routing.register_agent("agent-1", _mock_ws())
        client = MobileClient(device_id="dev-1", websocket=_mock_ws())
        routing.register_mobile("agent-1", "session_io:s1", client)
        assert routing.list_attached_sessions("agent-1") == ["s1"]

        routing.unregister_mobile("agent-1", "session_io:s1", client)
        assert routing.list_attached_sessions("agent-1") == []


class TestPlaintextStreamCounts:
    """The agent sends a stream in plaintext only while its count here is
    above zero. So a secure connection or an Auto Scan stream must never add
    to a count, and a session that the last plaintext client left must drop
    out of the report.
    """

    def test_counts_only_the_plaintext_listeners_of_each_stream(
        self, routing: RoutingTable
    ):
        routing.register_agent("agent-1", _mock_ws())

        def join(channel_key: str) -> MobileClient:
            client = MobileClient(device_id="dev-1", websocket=_mock_ws())
            routing.register_mobile("agent-1", channel_key, client)
            return client

        join("events")
        join("events")
        join("sessions_list")
        join("session_io:s1")
        join("session_io:s1")
        left = join("session_io:s2")
        join("secure:c1")
        join("autoscan:sub-1")
        routing.unregister_mobile("agent-1", "session_io:s2", left)

        assert routing.plaintext_stream_counts("agent-1") == {
            "events": 2,
            "sessions_list": 1,
            "sessions": {"s1": 2},
        }

    def test_an_agent_with_secure_connections_only_has_no_plaintext_listener(
        self, routing: RoutingTable
    ):
        routing.register_agent("agent-1", _mock_ws())
        for connection_id in ("c1", "c2", "c3"):
            routing.register_mobile(
                "agent-1", f"secure:{connection_id}",
                MobileClient(device_id="dev-1", websocket=_mock_ws()),
            )

        assert routing.plaintext_stream_counts("agent-1") == {
            "events": 0,
            "sessions_list": 0,
            "sessions": {},
        }


class TestTryEnqueueControl:
    """``try_enqueue_control`` is the shared wire-format helper used by
    both ``mobile_ws._send_session_lifecycle`` and
    ``agent_ws._enqueue_attach`` to encode a JSON body onto the agent's
    CH_CONTROL channel. It must return ``True`` on success, ``False``
    on a missing agent or a saturated queue, and never raise.
    """

    def test_enqueues_and_returns_true_on_free_queue(
        self, routing: RoutingTable,
    ):
        conn = routing.register_agent("agent-1", _mock_ws())

        assert try_enqueue_control(conn, {"type": "noop", "x": 1}) is True

        assert conn.send_queue.qsize() == 1
        channel, sid, payload = decode(conn.send_queue.get_nowait())
        assert channel == CH_CONTROL
        assert sid == ""
        assert json.loads(payload) == {"type": "noop", "x": 1}

    def test_returns_false_on_saturated_queue(self, routing: RoutingTable):
        conn = routing.register_agent("agent-1", _mock_ws())
        conn.send_queue = asyncio.Queue(maxsize=1)
        conn.send_queue.put_nowait(b"already-full")

        assert try_enqueue_control(conn, {"type": "ping"}) is False
        # Helper must not eat or replace the queued item.
        assert conn.send_queue.qsize() == 1
        assert conn.send_queue.get_nowait() == b"already-full"


def _admin_ws() -> MagicMock:
    """Mock WebSocket with both send_text and close as AsyncMock.

    The default ``_mock_ws`` only mocks ``close``; admin disconnect paths
    also call ``send_text`` to deliver the JSON reason frame.
    """
    ws = MagicMock()
    ws.send_text = AsyncMock()
    ws.close = AsyncMock()
    return ws


class TestUserClientOps:
    """Cover ``register_user_client``/``unregister_user_client`` and the
    admin destructive ``disconnect_user`` helper.
    """

    def test_get_user_device_ids_reports_only_verified_bindings(
        self, routing: RoutingTable
    ):
        bound = UserClient(
            user_id="u1",
            device_id="log-1",
            websocket=_admin_ws(),
            bound_device_id="dev-1",
        )
        unbound = UserClient(
            user_id="u1", device_id="log-2", websocket=_admin_ws()
        )
        other_user = UserClient(
            user_id="u2",
            device_id="log-3",
            websocket=_admin_ws(),
            bound_device_id="dev-3",
        )
        routing.register_user_client("u1", bound)
        routing.register_user_client("u1", unbound)
        routing.register_user_client("u2", other_user)

        # The log-correlation ``device_id`` is not a device identity, and one
        # account's live device says nothing about another's.
        assert routing.get_user_device_ids("u1") == {"dev-1"}
        assert routing.get_user_device_ids("u2") == {"dev-3"}
        assert routing.get_user_device_ids("nobody") == set()

    def test_get_user_device_ids_releases_the_device_on_disconnect(
        self, routing: RoutingTable
    ):
        # A binding that outlived its socket would mute that device's pushes
        # for good.
        client = UserClient(
            user_id="u1",
            device_id="log-1",
            websocket=_admin_ws(),
            bound_device_id="dev-1",
        )
        routing.register_user_client("u1", client)
        routing.unregister_user_client("u1", client)

        assert routing.get_user_device_ids("u1") == set()

    async def test_disconnect_user_sends_reason_and_closes_each_client(
        self, routing: RoutingTable
    ):
        ws1 = _admin_ws()
        ws2 = _admin_ws()
        c1 = UserClient(user_id="u1", device_id="dev-1", websocket=ws1)
        c2 = UserClient(user_id="u1", device_id="dev-2", websocket=ws2)
        routing.register_user_client("u1", c1)
        routing.register_user_client("u1", c2)

        count = await routing.disconnect_user("u1")

        assert count == 2
        for ws in (ws1, ws2):
            ws.send_text.assert_awaited_once_with(
                json.dumps({"reason": "admin_revoked"})
            )
            ws.close.assert_awaited_once_with(
                code=4010, reason="admin_revoked"
            )
        assert "u1" not in routing._user_clients

    async def test_disconnect_user_tolerates_already_closed_socket(
        self, routing: RoutingTable
    ):
        ws = MagicMock()
        ws.send_text = AsyncMock(side_effect=RuntimeError("already closed"))
        ws.close = AsyncMock(side_effect=RuntimeError("already closed"))
        client = UserClient(
            user_id="u1", device_id="dev-1", websocket=ws
        )
        routing.register_user_client("u1", client)

        count = await routing.disconnect_user("u1")
        assert count == 1


class TestDisconnectAgent:
    """``RoutingTable.disconnect_agent`` is the symmetric admin helper:
    closes the agent's WS and every paired mobile-client WS, after
    sending a JSON reason frame on each.
    """

    async def test_closes_agent_and_mobiles(self, routing: RoutingTable):
        agent_ws = _admin_ws()
        routing.register_agent("a1", agent_ws)
        mobile_ws_1 = _admin_ws()
        mobile_ws_2 = _admin_ws()
        routing.register_mobile(
            "a1",
            "session_io:s1",
            MobileClient(device_id="dev-1", websocket=mobile_ws_1),
        )
        routing.register_mobile(
            "a1",
            "events",
            MobileClient(device_id="dev-2", websocket=mobile_ws_2),
        )

        count = await routing.disconnect_agent("a1")

        # 1 agent + 2 mobiles
        assert count == 3
        assert routing.is_agent_online("a1") is False
        for ws in (agent_ws, mobile_ws_1, mobile_ws_2):
            ws.send_text.assert_awaited_once_with(
                json.dumps({"reason": "admin_revoked"})
            )
            ws.close.assert_awaited_once_with(
                code=4010, reason="admin_revoked"
            )

    async def test_agent_control_is_written_on_the_socket_before_close(
        self, routing: RoutingTable
    ):
        agent_ws = _RecordingWs()
        conn = routing.register_agent("a1", agent_ws)
        mobile_ws = _RecordingWs()
        routing.register_mobile(
            "a1",
            "session_io:s1",
            MobileClient(device_id="dev-1", websocket=mobile_ws),
        )

        await routing.disconnect_agent(
            "a1",
            agent_control={"type": "agent_uninstall"},
            agent_reason_code="agent_uninstalled",
        )

        assert [kind for kind, _ in agent_ws.events] == ["bytes", "text", "close"]
        channel, session_id, payload = decode(agent_ws.events[0][1])
        assert channel == CH_CONTROL
        assert session_id == ""
        assert json.loads(payload) == {"type": "agent_uninstall"}
        assert agent_ws.events[1][1] == json.dumps({"reason": "agent_uninstalled"})
        assert agent_ws.events[2][1] == (4010, "agent_uninstalled")
        # Bypasses the writer queue, which dies with the close.
        assert conn.send_queue.empty()
        # Mobiles keep the plain admin_revoked reason and get no control frame.
        assert mobile_ws.events == [
            ("text", json.dumps({"reason": "admin_revoked"})),
            ("close", (4010, "admin_revoked")),
        ]

    async def test_agent_control_send_failure_still_closes(
        self, routing: RoutingTable
    ):
        agent_ws = _RecordingWs(fail_bytes=True)
        routing.register_agent("a1", agent_ws)

        count = await routing.disconnect_agent(
            "a1",
            agent_control={"type": "agent_uninstall"},
            agent_reason_code="agent_uninstalled",
        )

        assert count == 1
        assert agent_ws.events[-1] == ("close", (4010, "agent_uninstalled"))
        assert routing.is_agent_online("a1") is False


class _RecordingWs:
    """WebSocket fake that records every send/close in call order."""

    def __init__(self, *, fail_bytes: bool = False) -> None:
        self.events: list[tuple[str, object]] = []
        self._fail_bytes = fail_bytes

    async def send_bytes(self, data: bytes) -> None:
        if self._fail_bytes:
            raise RuntimeError("socket already gone")
        self.events.append(("bytes", data))

    async def send_text(self, data: str) -> None:
        self.events.append(("text", data))

    async def close(self, code: int, reason: str) -> None:
        self.events.append(("close", (code, reason)))


class TestDisconnectRemovedAgent:
    """``agent_uninstall`` unlinks an agent of proto-v9 and deletes an older
    install, so the version of the live tunnel decides who gets it."""

    @staticmethod
    def _online(
        routing: RoutingTable, version: int | None
    ) -> tuple[_RecordingWs, _RecordingWs]:
        agent, mobile = _RecordingWs(), _RecordingWs()
        routing.register_agent("a1", agent).protocol_version = version
        routing.register_mobile(
            "a1", "events", MobileClient(device_id="dev-1", websocket=mobile)
        )
        return agent, mobile

    async def test_an_agent_that_unlinks_is_told_before_the_close(
        self, routing: RoutingTable
    ):
        agent, mobile = self._online(routing, 9)

        assert await routing.disconnect_removed_agent("a1", "user_deleted") == 2

        assert [kind for kind, _ in agent.events] == ["bytes", "text", "close"]
        channel, _, payload = decode(agent.events[0][1])
        assert channel == CH_CONTROL
        assert json.loads(payload) == {"type": "agent_uninstall"}
        assert agent.events[-1] == ("close", (4010, "agent_uninstalled"))
        # The apps still learn why the computer went away.
        assert mobile.events[-1] == ("close", (4010, "user_deleted"))
        assert routing.is_agent_online("a1") is False

    @pytest.mark.parametrize("version", [8, None])
    async def test_an_agent_that_would_delete_itself_gets_only_the_close(
        self, routing: RoutingTable, version
    ):
        agent, mobile = self._online(routing, version)

        assert await routing.disconnect_removed_agent("a1", "user_deleted") == 2

        assert agent.events == mobile.events == [
            ("text", json.dumps({"reason": "user_deleted"})),
            ("close", (4010, "user_deleted")),
        ]

    async def test_the_owners_choice_lowers_the_version(
        self, routing: RoutingTable
    ):
        agent, _ = self._online(routing, 8)

        await routing.disconnect_removed_agent("a1", min_protocol_version=0)

        assert agent.events[0][0] == "bytes"
        assert agent.events[-1] == ("close", (4010, "agent_uninstalled"))

    async def test_an_offline_agent_is_a_no_op(self, routing: RoutingTable):
        assert await routing.disconnect_removed_agent("a1") == 0


class TestDisconnectDevice:
    """``RoutingTable.disconnect_device`` closes what a revoked device holds:
    its mobile sockets on every agent, and the user's sockets tied to it by
    the JWT claim or the verified ``bound_device_id`` hint.
    """

    async def test_closes_only_the_devices_sockets_of_that_user(
        self, routing: RoutingTable
    ):
        revoked_mobiles = [
            MobileClient(device_id="dev-1", websocket=_RecordingWs()),
            MobileClient(device_id="dev-1", websocket=_RecordingWs()),
        ]
        kept_mobile = MobileClient(device_id="dev-2", websocket=_RecordingWs())
        routing.register_mobile("a1", "session_io:s1", revoked_mobiles[0])
        routing.register_mobile("a2", "events", revoked_mobiles[1])
        routing.register_mobile("a1", "session_io:s1", kept_mobile)
        by_claim = UserClient(
            user_id="u1", device_id="log-1", websocket=_RecordingWs(),
            token_device_id="dev-1",
        )
        by_hint = UserClient(
            user_id="u1", device_id="log-2", websocket=_RecordingWs(),
            bound_device_id="dev-1",
        )
        unbound = UserClient(user_id="u1", device_id="log-3", websocket=_RecordingWs())
        other_user = UserClient(
            user_id="u2", device_id="log-4", websocket=_RecordingWs(),
            token_device_id="dev-1",
        )
        for client in (by_claim, by_hint, unbound):
            routing.register_user_client("u1", client)
        routing.register_user_client("u2", other_user)

        count = await routing.disconnect_device("u1", "dev-1")

        assert count == 4
        for client in (*revoked_mobiles, by_claim, by_hint):
            assert client.websocket.events == [
                ("text", json.dumps({"reason": "device_revoked"})),
                ("close", (4001, "device_revoked")),
            ]
        for client in (kept_mobile, unbound, other_user):
            assert client.websocket.events == []
        assert routing.get_mobile_clients("a1", "session_io:s1") == {kept_mobile}
        assert routing.get_mobile_clients("a2", "events") == set()
        assert routing.get_user_clients("u1") == {unbound}
        assert routing.get_user_clients("u2") == {other_user}

    async def test_drops_the_user_entry_once_its_last_socket_closes(
        self, routing: RoutingTable
    ):
        client = UserClient(
            user_id="u1", device_id="log-1", websocket=_RecordingWs(),
            token_device_id="dev-1",
        )
        routing.register_user_client("u1", client)

        assert await routing.disconnect_device("u1", "dev-1") == 1
        assert "u1" not in routing._user_clients
        assert await routing.disconnect_device("ghost", "dev-1") == 0


class _StalledWs:
    """A peer that stopped reading: each send and close waits until released,
    as uvicorn's waits on a paused transport, then records the call."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.events: list[tuple[str, object]] = []

    async def send_bytes(self, data: bytes) -> None:
        await self.release.wait()
        self.events.append(("bytes", data))

    async def send_text(self, data: str) -> None:
        await self.release.wait()
        self.events.append(("text", data))

    async def close(self, code: int, reason: str) -> None:
        await self.release.wait()
        self.events.append(("close", (code, reason)))


async def _until_closed(ws: _RecordingWs | _StalledWs) -> None:
    for _ in range(200):
        if any(kind == "close" for kind, _ in ws.events):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the healthy socket was never closed")


class TestStalledPeer:
    """A peer that stopped reading holds a send or a close until TCP gives
    up. A disconnect waits for it only up to a bound, the frames still go out
    once the peer reads again, and the admin disconnects close their sockets
    side by side, so one such peer delays none of the others."""

    async def test_the_caller_returns_at_the_bound_and_the_frames_go_out_later(
        self, monkeypatch
    ):
        monkeypatch.setattr(routing_mod, "_SEND_CLOSE_TIMEOUT_S", 0.01)
        stalled = _StalledWs()

        await asyncio.wait_for(
            safe_send_reason_and_close(stalled, 4010, "admin_revoked"), 1.0
        )
        assert stalled.events == []

        # The peer reads again: a close cancelled at the bound would leave a
        # revoked device with a live socket and no routing entry.
        stalled.release.set()
        await _until_closed(stalled)
        assert stalled.events == [
            ("text", json.dumps({"reason": "admin_revoked"})),
            ("close", (4010, "admin_revoked")),
        ]

    async def test_a_failed_send_still_lets_the_close_go_out(self):
        ws = _RecordingWs()

        async def failed_send(data: str) -> None:
            raise RuntimeError("socket already gone")

        ws.send_text = failed_send

        await safe_send_reason_and_close(ws, 4010, "admin_revoked")

        assert ws.events == [("close", (4010, "admin_revoked"))]

    async def test_disconnect_user_closes_the_others_while_one_peer_stalls(
        self, routing: RoutingTable
    ):
        # Two of each, so set order cannot put every healthy socket first.
        stalled = [_StalledWs(), _StalledWs()]
        healthy = [_RecordingWs(), _RecordingWs()]
        for n, ws in enumerate([*stalled, *healthy]):
            routing.register_user_client(
                "u1", UserClient(user_id="u1", device_id=f"log-{n}", websocket=ws)
            )

        task = asyncio.create_task(routing.disconnect_user("u1"))
        for ws in healthy:
            await _until_closed(ws)

        assert not task.done()
        assert "u1" not in routing._user_clients
        for ws in stalled:
            ws.release.set()
        assert await asyncio.wait_for(task, 1.0) == 4
        for ws in (*stalled, *healthy):
            assert ws.events == [
                ("text", json.dumps({"reason": "admin_revoked"})),
                ("close", (4010, "admin_revoked")),
            ]

    async def test_disconnect_device_closes_the_others_while_one_peer_stalls(
        self, routing: RoutingTable
    ):
        stalled, healthy_mobile, healthy_user = (
            _StalledWs(), _RecordingWs(), _RecordingWs()
        )
        routing.register_mobile(
            "a1", "events", MobileClient(device_id="dev-1", websocket=stalled)
        )
        routing.register_mobile(
            "a2", "events",
            MobileClient(device_id="dev-1", websocket=healthy_mobile),
        )
        routing.register_user_client(
            "u1",
            UserClient(
                user_id="u1", device_id="log-1", websocket=healthy_user,
                token_device_id="dev-1",
            ),
        )

        task = asyncio.create_task(routing.disconnect_device("u1", "dev-1"))
        await _until_closed(healthy_mobile)
        await _until_closed(healthy_user)

        assert not task.done()
        stalled.release.set()
        assert await asyncio.wait_for(task, 1.0) == 3

    async def test_disconnect_agent_closes_the_mobiles_while_the_agent_stalls(
        self, routing: RoutingTable
    ):
        agent = _StalledWs()
        routing.register_agent("a1", agent)
        mobile = _RecordingWs()
        routing.register_mobile(
            "a1", "session_io:s1", MobileClient(device_id="dev-1", websocket=mobile)
        )

        task = asyncio.create_task(
            routing.disconnect_agent(
                "a1",
                agent_control={"type": "agent_uninstall"},
                agent_reason_code="agent_uninstalled",
            )
        )
        await _until_closed(mobile)

        assert not task.done()
        assert routing.is_agent_online("a1") is False
        agent.release.set()
        assert await asyncio.wait_for(task, 1.0) == 2
        # The control frame still goes first on the agent socket.
        assert [kind for kind, _ in agent.events] == ["bytes", "text", "close"]
        assert agent.events[-1] == ("close", (4010, "agent_uninstalled"))

    async def test_disconnect_agent_gives_up_on_a_stalled_control_frame(
        self, routing: RoutingTable, monkeypatch
    ):
        monkeypatch.setattr(routing_mod, "_SEND_CLOSE_TIMEOUT_S", 0.01)
        agent, mobile = _StalledWs(), _StalledWs()
        routing.register_agent("a1", agent)
        routing.register_mobile(
            "a1", "events", MobileClient(device_id="dev-1", websocket=mobile)
        )

        count = await asyncio.wait_for(
            routing.disconnect_agent(
                "a1",
                agent_control={"type": "agent_uninstall"},
                agent_reason_code="agent_uninstalled",
            ),
            1.0,
        )

        assert count == 2
        assert routing.is_agent_online("a1") is False
        assert routing.get_all_mobile_for_agent("a1") == []
        assert agent.events == mobile.events == []

        # Both peers read again: every frame still goes out, in order.
        agent.release.set()
        mobile.release.set()
        await _until_closed(agent)
        await _until_closed(mobile)
        assert [kind for kind, _ in agent.events] == ["bytes", "text", "close"]
        assert agent.events[-1] == ("close", (4010, "agent_uninstalled"))
        assert mobile.events == [
            ("text", json.dumps({"reason": "admin_revoked"})),
            ("close", (4010, "admin_revoked")),
        ]
