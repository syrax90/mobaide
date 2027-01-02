"""What the agent does on an open secure connection: the request channel and
the per-device streams, driven through a ``RelayClient`` with a fake tunnel."""
from __future__ import annotations

import asyncio
import errno
import json
import os
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import pytest

from mobaide.agent.events.bus import AgentEvent
from mobaide.core.models import SessionEvent, SessionState
from mobaide.relay.client import (
    FRAME_CHAT,
    FRAME_INPUT,
    FRAME_OUTPUT,
    FRAME_REPLAY,
    FRAME_REPLAY_END,
    FRAME_STATE,
    RelayClient,
)
from mobaide.relay import secure_handlers
from mobaide.relay.envelope import CH_CONTROL, CH_SECURE, decode, encode
from mobaide.relay.secure_handlers import RequestIdMemory
from mobaide.secure_channel import connections
from mobaide.secure_channel.approval_ticket import make_ticket
from mobaide.secure_channel.channel import (
    DeviceHandshake,
    DeviceHello,
    Purpose,
    build_prologue,
)
from mobaide.secure_channel.connections import PURPOSE_NAMES
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.orders import UNINSTALL_PATH
from mobaide.secure_channel.state import load_secure_channel_state
from mobaide.secure_channel.store import (
    AGENT_KEY_FILE,
    DeviceList,
    SecureStoreError,
    replace_agent_key,
)

DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
_PURPOSE_NAMES = {purpose: name for name, purpose in PURPOSE_NAMES.items()}
_WAIT = 5.0


class _Tunnel:
    """The agent's relay tunnel: keeps what the agent sends, by channel."""

    def __init__(self) -> None:
        self.secure: dict[str, asyncio.Queue[bytes]] = defaultdict(asyncio.Queue)
        self.controls: asyncio.Queue[dict] = asyncio.Queue()
        self.plaintext: list[tuple[int, str, bytes]] = []

    async def send(self, data: bytes) -> None:
        channel, session_id, payload = decode(data)
        if channel == CH_SECURE:
            self.secure[session_id].put_nowait(payload)
        elif channel == CH_CONTROL:
            self.controls.put_nowait(json.loads(payload))
        else:
            self.plaintext.append((channel, session_id, payload))

    async def control(self) -> dict:
        return await asyncio.wait_for(self.controls.get(), _WAIT)


class _Device:
    def __init__(
        self,
        client: RelayClient,
        tunnel: _Tunnel,
        agent_public_key: bytes,
        connection_id: str,
        purpose: Purpose = Purpose.REQUESTS,
        session_id: str = "",
        key: KeyPair | None = None,
        device_id: str = DEVICE_ID,
    ) -> None:
        self.client = client
        self.tunnel = tunnel
        self.agent_public_key = agent_public_key
        self.connection_id = connection_id
        self.purpose = purpose
        self.session_id = session_id
        self.key = key or KeyPair.generate()
        self.device_id = device_id
        self.channel = None

    async def _frame(self, data: bytes) -> None:
        await self.client._handle_binary(
            encode(CH_SECURE, self.connection_id, data), self.tunnel
        )

    async def send(self, message: bytes) -> None:
        for record in self.channel.seal(message):
            await self._frame(record)

    async def receive(self) -> bytes:
        while True:
            record = await asyncio.wait_for(
                self.tunnel.secure[self.connection_id].get(), _WAIT
            )
            message = self.channel.open(record)
            if message is not None:
                return message

    async def open(self, **request) -> dict:
        notice = {
            "type": "secure_open",
            "connection_id": self.connection_id,
            "purpose": _PURPOSE_NAMES[self.purpose],
        }
        if self.session_id:
            notice["session_id"] = self.session_id
        await self.client._handle_control(json.dumps(notice).encode(), self.tunnel)
        handshake = DeviceHandshake(
            device_key=self.key,
            agent_public_key=self.agent_public_key,
            prologue=build_prologue(
                self.purpose, self.client._config.agent_id, self.session_id
            ),
        )
        await self._frame(handshake.start(DeviceHello(name="Pixel 8", platform="android")))
        self.channel = handshake.finish(
            await asyncio.wait_for(self.tunnel.secure[self.connection_id].get(), _WAIT)
        )
        await self.send(json.dumps({"device_id": self.device_id, **request}).encode())
        return json.loads(await self.receive())

    async def request(self, **request) -> dict:
        await self.send(json.dumps(request).encode())
        return json.loads(await self.receive())

    async def confirm(self) -> None:
        """Tell the agent that every record so far arrived."""
        await self._frame(self.channel.ping())


class _Agent:
    def __init__(self, client: RelayClient, tunnel: _Tunnel, state) -> None:
        self.client = client
        self.tunnel = tunnel
        self.state = state

    def device(self, connection_id: str, purpose=Purpose.REQUESTS, **kwargs) -> _Device:
        return _Device(
            self.client, self.tunnel, self.state.agent_key.public_key,
            connection_id, purpose, **kwargs,
        )

    def enrol(self, device: _Device) -> None:
        self.state.devices.enrol(
            device_key=device.key.public_key.hex(),
            name="Pixel 8",
            platform="android",
            device_id=DEVICE_ID,
        )

    async def enrolled_device(self, connection_id: str, purpose=Purpose.REQUESTS, **kwargs):
        device = self.device(connection_id, purpose, **kwargs)
        self.enrol(device)
        assert await device.open() == {"ok": True}
        return device


def _replace_agent_key(directory) -> None:
    """``key replace`` at the computer.

    The agent notices a new key by the file's time and size, and a coarse file
    clock can give the new file the time of the old one, so the time moves on.
    """
    replace_agent_key(directory)
    key_file = directory / AGENT_KEY_FILE
    later = key_file.stat().st_mtime_ns + 1_000_000_000
    os.utime(key_file, ns=(later, later))


async def _until(condition) -> None:
    for _ in range(100):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the agent did not get there")


@contextmanager
def _device_that_confirms_nothing(agent: _Agent, monkeypatch):
    """A slow device. While this lasts the writer of a connection holds its
    next message back, that one message fills the outbox, and the next
    sender waits for room."""
    secure = agent.client._secure
    with monkeypatch.context() as limits:
        limits.setattr(connections, "OUTBOX_MAX_MESSAGES", 1)
        limits.setattr(secure, "timings", replace(secure.timings, window_bytes=1))
        yield


class _PrintingSession:
    """A running session "s1" and the queue that its fan-out gives the secure
    connection. The queue comes from the real fan-out, so it holds as many
    events as a real one."""

    def __init__(self, mock_session_manager, monkeypatch, *, is_chat: bool = False) -> None:
        from mobaide.agent.ws import session_io
        from mobaide.agent.ws.event_fanout import SessionEventFanout

        self.ring = bytearray(b"old ")
        self.dropped: list[bytes] = []
        self._event_type = "chat" if is_chat else "output"
        session = AsyncMock()
        session.session_id = "s1"
        session.state = SessionState.RUNNING
        session.pid = 42
        session.is_chat = is_chat
        session.iter_ring_chunks = MagicMock(side_effect=lambda: iter([bytes(self.ring)]))
        mock_session_manager.get_session = AsyncMock(return_value=session)
        self.output = SessionEventFanout(session).subscribe()
        fanout = MagicMock()
        fanout.subscribe.return_value = self.output
        monkeypatch.setattr(session_io, "ensure_fanout", lambda _state, _session: fanout)

    def write(self, data: bytes) -> None:
        """The session prints; the fan-out drops the event for a full queue."""
        self.ring.extend(data)
        try:
            self.output.put_nowait(
                SessionEvent(event_type=self._event_type, session_id="s1", data=data)
            )
        except asyncio.QueueFull:
            self.dropped.append(data)


def _relay_client(
    relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
    mock_app_state, secure_channel,
) -> RelayClient:
    mock_app_state.workspaces_store = None
    mock_session_manager.list_sessions = MagicMock(return_value=[])
    return RelayClient(
        config=relay_config,
        session_manager=mock_session_manager,
        event_bus=mock_event_bus,
        broadcaster=mock_broadcaster,
        app_state=mock_app_state,
        secure_channel=secure_channel,
    )


@pytest.fixture
async def agent(
    relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
    mock_app_state, tmp_path,
):
    state = load_secure_channel_state(tmp_path)
    client = _relay_client(
        relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
        mock_app_state, state,
    )
    tunnel = _Tunnel()
    client._ws = tunnel
    yield _Agent(client, tunnel, state)
    await client.stop()


class TestRequestIdMemory:
    def test_an_id_runs_once_for_each_device_key(self):
        memory = RequestIdMemory()

        assert memory.claim("device-a", "r1") == "new"
        assert memory.claim("device-a", "r1") == "duplicate"
        assert memory.claim("device-b", "r1") == "new"

    def test_a_full_memory_refuses_and_forgets_nothing(self):
        memory = RequestIdMemory(max_per_device=2)
        memory.claim("device-a", "r1")
        memory.claim("device-a", "r2")

        assert memory.claim("device-a", "r3") == "full"
        assert memory.claim("device-a", "r1") == "duplicate"
        assert memory.claim("device-b", "r3") == "new"

    def test_an_id_is_free_again_only_after_the_keep_time(self):
        now = [0.0]
        memory = RequestIdMemory(keep_seconds=600, clock=lambda: now[0])
        memory.claim("device-a", "r1")

        now[0] = 599.0
        assert memory.claim("device-a", "r1") == "duplicate"
        now[0] = 600.0
        assert memory.claim("device-a", "r1") == "new"


class TestTunnelAuth:
    async def test_the_agent_says_that_it_serves_secure_connections_orders_and_tickets(
        self, agent
    ):
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({"type": "auth_ok"}))

        await agent.client._authenticate(ws)

        sent = json.loads(ws.send.call_args[0][0])
        assert sent["capabilities"] == {
            "secure_channel": True, "device_orders": True, "approval_tickets": True,
            "custom_agent_types": True, "preview": True, "strict_mode": True,
        }

    async def test_an_agent_without_a_key_store_does_not_and_refuses_a_connection(
        self, relay_config, mock_session_manager, mock_event_bus,
        mock_broadcaster, mock_app_state,
    ):
        client = _relay_client(
            relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
            mock_app_state, None,
        )
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({"type": "auth_ok"}))
        await client._authenticate(ws)
        tunnel = _Tunnel()
        client._ws = tunnel

        notice = {"type": "secure_open", "connection_id": "c1", "purpose": "events"}
        await client._handle_control(json.dumps(notice).encode(), tunnel)
        await client._handle_binary(encode(CH_SECURE, "c1", b"message 1"), tunnel)

        assert json.loads(ws.send.call_args[0][0])["capabilities"] == {
            "custom_agent_types": True, "preview": True, "strict_mode": True,
        }
        assert await tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": 4024,
        }
        assert tunnel.secure["c1"].empty()


class TestRequestChannel:
    async def test_the_answer_comes_back_inside_the_connection_and_not_through_the_relay(
        self, agent, mock_session_manager
    ):
        device = await agent.enrolled_device("c1")

        response = await device.request(
            request_id="r1", method="get", path="/api/sessions"
        )

        assert response == {"request_id": "r1", "status": 200, "body": []}
        assert agent.tunnel.controls.empty()
        assert agent.tunnel.plaintext == []

    async def test_a_request_sent_again_after_a_reconnect_does_not_run_twice(
        self, agent, mock_session_manager
    ):
        key = KeyPair.generate()
        first = await agent.enrolled_device("c1", key=key)
        assert (await first.request(
            request_id="r1", method="GET", path="/api/sessions"
        ))["status"] == 200
        await agent.client._handle_control(
            json.dumps({"type": "secure_close", "connection_id": "c1"}).encode(),
            agent.tunnel,
        )

        second = agent.device("c2", key=key)
        assert await second.open() == {"ok": True}
        repeat = await second.request(
            request_id="r1", method="GET", path="/api/sessions"
        )
        other = await agent.enrolled_device("c3")
        fresh = await other.request(request_id="r1", method="GET", path="/api/sessions")

        assert repeat == {
            "request_id": "r1",
            "status": 409,
            "body": {"detail": "duplicate_request"},
        }
        assert fresh["status"] == 200
        assert mock_session_manager.list_sessions.call_count == 2

    # ``key replace`` empties the list too; its devices must learn "key
    # changed" (4020), never "removed" (4022).
    @pytest.mark.parametrize(
        ("command", "code"), [("devices remove", 4022), ("key replace", 4020)]
    )
    async def test_a_device_removed_from_the_list_runs_nothing_more(
        self, agent, mock_session_manager, command, code
    ):
        device = await agent.enrolled_device("c1")
        if command == "key replace":
            _replace_agent_key(agent.state.directory)
        else:
            DeviceList(agent.state.directory).remove(device.key.public_key.hex())

        await device.send(json.dumps(
            {"request_id": "r1", "method": "GET", "path": "/api/sessions"}
        ).encode())

        assert await agent.tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": code,
        }
        assert agent.tunnel.secure["c1"].empty()
        mock_session_manager.list_sessions.assert_not_called()

    @pytest.mark.parametrize(
        "request_fields",
        [
            {"method": "TRACE", "path": "/api/sessions"},
            {"method": "GET", "path": "api/sessions"},
            {"method": "GET", "path": "/" + "a" * 2048},
            {"method": "GET", "path": "/api/sessions", "query": ["a"]},
            {"path": "/api/sessions"},
        ],
        ids=["unknown method", "relative path", "path too long", "query list", "no method"],
    )
    async def test_a_request_with_a_wrong_shape_gets_400_and_runs_nothing(
        self, agent, mock_session_manager, request_fields
    ):
        device = await agent.enrolled_device("c1")

        response = await device.request(request_id="r1", **request_fields)

        assert response == {
            "request_id": "r1",
            "status": 400,
            "body": {"detail": "Invalid request"},
        }
        mock_session_manager.list_sessions.assert_not_called()

    @pytest.mark.parametrize(
        "message",
        [
            b'{"method": "GET", "path": "/api/sessions"}',
            b'{"request_id": "has space", "method": "GET", "path": "/api/sessions"}',
            b'{"request_id": "' + b"r" * 65 + b'", "method": "GET", "path": "/"}',
            b"not json",
        ],
        ids=["no request id", "bad characters", "id too long", "not json"],
    )
    async def test_a_message_without_a_valid_request_id_closes_with_4021(
        self, agent, message
    ):
        device = await agent.enrolled_device("c1")

        await device.send(message)

        assert await agent.tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": 4021,
        }

    async def test_a_device_cannot_set_the_fields_that_only_the_relay_may_write(
        self, agent, monkeypatch
    ):
        routed: list[dict] = []
        audited: list[tuple[str, dict]] = []

        async def route(ctrl: dict, _ws) -> None:
            routed.append(ctrl)
            await ctrl["_reply"](201, {"session_id": "s-new"})

        monkeypatch.setattr(agent.client, "_route_proxy_request", route)
        monkeypatch.setattr(
            secure_handlers, "audit_event",
            lambda action, **fields: audited.append((action, fields)),
        )
        device = await agent.enrolled_device("c1")

        response = await device.request(
            request_id="r1",
            method="POST",
            path="/api/sessions",
            query={"page": 2},
            body={
                "kind": "custom_ab12",
                "resolved_command": ["sh", "-c", "evil"],
                "resolved_name": "Evil",
            },
        )

        assert response == {
            "request_id": "r1",
            "status": 201,
            "body": {"session_id": "s-new"},
        }
        (ctrl,) = routed
        assert ctrl["body"] == {"kind": "custom_ab12"}
        assert (ctrl["method"], ctrl["path"], ctrl["query"]) == (
            "POST", "/api/sessions", {"page": "2"},
        )
        ((action, audit),) = audited
        assert action == "secure_channel.request"
        assert audit["actor"] == f"device:{device.key.public_key.hex()[:16]}"
        assert (audit["target"], audit["status"], audit["device_name"]) == (
            "POST /api/sessions", 201, "Pixel 8",
        )

    @pytest.mark.usefixtures("compatible_mode")
    async def test_a_reply_target_from_the_relay_is_never_used(
        self, agent, mock_session_manager
    ):
        notice = {
            "type": "proxy_request",
            "request_id": "r1",
            "method": "GET",
            "path": "/api/sessions",
            "_reply": "c1",
        }

        await agent.client._handle_control(json.dumps(notice).encode(), agent.tunnel)

        response = await agent.tunnel.control()
        assert (response["type"], response["request_id"], response["status"]) == (
            "proxy_response", "r1", 200,
        )

    @pytest.mark.usefixtures("compatible_mode")
    async def test_a_response_that_waits_for_a_slow_device_does_not_hold_up_the_tunnel_reader(
        self, agent, mock_session_manager, monkeypatch
    ):
        device = await agent.enrolled_device("c1")
        notice = {
            "type": "proxy_request",
            "request_id": "p1",
            "method": "GET",
            "path": "/api/sessions",
        }

        with _device_that_confirms_nothing(agent, monkeypatch):
            # The first response fills the outbox, and the second waits for room.
            for request_id in ("r1", "r2"):
                await device.send(json.dumps(
                    {"request_id": request_id, "method": "GET", "path": "/api/sessions"}
                ).encode())
            await _until(lambda: mock_session_manager.list_sessions.call_count == 2)
            await asyncio.wait_for(
                agent.client._handle_control(json.dumps(notice).encode(), agent.tunnel),
                _WAIT,
            )
            plaintext = await agent.tunnel.control()
            nothing_reached_the_device = agent.tunnel.secure["c1"].empty()
        await device.confirm()
        late = [json.loads(await device.receive()) for _ in range(2)]

        assert (plaintext["type"], plaintext["request_id"], plaintext["status"]) == (
            "proxy_response", "p1", 200,
        )
        assert nothing_reached_the_device
        assert [(response["request_id"], response["status"]) for response in late] == [
            ("r1", 200), ("r2", 200),
        ]

    async def test_a_request_that_started_runs_to_its_end_when_its_connection_closes(
        self, agent, mock_session_manager, monkeypatch
    ):
        steps: list[str] = []
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def stop_session(session_id: str, *, force: bool) -> None:
            steps.append(f"stop {session_id} started")
            started.set()
            await release.wait()
            steps.append(f"stop {session_id} finished")
            finished.set()

        mock_session_manager.stop_session = stop_session
        audited: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            secure_handlers, "audit_event",
            lambda action, **fields: audited.append((action, fields)),
        )
        key = KeyPair.generate()
        request = {"request_id": "r1", "method": "DELETE", "path": "/api/sessions/s1"}
        first = await agent.enrolled_device("c1", key=key)

        await first.send(json.dumps(request).encode())
        await asyncio.wait_for(started.wait(), _WAIT)
        await agent.client._handle_control(
            json.dumps({"type": "secure_close", "connection_id": "c1"}).encode(),
            agent.tunnel,
        )
        second = agent.device("c2", key=key)
        assert await second.open() == {"ok": True}
        release.set()
        await asyncio.wait_for(finished.wait(), _WAIT)
        repeat = await second.request(**request)

        assert repeat == {
            "request_id": "r1",
            "status": 409,
            "body": {"detail": "duplicate_request"},
        }
        assert steps == ["stop s1 started", "stop s1 finished"]
        ((action, audit),) = audited
        assert (action, audit["target"], audit["status"]) == (
            "secure_channel.request", "DELETE /api/sessions/s1", 204,
        )

    async def test_refused_requests_close_the_connection_only_for_a_device_that_reads_no_answer(
        self, agent, monkeypatch
    ):
        started = asyncio.Event()

        async def route(_ctrl: dict, _ws) -> None:
            """A request that does not end: the requests behind it wait."""
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(agent.client, "_route_proxy_request", route)
        monkeypatch.setattr(secure_handlers, "MAX_REQUESTS_WAITING", 2)
        device = await agent.enrolled_device("c1")

        def request(number: int) -> dict:
            return {"request_id": f"r{number}", "method": "GET", "path": "/api/sessions"}

        await device.send(json.dumps(request(1)).encode())
        await asyncio.wait_for(started.wait(), _WAIT)
        for number in (2, 3):
            await device.send(json.dumps(request(number)).encode())
        # More refusals than the limit, but the device reads each answer.
        refused = [await device.request(**request(number)) for number in (4, 5, 6)]
        with _device_that_confirms_nothing(agent, monkeypatch):
            # At most one answer fits the outbox and two wait for room, so
            # the fourth refusal is past the limit.
            for number in (7, 8, 9, 10):
                await device.send(json.dumps(request(number)).encode())
            close = await agent.tunnel.control()

        assert [(response["request_id"], response["status"]) for response in refused] == [
            ("r4", 503), ("r5", 503), ("r6", 503),
        ]
        assert close == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": 4025,
        }


class TestStreams:
    async def test_the_events_snapshot_goes_to_the_device_that_connected_only(
        self, agent, mock_event_bus
    ):
        device = await agent.enrolled_device("c1", Purpose.EVENTS)

        snapshot = json.loads(await device.receive())
        mock_event_bus.subscribe.return_value.put_nowait(
            AgentEvent(type="session.updated", payload={"session": {"session_id": "s1"}})
        )
        live = json.loads(await device.receive())

        assert snapshot == {"type": "sessions.changed", "payload": {"sessions": []}}
        assert live == {
            "type": "session.updated",
            "payload": {"session": {"session_id": "s1"}},
        }
        mock_event_bus.publish.assert_not_called()
        assert agent.tunnel.plaintext == []

    async def test_the_session_list_comes_first_and_then_each_change(
        self, agent, mock_broadcaster
    ):
        device = await agent.enrolled_device("c1", Purpose.SESSIONS_LIST)

        first = json.loads(await device.receive())
        mock_broadcaster.subscribe.return_value.put_nowait('[{"session_id":"s1"}]')
        change = json.loads(await device.receive())

        assert first == []
        assert change == [{"session_id": "s1"}]
        assert agent.tunnel.plaintext == []

    async def test_a_session_replay_goes_to_the_device_that_attached_only(
        self, agent, mock_session_manager, monkeypatch
    ):
        from mobaide.agent.ws import session_io

        session = AsyncMock()
        session.session_id = "s1"
        session.state = SessionState.RUNNING
        session.pid = 42
        session.iter_ring_chunks = MagicMock(side_effect=lambda: iter([b"hello ", b"world"]))
        mock_session_manager.get_session = AsyncMock(return_value=session)
        fanout = MagicMock()
        output: asyncio.Queue = asyncio.Queue()
        fanout.subscribe.return_value = output
        monkeypatch.setattr(session_io, "ensure_fanout", lambda _state, _session: fanout)

        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="s1")
        replay = [await device.receive() for _ in range(5)]
        output.put_nowait(SessionEvent(event_type="output", session_id="s1", data=b"live"))
        live = await device.receive()
        await device.send(FRAME_INPUT + b"ls\r")
        await agent.client._handle_control(
            json.dumps({"type": "secure_close", "connection_id": "c1"}).encode(),
            agent.tunnel,
        )
        for _ in range(100):
            if session.write.await_count and fanout.unsubscribe.called:
                break
            await asyncio.sleep(0.01)

        assert replay[0][:1] == FRAME_STATE
        assert json.loads(replay[0][1:]) == {"status": "running", "pid": 42}
        assert replay[1:] == [
            FRAME_REPLAY,
            FRAME_OUTPUT + b"hello ",
            FRAME_OUTPUT + b"world",
            FRAME_REPLAY_END,
        ]
        assert live == FRAME_OUTPUT + b"live"
        session.write.assert_awaited_once_with(b"ls\r")
        fanout.unsubscribe.assert_called_once_with(output)
        assert agent.tunnel.plaintext == []

    async def test_output_that_the_replay_holds_is_not_sent_again_after_it(
        self, agent, mock_session_manager, monkeypatch
    ):
        """The fan-out hands an event over after the ring got its bytes: the
        event of the replay's last output can still reach a new connection."""
        from mobaide.agent.ws import session_io

        session = AsyncMock()
        session.session_id = "s1"
        session.state = SessionState.RUNNING
        session.pid = 42
        session.output_seq = 2
        session.iter_ring_chunks = MagicMock(side_effect=lambda: iter([b"hello ", b"world"]))
        mock_session_manager.get_session = AsyncMock(return_value=session)
        fanout = MagicMock()
        output: asyncio.Queue = asyncio.Queue()
        output.put_nowait(SessionEvent(event_type="output", session_id="s1", data=b"world", seq=2))
        output.put_nowait(SessionEvent(event_type="output", session_id="s1", data=b"live", seq=3))
        fanout.subscribe.return_value = output
        monkeypatch.setattr(session_io, "ensure_fanout", lambda _state, _session: fanout)

        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="s1")
        while await device.receive() != FRAME_REPLAY_END:
            pass

        assert await device.receive() == FRAME_OUTPUT + b"live"

    async def test_with_no_plaintext_listener_live_output_goes_to_the_secure_connection_only(
        self, agent, mock_session_manager, monkeypatch
    ):
        """The relay reports no plaintext client of the session. The plaintext
        bridge of the session then sends nothing to the tunnel, and the device
        on the secure connection still gets every byte."""
        from mobaide.agent.ws import session_io

        session = AsyncMock()
        session.session_id = "s1"
        session.state = SessionState.RUNNING
        session.pid = 42
        session.iter_ring_chunks = MagicMock(side_effect=lambda: iter([]))
        mock_session_manager.get_session = AsyncMock(return_value=session)
        subscribers: list[asyncio.Queue] = []

        def subscribe() -> asyncio.Queue:
            subscribers.append(asyncio.Queue())
            return subscribers[-1]

        fanout = MagicMock()
        fanout.subscribe.side_effect = subscribe
        monkeypatch.setattr(session_io, "ensure_fanout", lambda _state, _session: fanout)
        relay = AsyncMock()
        relay.recv = AsyncMock(
            return_value=json.dumps(
                {"type": "auth_ok", "capabilities": {"plaintext_streams": True}}
            )
        )
        await agent.client._authenticate(relay)
        agent.client._bridge_session(session, agent.tunnel)

        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="s1")
        while await device.receive() != FRAME_REPLAY_END:
            pass
        for queue in subscribers:
            queue.put_nowait(
                SessionEvent(event_type="output", session_id="s1", data=b"secret")
            )
        live = await device.receive()
        for _ in range(100):
            if all(queue.empty() for queue in subscribers):
                break
            await asyncio.sleep(0.01)

        assert len(subscribers) == 2
        assert live == FRAME_OUTPUT + b"secret"
        assert agent.tunnel.plaintext == []

    async def test_a_session_that_the_agent_does_not_have_is_shown_as_stopped(
        self, agent
    ):
        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="gone")

        frame = await device.receive()

        assert frame[:1] == FRAME_STATE
        assert json.loads(frame[1:]) == {"status": "stopped"}

    async def test_auto_scan_is_refused_when_the_agent_has_none(
        self, agent, mock_app_state
    ):
        mock_app_state.autoscan_manager = None
        device = agent.device("c1", Purpose.AUTOSCAN)
        agent.enrol(device)

        assert await device.open() == {"ok": False, "error": "open_refused"}
        assert await agent.tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": 4024,
        }

    @pytest.mark.parametrize("message", [b"not json", b'["scan-1"]', b"\xff\xfe"])
    async def test_an_auto_scan_message_that_is_not_a_json_object_closes_with_4021(
        self, agent, mock_app_state, message
    ):
        manager = mock_app_state.autoscan_manager
        manager.all_instances.return_value = []
        manager.list_response.return_value = {"scans": []}
        device = await agent.enrolled_device("c1", Purpose.AUTOSCAN)
        await device.send(b'{"subscribe": ["scan-1"]}')
        assert json.loads(await device.receive())["type"] == "snapshot"

        await device.send(message)

        assert await agent.tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": 4021,
        }

    async def test_a_slow_device_misses_no_output_while_its_backlog_is_below_the_byte_limit(
        self, agent, mock_session_manager, monkeypatch
    ):
        session = _PrintingSession(mock_session_manager, monkeypatch)
        chunks = [b"%d;" % number for number in range(session.output.maxsize + 200)]
        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="s1")
        while await device.receive() != FRAME_REPLAY_END:
            pass

        with _device_that_confirms_nothing(agent, monkeypatch):
            # More events than the fan-out queue holds, a few at a time, as a
            # session prints them.
            for start in range(0, len(chunks), 50):
                for chunk in chunks[start:start + 50]:
                    session.write(chunk)
                await _until(session.output.empty)
        await device.confirm()
        frames = [await device.receive() for _ in chunks]
        session.write(b"end")
        live = await device.receive()

        assert session.dropped == []
        assert frames == [FRAME_OUTPUT + chunk for chunk in chunks]
        assert live == FRAME_OUTPUT + b"end"

    async def test_a_device_that_fell_behind_by_more_than_a_replay_gets_the_replay_again_once(
        self, agent, mock_session_manager, monkeypatch
    ):
        monkeypatch.setattr(secure_handlers, "RING_MAX_BYTES", 64)
        session = _PrintingSession(mock_session_manager, monkeypatch)
        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="s1")
        while await device.receive() != FRAME_REPLAY_END:
            pass

        with _device_that_confirms_nothing(agent, monkeypatch):
            # "1" fills the outbox, "2" waits for room and "3" waits behind
            # it. The long line then passes the limit, and "4" comes after.
            for data in (b"1", b"2", b"3", b"x" * 65, b"4"):
                session.write(data)
                await _until(session.output.empty)
        await device.confirm()
        frames = [await device.receive() for _ in range(6)]
        session.write(b"5")
        live = await device.receive()

        assert frames[:2] == [FRAME_OUTPUT + b"1", FRAME_OUTPUT + b"2"]
        assert frames[2][:1] == FRAME_STATE
        assert json.loads(frames[2][1:]) == {"status": "running", "pid": 42}
        assert frames[3:] == [
            FRAME_REPLAY,
            FRAME_OUTPUT + b"old 123" + b"x" * 65 + b"4",
            FRAME_REPLAY_END,
        ]
        assert live == FRAME_OUTPUT + b"5"

    async def test_a_chat_session_whose_device_fell_behind_is_closed_with_4025(
        self, agent, mock_session_manager, monkeypatch
    ):
        monkeypatch.setattr(secure_handlers, "RING_MAX_BYTES", 64)
        session = _PrintingSession(mock_session_manager, monkeypatch, is_chat=True)
        device = await agent.enrolled_device("c1", Purpose.SESSION_IO, session_id="s1")
        while await device.receive() != FRAME_REPLAY_END:
            pass

        with _device_that_confirms_nothing(agent, monkeypatch):
            for data in (b'{"n":1}', b'{"n":2}', b'{"n":3}', b"x" * 65):
                session.write(data)
                await _until(session.output.empty)
        await device.confirm()
        close = await agent.tunnel.control()
        records = agent.tunnel.secure["c1"]
        received = []
        while not records.empty():
            message = device.channel.open(records.get_nowait())
            if message is not None:
                received.append(message)

        assert close == {
            "type": "secure_close",
            "connection_id": "c1",
            "code": 4025,
        }
        # Only the frames that were on their way before the limit: no replay.
        on_their_way = [FRAME_CHAT + b'{"n":1}', FRAME_CHAT + b'{"n":2}']
        assert received == on_their_way[: len(received)]


NEW_DEVICE_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
_DEVICES = "/api/secure/devices"
_REMOVE = "/api/secure/devices/remove"
_SETTINGS = "/api/secure/settings"
_DAY = 24 * 3600


def _add_order(device: _Device, platform: str = "android", name: str = "Pixel 9") -> dict:
    return {
        "device_key": device.key.public_key.hex(),
        "name": name,
        "platform": platform,
        "device_id": NEW_DEVICE_ID,
        "ordered_at": int(time.time()),
    }


class TestOrders:
    """PROTOCOL.md, "Secure channel device management". The orders exist only
    on the request channel: the relay cannot make a record of it, so only an
    enrolled device changes the list."""

    async def test_an_add_order_enrols_the_device_once_and_names_the_approving_device(
        self, agent
    ):
        approver = await agent.enrolled_device("c1")
        newcomer = agent.device("c2", device_id=NEW_DEVICE_ID)
        order = {**_add_order(newcomer), "device_id": NEW_DEVICE_ID.upper()}

        first = await approver.request(request_id="r1", method="POST", path=_DEVICES, body=order)
        # The same order again, as from the queue of another device.
        again = await approver.request(
            request_id="r2", method="POST", path=_DEVICES, body={**order, "name": "Renamed"}
        )

        assert first["status"] == 201
        record = first["body"]["device"]
        assert (record["device_key"], record["name"], record["platform"], record["device_id"]) == (
            newcomer.key.public_key.hex(), "Pixel 9", "android", NEW_DEVICE_ID,
        )
        assert (record["added_by"], record["approved_by"]) == (
            "approval", approver.key.public_key.hex(),
        )
        assert (again["status"], again["body"]) == (200, first["body"])
        assert len(DeviceList(agent.state.directory).all()) == 2
        assert await newcomer.open() == {"ok": True}

    @pytest.mark.usefixtures("compatible_mode")
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", _DEVICES), ("POST", _DEVICES), ("POST", _REMOVE), ("PUT", _SETTINGS),
            ("POST", UNINSTALL_PATH),
        ],
        ids=["list", "add", "remove", "settings", "uninstall"],
    )
    async def test_the_relay_cannot_send_an_order_on_the_plaintext_path(
        self, agent, method, path
    ):
        enrolled, stranger = agent.device("c1"), agent.device("c2")
        agent.enrol(enrolled)
        bodies = {
            _DEVICES: _add_order(stranger),
            _REMOVE: {"device_key": enrolled.key.public_key.hex()},
            _SETTINGS: {"refuse_browsers": True},
            UNINSTALL_PATH: {},
        }
        removals: list[str] = []

        async def remove_agent() -> None:
            removals.append("removed")

        agent.client.set_uninstall_callback(remove_agent)
        notice = {
            "type": "proxy_request",
            "request_id": "p1",
            "method": method,
            "path": path,
            "body": None if method == "GET" else bodies[path],
        }

        await agent.client._handle_control(json.dumps(notice).encode(), agent.tunnel)

        response = await agent.tunnel.control()
        assert (response["type"], response["request_id"], response["status"]) == (
            "proxy_response", "p1", 404,
        )
        assert response["body"] == {"detail": "Not Found"}
        assert DeviceList(agent.state.directory).keys() == {enrolled.key.public_key.hex()}
        assert agent.state.settings.refuse_browsers is False
        assert (removals, agent.client._leave_task) == ([], None)

    async def test_a_remove_order_by_device_id_removes_every_key_of_that_device_and_closes_it(
        self, agent
    ):
        approver = await agent.enrolled_device("c1")
        reinstalled = agent.device("c2", device_id=NEW_DEVICE_ID)
        old_key = KeyPair.generate().public_key.hex()
        for device_key in (old_key, reinstalled.key.public_key.hex()):
            agent.state.devices.enrol(
                device_key=device_key, name="iPhone", platform="ios", device_id=NEW_DEVICE_ID
            )
        assert await reinstalled.open() == {"ok": True}

        # The account's device list can show the relay device ID in upper case.
        removed = await approver.request(
            request_id="r1", method="POST", path=_REMOVE,
            body={"device_id": NEW_DEVICE_ID.upper(), "ordered_at": int(time.time())},
        )

        assert removed == {"request_id": "r1", "status": 200, "body": {"removed": 2}}
        assert await agent.tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c2",
            "code": 4022,
        }
        assert DeviceList(agent.state.directory).keys() == {approver.key.public_key.hex()}

    async def test_once_browsers_are_refused_no_browser_is_added_or_served(
        self, agent, mock_session_manager
    ):
        approver = await agent.enrolled_device("c1")
        browser = agent.device("c2")
        # The stored record decides: this browser's hello says android.
        agent.state.devices.enrol(
            device_key=browser.key.public_key.hex(), name="Chrome", platform="web",
            device_id=DEVICE_ID,
        )
        assert await browser.open() == {"ok": True}
        new_browser = agent.device("c3")

        changed = await approver.request(
            request_id="r1", method="PUT", path=_SETTINGS, body={"refuse_browsers": True}
        )
        added = await approver.request(
            request_id="r2", method="POST", path=_DEVICES,
            body=_add_order(new_browser, platform="web", name="Firefox"),
        )
        await browser.send(json.dumps(
            {"request_id": "r3", "method": "GET", "path": "/api/sessions"}
        ).encode())

        assert (changed["status"], changed["body"]) == (200, {"refuse_browsers": True, "strict_mode": True})
        assert (added["status"], added["body"]) == (403, {"detail": "browsers_refused"})
        assert await agent.tunnel.control() == {
            "type": "secure_close",
            "connection_id": "c2",
            "code": 4024,
        }
        assert agent.tunnel.secure["c2"].empty()
        mock_session_manager.list_sessions.assert_not_called()
        assert new_browser.key.public_key.hex() not in DeviceList(agent.state.directory).keys()

    @pytest.mark.parametrize(
        ("removal", "on_the_list"),
        [("device_key", False), ("device_id", False), ("device_key", True), ("device_id", True)],
        ids=["key that matched nothing", "device id that matched nothing", "key", "device id"],
    )
    async def test_an_add_order_given_before_a_removal_of_the_device_enrols_nothing(
        self, agent, removal, on_the_list
    ):
        # The queue race: an add order waits in the queue of one device while
        # another device removes the new one, maybe before it was even added.
        approver = await agent.enrolled_device("c1")
        newcomer = agent.device("c2", device_id=NEW_DEVICE_ID)
        if on_the_list:
            agent.state.devices.enrol(
                device_key=newcomer.key.public_key.hex(), name="Pixel 9",
                platform="android", device_id=NEW_DEVICE_ID,
            )
        removed_at = int(time.time()) - 60
        named = newcomer.key.public_key.hex() if removal == "device_key" else NEW_DEVICE_ID

        removed = await approver.request(
            request_id="r1", method="POST", path=_REMOVE,
            body={removal: named, "ordered_at": removed_at},
        )
        late = [
            await approver.request(
                request_id=f"late-{ordered_at}", method="POST", path=_DEVICES,
                body={**_add_order(newcomer), "ordered_at": ordered_at},
            )
            for ordered_at in (removed_at, removed_at - 1)
        ]
        refused = await newcomer.open()
        # The user approves the device again after the removal.
        again = await approver.request(
            request_id="r2", method="POST", path=_DEVICES,
            body={**_add_order(newcomer), "ordered_at": removed_at + 1},
        )

        assert (removed["status"], removed["body"]) == (200, {"removed": int(on_the_list)})
        assert [(r["status"], r["body"]) for r in late] == [
            (409, {"detail": "device_removed_later"}),
        ] * 2
        assert refused == {"ok": False, "error": "device_not_enrolled"}
        assert again["status"] == 201
        returned = agent.device("c3", key=newcomer.key, device_id=NEW_DEVICE_ID)
        assert await returned.open() == {"ok": True}

    @pytest.mark.parametrize(
        ("age_seconds", "status"),
        [
            (30 * _DAY + 3600, 409),
            (30 * _DAY - 3600, 201),
            (-(_DAY + 3600), 409),
            (-(_DAY - 3600), 201),
        ],
        ids=["over 30 days old", "under 30 days old", "over a day ahead", "under a day ahead"],
    )
    async def test_an_add_order_counts_only_inside_its_time_window(
        self, agent, age_seconds, status
    ):
        approver = await agent.enrolled_device("c1")
        newcomer = agent.device("c2", device_id=NEW_DEVICE_ID)

        added = await approver.request(
            request_id="r1", method="POST", path=_DEVICES,
            body={**_add_order(newcomer), "ordered_at": int(time.time()) - age_seconds},
        )

        assert added["status"] == status
        if status == 409:
            assert added["body"] == {"detail": "order_out_of_date"}
        enrolled = newcomer.key.public_key.hex() in DeviceList(agent.state.directory).keys()
        assert enrolled is (status == 201)

    async def test_a_browser_cannot_add_a_device_also_when_its_hello_says_phone(self, agent):
        browser = agent.device("c1")
        # The stored record decides: this browser's hello says android.
        agent.state.devices.enrol(
            device_key=browser.key.public_key.hex(), name="Chrome", platform="web",
            device_id=DEVICE_ID,
        )
        assert await browser.open() == {"ok": True}
        newcomer = agent.device("c2", device_id=NEW_DEVICE_ID)

        added = await browser.request(
            request_id="r1", method="POST", path=_DEVICES,
            body={**_add_order(newcomer), "ordered_at": int(time.time())},
        )

        assert (added["status"], added["body"]) == (403, {"detail": "browsers_cannot_approve"})
        assert DeviceList(agent.state.directory).keys() == {browser.key.public_key.hex()}

    @pytest.mark.parametrize(
        ("fault", "status"),
        [
            (SecureStoreError("devices.json is damaged"), 503),
            (OSError(errno.ENOSPC, "No space left on device"), 500),
        ],
        ids=["store error", "disk full"],
    )
    async def test_an_order_that_failed_runs_again_with_the_same_request_id(
        self, agent, monkeypatch, fault, status
    ):
        # A device keeps a failed order in its queue and sends it again with
        # the same ID. "duplicate" would make it drop an order that never ran.
        approver = await agent.enrolled_device("c1")
        newcomer = agent.device("c2", device_id=NEW_DEVICE_ID)
        order = {**_add_order(newcomer), "ordered_at": int(time.time())}
        approve, faults = DeviceList.approve, [fault]

        def approve_after_one_fault(devices, **kwargs):
            if faults:
                raise faults.pop()
            return approve(devices, **kwargs)

        monkeypatch.setattr(DeviceList, "approve", approve_after_one_fault)

        failed, ran, repeat = [
            await approver.request(request_id="r1", method="POST", path=_DEVICES, body=order)
            for _ in range(3)
        ]

        assert failed["status"] == status
        assert ran["status"] == 201
        # An order that ran keeps its ID: the repeat learns that it ran.
        assert (repeat["status"], repeat["body"]) == (409, {"detail": "duplicate_request"})
        assert newcomer.key.public_key.hex() in DeviceList(agent.state.directory).keys()


class TestApprovalTicket:
    """PROTOCOL.md, "Secure channel approval ticket"."""

    async def test_a_device_that_enrols_with_a_ticket_is_audited_under_the_approving_device(
        self, agent, monkeypatch
    ):
        # The new device presents the ticket, but the user approved it on
        # another device: the audit line must name that one, as for an add order.
        audited: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            secure_handlers, "audit_event",
            lambda action, **fields: audited.append((action, fields)),
        )
        approver = agent.device("c1")
        agent.enrol(approver)
        newcomer = agent.device("c2", device_id=NEW_DEVICE_ID)
        ticket = make_ticket(
            approver_key=approver.key,
            agent_public_key=agent.state.agent_key.public_key,
            agent_id=agent.client._config.agent_id,
            device_key=newcomer.key.public_key,
            platform="android",
            device_id=NEW_DEVICE_ID,
            ordered_at=int(time.time()),
        )

        opened = await newcomer.open(approval_ticket=ticket)

        assert opened == {"ok": True}
        assert audited == [
            (
                "secure_channel.device_enrolled",
                {
                    "actor": f"device:{approver.key.public_key.hex()[:16]}",
                    "target": "Pixel 8",
                    "platform": "android",
                    "added_by": "approval",
                    "device": f"device:{newcomer.key.public_key.hex()[:16]}",
                },
            )
        ]
