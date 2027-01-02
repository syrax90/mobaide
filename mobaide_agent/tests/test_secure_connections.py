"""The agent side of secure channel connections: who gets an open connection,
which close code ends one, and the limits that keep a hostile relay from
holding the agent's memory."""
from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from types import SimpleNamespace

import pytest

from mobaide.secure_channel import connections as connections_module
from mobaide.secure_channel import store as store_module
from mobaide.secure_channel.approval_ticket import make_ticket
from mobaide.secure_channel.channel import (
    MAX_RECORD_LEN,
    DeviceHandshake,
    DeviceHello,
    Purpose,
    build_prologue,
)
from mobaide.secure_channel.connections import (
    ConnectionClosed,
    SecureConnection,
    SecureConnections,
    Timings,
)
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.store import (
    DEVICES_FILE,
    DeviceList,
    SecureSettings,
    consume_pairing_secret,
    new_pairing_secret,
    replace_agent_key,
)
from tests.secure_channel_vectors import FIXTURE_DIR, NEW_DEVICE, OTHER_DEVICE

AGENT_ID = "agent-0123456789abcdef"
DEVICE_ID = "0F8FAD5B-D9CB-469F-A165-70867728950E"
NEW_DEVICE_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
_PURPOSE_NAMES = {purpose: name for name, purpose in connections_module.PURPOSE_NAMES.items()}
_WAIT = 5.0


class _Handler:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stopped = asyncio.Event()
        self.messages: asyncio.Queue[bytes] = asyncio.Queue()
        self.hold: asyncio.Event | None = None

    async def start(self) -> None:
        self.started.set()

    async def on_message(self, message: bytes) -> None:
        if self.hold is not None:
            await self.hold.wait()
        self.messages.put_nowait(message)

    async def stop(self) -> None:
        self.stopped.set()


class _Agent:
    """One ``SecureConnections`` with a fake relay tunnel under it."""

    def __init__(
        self,
        directory,
        timings: Timings | None = None,
        *,
        agent_id: str = AGENT_ID,
        agent_key: KeyPair | None = None,
    ) -> None:
        self.directory = directory
        self.agent_id = agent_id
        self.agent_key = agent_key or KeyPair.generate()
        self.devices = DeviceList(directory)
        self.frames: dict[str, asyncio.Queue[bytes]] = defaultdict(asyncio.Queue)
        self.closes: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
        self.handlers: dict[str, _Handler] = {}
        self.opened: dict[str, SecureConnection] = {}
        self.enrolled: list = []
        self.refuse_open = False
        # Set: the tunnel takes no frame, like a socket whose peer reads nothing.
        self.tunnel_stuck = False
        self.now = 0.0
        self.wall = 1_700_000_000.0
        self.connections = SecureConnections(
            agent_id=lambda: self.agent_id,
            agent_key=self.agent_key,
            devices=self.devices,
            directory=directory,
            send_frame=self._send_frame,
            request_close=self._request_close,
            open_handler=self._open_handler,
            on_enrolled=self.enrolled.append,
            timings=timings,
            clock=lambda: self.now,
            wall_clock=lambda: self.wall,
        )

    async def _send_frame(self, connection_id: str, data: bytes) -> None:
        if self.tunnel_stuck:
            await asyncio.Event().wait()
        self.frames[connection_id].put_nowait(data)

    async def _request_close(self, connection_id: str, code: int) -> None:
        self.closes.put_nowait((connection_id, code))

    async def _open_handler(self, conn: SecureConnection):
        if self.refuse_open:
            return None
        self.opened[conn.connection_id] = conn
        handler = self.handlers[conn.connection_id] = _Handler()
        return handler

    async def frame(self, connection_id: str) -> bytes:
        return await asyncio.wait_for(self.frames[connection_id].get(), _WAIT)

    async def close_request(self) -> tuple[str, int]:
        return await asyncio.wait_for(self.closes.get(), _WAIT)

    def enrol(self, key: KeyPair, platform: str = "android") -> None:
        self.devices.enrol(
            device_key=key.public_key.hex(),
            name="Pixel 8",
            platform=platform,
            device_id=DEVICE_ID.lower(),
        )


class _Device:
    """A device behind the relay, with its own key."""

    def __init__(
        self,
        agent: _Agent,
        connection_id: str,
        purpose: Purpose = Purpose.REQUESTS,
        session_id: str = "",
        key: KeyPair | None = None,
        platform: str = "android",
    ) -> None:
        self.agent = agent
        self.connection_id = connection_id
        self.purpose = purpose
        self.session_id = session_id
        self.key = key or KeyPair.generate()
        self.platform = platform
        self.channel = None
        self.sent_bytes = 0
        self.taken: list[bytes] = []
        self._received_since_confirm = 0

    def notice(self, **changes) -> dict:
        notice = {
            "type": "secure_open",
            "connection_id": self.connection_id,
            "purpose": _PURPOSE_NAMES[self.purpose],
        }
        if self.session_id:
            notice["session_id"] = self.session_id
        notice.update(changes)
        return notice

    def message_1(self) -> tuple[DeviceHandshake, bytes]:
        handshake = DeviceHandshake(
            device_key=self.key,
            agent_public_key=self.agent.agent_key.public_key,
            prologue=build_prologue(self.purpose, self.agent.agent_id, self.session_id),
        )
        return handshake, handshake.start(DeviceHello(name="Pixel 8", platform=self.platform))

    async def handshake(self, **notice_changes) -> None:
        self.agent.connections.handle_open(self.notice(**notice_changes))
        handshake, message_1 = self.message_1()
        self.agent.connections.handle_frame(self.connection_id, message_1)
        self.channel = handshake.finish(await self.agent.frame(self.connection_id))

    def send(self, message: bytes) -> None:
        for record in self.channel.seal(message):
            self.sent_bytes += len(record)
            self.agent.connections.handle_frame(self.connection_id, record)

    def confirm(self) -> None:
        """Send a ping: it confirms every record that this device opened."""
        self._received_since_confirm = 0
        self.agent.connections.handle_frame(self.connection_id, self.channel.ping())

    async def receive(self) -> bytes:
        """The next message. Confirms at the confirm step, as a device must."""
        step = self.agent.connections.timings.ack_step_bytes
        while True:
            record = await self.agent.frame(self.connection_id)
            message = self.channel.open(record)
            self._received_since_confirm += len(record)
            if self._received_since_confirm >= step:
                self.confirm()
            if message is not None:
                return message

    def take(self) -> list[int]:
        """Open every record that is on the wire now, and confirm nothing.

        Returns the size of each record. Complete messages go to ``taken``.
        """
        frames = self.agent.frames[self.connection_id]
        sizes: list[int] = []
        while not frames.empty():
            record = frames.get_nowait()
            message = self.channel.open(record)
            if message is not None:
                self.taken.append(message)
            sizes.append(len(record))
        return sizes

    async def open(self, **request) -> dict:
        self.send(json.dumps({"device_id": DEVICE_ID, **request}).encode())
        return json.loads(await self.receive())

    async def connect(self) -> _Handler:
        await self.handshake()
        assert await self.open() == {"ok": True}
        handler = self.agent.handlers[self.connection_id]
        await asyncio.wait_for(handler.started.wait(), _WAIT)
        return handler


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.fixture
async def agent(tmp_path):
    made: list[_Agent] = []

    def make(timings: Timings | None = None, **identity) -> _Agent:
        made.append(_Agent(tmp_path, timings, **identity))
        return made[-1]

    yield make
    for one in made:
        one.connections.close_all()
    await _settle()


class TestOpenRequest:
    async def test_an_enrolled_device_gets_an_open_connection_in_both_directions(
        self, agent
    ):
        agent = agent()
        device = _Device(agent, "c1", Purpose.SESSION_IO, "s-1")
        agent.enrol(device.key)

        handler = await device.connect()
        conn = agent.opened["c1"]
        device.send(b"from the device")
        large = bytes(range(256)) * 1024
        await asyncio.gather(conn.send(large), conn.send(b"small"), conn.send(large))

        assert await asyncio.wait_for(handler.messages.get(), _WAIT) == b"from the device"
        assert [await device.receive() for _ in range(3)] == [large, b"small", large]
        assert (conn.device_key, conn.device_id, conn.session_id) == (
            device.key.public_key.hex(), DEVICE_ID.lower(), "s-1",
        )
        assert agent.closes.empty()

    async def test_a_device_that_is_not_on_the_list_is_refused_with_4022(self, agent):
        agent = agent()
        device = _Device(agent, "c1")

        await device.handshake()

        assert await device.open() == {"ok": False, "error": "device_not_enrolled"}
        assert await agent.close_request() == ("c1", 4022)
        assert agent.handlers == {}
        assert agent.devices.all() == []

    async def test_a_device_of_a_replaced_key_is_refused_with_4020_not_4022(
        self, agent
    ):
        # ``key replace`` empties the list too, and the running agent keeps
        # going. Its devices must learn "key changed", whether their handshake
        # came before the new key or after it.
        agent = agent()
        before, after = _Device(agent, "c1"), _Device(agent, "c2")
        agent.enrol(before.key)
        await before.handshake()

        replace_agent_key(agent.directory)
        agent.connections.handle_open(after.notice())
        agent.connections.handle_frame("c2", after.message_1()[1])

        assert await before.open() == {"ok": False, "error": "open_refused"}
        assert {await agent.close_request(), await agent.close_request()} == {
            ("c1", 4020),
            ("c2", 4020),
        }
        assert agent.frames["c2"].empty()
        assert agent.handlers == {}

    async def test_a_key_replaced_before_the_agent_reached_the_relay_is_used_at_once(
        self, agent, tmp_path
    ):
        # The agent loads its key at startup and builds its connections only
        # once it reaches the relay. A ``key replace`` in between must count.
        new_key = replace_agent_key(tmp_path)
        agent = agent()
        old = _Device(agent, "c1")

        agent.connections.handle_open(old.notice())
        agent.connections.handle_frame("c1", old.message_1()[1])

        assert await agent.close_request() == ("c1", 4020)
        assert agent.frames["c1"].empty()
        agent.agent_key = new_key
        paired_again = _Device(agent, "c2")
        agent.enrol(paired_again.key)
        await paired_again.connect()
        assert agent.opened["c2"].closed is False

    async def test_a_pairing_secret_enrols_one_device_once(self, agent):
        agent = agent()
        secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
        first, second = _Device(agent, "c1"), _Device(agent, "c2")

        await first.handshake()
        assert await first.open(pairing_secret=secret) == {"ok": True}
        await second.handshake()
        assert await second.open(pairing_secret=secret) == {
            "ok": False,
            "error": "pairing_refused",
        }

        assert await agent.close_request() == ("c2", 4023)
        (record,) = DeviceList(agent.directory).all()
        assert (record.device_key, record.name, record.platform, record.device_id) == (
            first.key.public_key.hex(), "Pixel 8", "android", DEVICE_ID.lower(),
        )
        assert agent.enrolled == [record]
        assert list(agent.handlers) == ["c1"]

    async def test_a_pairing_secret_is_refused_outside_the_request_channel(
        self, agent
    ):
        agent = agent()
        secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
        device = _Device(agent, "c1", Purpose.EVENTS)

        await device.handshake()

        assert await device.open(pairing_secret=secret) == {
            "ok": False,
            "error": "pairing_refused",
        }
        assert await agent.close_request() == ("c1", 4023)
        assert agent.devices.all() == []
        assert consume_pairing_secret(agent.directory, secret) is True

    async def test_a_wrong_pairing_secret_enrols_nothing(self, agent):
        agent = agent()
        new_pairing_secret(agent.directory, expires_at_unix=2**40)
        device = _Device(agent, "c1")

        await device.handshake()

        assert (await device.open(pairing_secret="b2" * 32))["ok"] is False
        assert await agent.close_request() == ("c1", 4023)
        assert agent.devices.all() == []
        assert agent.enrolled == []

    @pytest.mark.parametrize(
        "notice_changes",
        [
            {"purpose": "events", "session_id": ""},
            {"purpose": "session_io", "session_id": "s-2"},
        ],
        ids=["another purpose", "another session"],
    )
    async def test_a_relay_that_lies_about_the_purpose_breaks_the_handshake(
        self, agent, notice_changes
    ):
        agent = agent()
        device = _Device(agent, "c1", Purpose.SESSION_IO, "s-1")
        agent.enrol(device.key)

        agent.connections.handle_open(device.notice(**notice_changes))
        agent.connections.handle_frame("c1", device.message_1()[1])

        assert await agent.close_request() == ("c1", 4020)
        assert agent.frames["c1"].empty()
        assert agent.handlers == {}

    @pytest.mark.parametrize(
        "request_json",
        ['{}', '{"device_id": "not-a-uuid"}', '{"device_id": 5}'],
        ids=["no device id", "not a uuid", "not text"],
    )
    async def test_an_open_request_without_a_device_id_is_refused_with_4024(
        self, agent, request_json
    ):
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)

        await device.handshake()
        device.send(request_json.encode())

        assert json.loads(await device.receive()) == {
            "ok": False,
            "error": "open_refused",
        }
        assert await agent.close_request() == ("c1", 4024)
        assert agent.handlers == {}

    async def test_an_unreadable_device_list_accepts_no_device(self, agent):
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        (agent.directory / DEVICES_FILE).write_text("{not json", encoding="utf-8")

        await device.handshake()

        assert await device.open() == {"ok": False, "error": "open_refused"}
        assert await agent.close_request() == ("c1", 4024)
        assert agent.handlers == {}

    async def test_a_purpose_that_the_agent_cannot_serve_is_refused_with_4024(
        self, agent
    ):
        agent = agent()
        agent.refuse_open = True
        device = _Device(agent, "c1")
        agent.enrol(device.key)

        await device.handshake()

        assert await device.open() == {"ok": False, "error": "open_refused"}
        assert await agent.close_request() == ("c1", 4024)

    @pytest.mark.parametrize("first_message", [b"[1, 2]", b"\xff\xfe"])
    async def test_an_open_request_that_is_not_a_json_object_closes_with_4021(
        self, agent, first_message
    ):
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)

        await device.handshake()
        device.send(first_message)

        assert await agent.close_request() == ("c1", 4021)
        assert agent.handlers == {}


class TestTimeLimits:
    async def test_no_first_message_closes_with_4020(self, agent):
        agent = agent(Timings(handshake_timeout=0.01))

        agent.connections.handle_open(_Device(agent, "c1").notice())

        assert await agent.close_request() == ("c1", 4020)

    async def test_a_second_message_that_the_tunnel_does_not_take_in_time_closes_with_4020(
        self, agent
    ):
        agent = agent(Timings(handshake_timeout=0.01))
        agent.tunnel_stuck = True
        device = _Device(agent, "c1")
        agent.connections.handle_open(device.notice())

        agent.connections.handle_frame("c1", device.message_1()[1])

        assert await agent.close_request() == ("c1", 4020)

    async def test_a_replayed_first_message_with_no_open_request_closes_with_4027(
        self, agent
    ):
        agent = agent(Timings(open_timeout=0.01))
        device = _Device(agent, "c1")
        agent.enrol(device.key)

        await device.handshake()

        assert await agent.close_request() == ("c1", 4027)
        assert agent.handlers == {}

    @pytest.mark.parametrize(
        "slept", [60.0, 12.0], ids=["a long sleep", "a short sleep, longer than the limit"]
    )
    async def test_an_open_request_that_waited_over_a_sleep_of_the_computer_has_no_effect(
        self, agent, slept
    ):
        agent = agent()
        secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
        device = _Device(agent, "c1")
        await device.handshake()
        await _settle()

        # The monotonic clock stood still.
        agent.wall += slept
        device.send(json.dumps({"device_id": DEVICE_ID, "pairing_secret": secret}).encode())

        assert await agent.close_request() == ("c1", 4027)
        assert agent.devices.all() == []
        assert agent.handlers == {}
        assert agent.frames["c1"].empty()
        assert consume_pairing_secret(agent.directory, secret) is True

    async def test_a_record_that_stays_unconfirmed_closes_with_4027(self, agent):
        agent = agent(Timings(tick=0.01))
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()

        agent.now, agent.wall = 91.0, agent.wall + 91.0

        assert await agent.close_request() == ("c1", 4027)
        assert handler.stopped.is_set()

    async def test_a_computer_that_slept_closes_its_connections_with_4027(self, agent):
        agent = agent(Timings(tick=0.01))
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()

        agent.wall += 60.0

        assert await agent.close_request() == ("c1", 4027)
        assert handler.stopped.is_set()

    @pytest.mark.parametrize(
        ("mono_step", "wall_step"),
        [(0.0, 60.0), (91.0, 91.0)],
        ids=["computer-slept", "late-ping-past-the-limit"],
    )
    async def test_records_that_arrive_after_the_limit_have_no_effect(
        self, agent, mono_step, wall_step
    ):
        # The default 5 s tick does not come round here: only the check
        # before each record can close the connection.
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()

        agent.now, agent.wall = agent.now + mono_step, agent.wall + wall_step
        device.confirm()
        device.send(b"held back by the relay")

        assert await agent.close_request() == ("c1", 4027)
        assert handler.messages.empty()

    async def test_a_record_that_arrives_between_the_look_of_the_timer_and_the_close_has_no_effect(
        self, agent
    ):
        agent = agent(Timings(tick=0.01))
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()

        def the_timer_looks() -> float:
            # The reader wakes for this record before the close runs, and its
            # own look at the clocks shows no new sleep.
            agent.connections.wall_clock = lambda: agent.wall
            device.send(b"held back by the relay")
            return agent.wall

        agent.wall += 60.0
        agent.connections.wall_clock = the_timer_looks

        assert await agent.close_request() == ("c1", 4027)
        assert handler.messages.empty()

    async def test_short_sleeps_add_up_to_the_limit_of_an_unconfirmed_record(self, agent):
        # The default 5 s tick does not come round here: each record makes the
        # connection look at the clocks. The monotonic clock stands still.
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()

        for _ in range(4):
            agent.wall += 20.0
            device.send(b"in time")
            assert await asyncio.wait_for(handler.messages.get(), _WAIT) == b"in time"
        agent.wall += 20.0
        device.send(b"too late")

        assert await agent.close_request() == ("c1", 4027)
        assert handler.messages.empty()

    async def test_clocks_that_move_in_coarse_steps_do_not_count_as_a_sleep(self, agent):
        # Both clocks move by 16 ms, each at its own moment. The timer looks at
        # them in each pass of the event loop.
        agent = agent(Timings(tick=0))
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()
        started = agent.wall

        for passes in range(10_000):
            agent.now = passes // 2 * 0.016
            agent.wall = started + (passes + 1) // 2 * 0.016
            await asyncio.sleep(0)

        # 80 seconds of the 90 for a record that is not confirmed.
        device.send(b"in time")
        assert await asyncio.wait_for(handler.messages.get(), _WAIT) == b"in time"
        assert agent.closes.empty()
        agent.now, agent.wall = agent.now + 11.0, agent.wall + 11.0
        assert await agent.close_request() == ("c1", 4027)

    async def test_a_device_that_confirms_its_records_stays_open(self, agent):
        agent = agent(Timings(tick=0.01))
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        await device.connect()

        agent.now, agent.wall = 31.0, agent.wall + 31.0
        assert device.channel.open(await agent.frame("c1")) is None
        agent.connections.handle_frame("c1", device.channel.ping())
        await _settle()
        agent.now, agent.wall = 95.0, agent.wall + 64.0

        assert device.channel.open(await agent.frame("c1")) is None
        assert agent.closes.empty()
        assert agent.opened["c1"].closed is False


_WINDOW = 400


async def _connect_with_nothing_unconfirmed(
    agent: _Agent,
) -> tuple[_Device, SecureConnection]:
    device = _Device(agent, "c1")
    agent.enrol(device.key)
    await device.connect()
    device.confirm()
    await _settle()
    return device, agent.opened["c1"]


async def _confirm_and_take_until(device: _Device, count: int) -> None:
    """Confirm, then take what the writer sends, until ``count`` messages arrived."""
    while len(device.taken) < count:
        device.confirm()
        await _settle()
        assert device.take(), "the writer did not go on after a confirmation"


class TestFlowControl:
    """PROTOCOL.md, "Secure channel flow control". The agent holds message
    records back while the unconfirmed records total the window, so a replay
    on a slow link does not run into the 90-second limit after each reconnect.
    Pings are never held back: they carry the confirmations of the other
    direction, and the device would close without them."""

    async def test_the_writer_stops_at_the_window_until_the_device_confirms(
        self, agent
    ):
        agent = agent(Timings(window_bytes=_WINDOW))
        device, conn = await _connect_with_nothing_unconfirmed(agent)
        messages = [bytes([number]) * 100 for number in range(12)]

        for message in messages:
            await conn.send(message)
        await _settle()
        sizes = device.take()

        assert sum(sizes) >= _WINDOW > sum(sizes[:-1])
        await _confirm_and_take_until(device, len(messages))
        assert device.taken == messages
        assert agent.closes.empty()

    @pytest.mark.parametrize(
        "messages",
        [
            [bytes([number]) * 40_000 for number in range(4)],
            [bytes(range(256)) * 600],
        ],
        ids=["between two messages", "between two fragments of one message"],
    )
    async def test_a_ping_still_goes_out_while_the_writer_waits(
        self, agent, messages
    ):
        """The ping takes the next record counter, also in the middle of a
        long message: the device must be able to open every record."""
        agent = agent(Timings(window_bytes=MAX_RECORD_LEN, tick=0.01))
        device, conn = await _connect_with_nothing_unconfirmed(agent)
        for message in messages:
            await conn.send(message)
        await _settle()
        device.take()
        assert device.taken != messages

        agent.now, agent.wall = 31.0, agent.wall + 31.0
        ping = await agent.frame("c1")

        assert device.channel.open(ping) is None
        assert device.channel.records_acked == device.channel.records_sent
        await _settle()
        assert agent.frames["c1"].empty()
        await _confirm_and_take_until(device, len(messages))
        assert device.taken == messages
        assert agent.closes.empty()

    async def test_the_agent_confirms_at_once_when_a_step_of_bytes_arrived(
        self, agent
    ):
        step = 1_000
        agent = agent(Timings(ack_step_bytes=step))
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        await device.connect()

        for _ in range(3):
            device.send(bytes(200))
        await _settle()
        assert device.sent_bytes < step
        assert agent.frames["c1"].empty()

        device.send(bytes(400))
        assert device.sent_bytes >= step
        assert device.channel.open(await agent.frame("c1")) is None
        assert device.channel.records_acked == device.channel.records_sent

        device.send(bytes(200))
        await _settle()
        assert agent.frames["c1"].empty()

    async def test_a_device_that_never_confirms_is_closed_with_4027(self, agent):
        agent = agent(Timings(window_bytes=_WINDOW, tick=0.01))
        device, conn = await _connect_with_nothing_unconfirmed(agent)
        handler = agent.handlers["c1"]
        for number in range(12):
            await conn.send(bytes([number]) * 100)
        await _settle()
        on_the_wire = len(device.take())

        agent.now, agent.wall = 91.0, agent.wall + 91.0

        assert await agent.close_request() == ("c1", 4027)
        assert handler.stopped.is_set()
        await _settle()
        assert 0 < on_the_wire < 12
        assert agent.frames["c1"].empty()
        with pytest.raises(ConnectionClosed):
            await conn.send(b"too late")

    async def test_the_limit_of_a_held_record_starts_when_it_goes_on_the_wire(
        self, agent
    ):
        agent = agent(Timings(window_bytes=_WINDOW, tick=0.01))
        device, conn = await _connect_with_nothing_unconfirmed(agent)
        messages = [bytes([number]) * 100 for number in range(8)]
        for message in messages:
            await conn.send(message)
        await _settle()
        device.take()
        assert len(device.taken) < len(messages)

        agent.now, agent.wall = 60.0, agent.wall + 60.0
        assert device.channel.open(await agent.frame("c1")) is None
        await _confirm_and_take_until(device, len(messages))
        agent.now, agent.wall = 100.0, agent.wall + 40.0

        assert device.channel.open(await agent.frame("c1")) is None
        assert agent.closes.empty()
        agent.now, agent.wall = 151.0, agent.wall + 51.0
        assert await agent.close_request() == ("c1", 4027)


class TestLimits:
    @pytest.mark.parametrize("limit", ["MAX_PENDING_CONNECTIONS", "MAX_CONNECTIONS"])
    async def test_connections_over_the_limit_are_refused_with_4024(
        self, agent, monkeypatch, limit
    ):
        monkeypatch.setattr(connections_module, limit, 2)
        agent = agent()

        for connection_id in ("c1", "c2", "c3"):
            agent.connections.handle_open(_Device(agent, connection_id).notice())

        assert await agent.close_request() == ("c3", 4024)
        assert agent.closes.empty()

    @pytest.mark.parametrize(
        "notice",
        [
            {"connection_id": "c1", "purpose": "terminal"},
            {"connection_id": "c1", "purpose": "session_io"},
            {"connection_id": "c1", "purpose": "events", "session_id": "s-1"},
            {"connection_id": "c1", "purpose": "session_io", "session_id": "s" * 256},
        ],
        ids=[
            "unknown purpose",
            "session without an id",
            "session id on another purpose",
            "session id too long",
        ],
    )
    async def test_an_open_notice_with_a_wrong_shape_is_refused_with_4024(
        self, agent, notice
    ):
        agent = agent()

        agent.connections.handle_open({"type": "secure_open", **notice})

        assert await agent.close_request() == ("c1", 4024)

    async def test_a_second_open_notice_for_a_connection_changes_nothing(self, agent):
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        await device.connect()

        agent.connections.handle_open(device.notice(purpose="events"))
        device.send(b"still the first connection")

        handler = agent.handlers["c1"]
        assert await asyncio.wait_for(handler.messages.get(), _WAIT) == (
            b"still the first connection"
        )
        assert agent.closes.empty()

    async def test_a_frame_for_an_unknown_connection_asks_once_for_a_reconnect(
        self, agent
    ):
        agent = agent()

        for _ in range(3):
            agent.connections.handle_frame("of-an-earlier-tunnel", b"record")
        await _settle()

        assert await agent.close_request() == ("of-an-earlier-tunnel", 4012)
        assert agent.closes.empty()

    async def test_a_full_inbox_closes_with_4025_and_drops_no_record_in_silence(
        self, agent, monkeypatch
    ):
        monkeypatch.setattr(connections_module, "INBOX_MAX_FRAMES", 2)
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()
        handler.hold = asyncio.Event()

        device.send(b"held by the handler")
        await _settle()
        for _ in range(3):
            device.send(b"waits in the inbox")

        assert await agent.close_request() == ("c1", 4025)
        assert handler.stopped.is_set()

    async def test_a_connection_that_is_not_open_yet_keeps_16_waiting_frames(self, agent):
        agent = agent()
        within, over = _Device(agent, "c1"), _Device(agent, "c2")
        agent.enrol(within.key)
        agent.enrol(over.key)
        await within.handshake()
        await over.handshake()

        # A device can send messages directly after its open request.
        for device, messages in ((within, 15), (over, 16)):
            device.send(json.dumps({"device_id": DEVICE_ID}).encode())
            for number in range(messages):
                device.send(bytes([number]))

        assert await agent.close_request() == ("c2", 4025)
        await _settle()
        handler = agent.handlers["c1"]
        assert [handler.messages.get_nowait() for _ in range(15)] == [
            bytes([number]) for number in range(15)
        ]
        assert agent.closes.empty()

    @pytest.mark.parametrize(
        ("after_message_1", "code"),
        [(False, 4020), (True, 4021)],
        ids=["before message 1", "after message 1"],
    )
    async def test_a_frame_over_65535_bytes_ends_a_connection_that_is_not_open_at_once(
        self, agent, after_message_1, code
    ):
        agent = agent()
        agent.tunnel_stuck = True
        device = _Device(agent, "c1")
        agent.connections.handle_open(device.notice())
        if after_message_1:
            agent.connections.handle_frame("c1", device.message_1()[1])
            await _settle()

        # The connection waits for the tunnel, so it reads no frame now.
        agent.connections.handle_frame("c1", bytes(65_536))

        assert await agent.close_request() == ("c1", code)


class TestClose:
    async def test_a_record_that_does_not_decrypt_closes_with_4021(self, agent):
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()

        (record,) = device.channel.seal(b"changed on the way")
        agent.connections.handle_frame("c1", record[:-1] + bytes([record[-1] ^ 1]))

        assert await agent.close_request() == ("c1", 4021)
        assert handler.stopped.is_set()
        assert handler.messages.empty()

    async def test_a_close_notice_from_the_relay_ends_the_connection_without_an_answer(
        self, agent
    ):
        agent = agent()
        device = _Device(agent, "c1")
        agent.enrol(device.key)
        handler = await device.connect()
        conn = agent.opened["c1"]

        agent.connections.handle_close({"type": "secure_close", "connection_id": "c1"})
        await _settle()

        assert handler.stopped.is_set()
        assert agent.closes.empty()
        with pytest.raises(ConnectionClosed):
            await conn.send(b"too late")

    async def test_a_lost_tunnel_ends_every_connection(self, agent):
        agent = agent()
        handlers = []
        for connection_id in ("c1", "c2"):
            device = _Device(agent, connection_id)
            agent.enrol(device.key)
            handlers.append(await device.connect())

        agent.connections.close_all()
        await _settle()

        assert all(handler.stopped.is_set() for handler in handlers)
        assert agent.closes.empty()

    async def test_a_device_removed_at_the_computer_loses_its_open_connections(
        self, agent
    ):
        agent = agent(Timings(device_watch_interval=0.01))
        removed, kept = _Device(agent, "c1"), _Device(agent, "c2")
        agent.enrol(removed.key)
        agent.enrol(kept.key)
        removed_handler = await removed.connect()
        await kept.connect()

        DeviceList(agent.directory).remove(removed.key.public_key.hex())

        assert await agent.close_request() == ("c1", 4022)
        assert removed_handler.stopped.is_set()
        assert agent.opened["c1"].is_enrolled() is False
        assert agent.opened["c2"].is_enrolled() is True
        assert agent.opened["c2"].closed is False

    async def test_a_key_replaced_at_the_computer_closes_its_connections_with_4020(
        self, agent
    ):
        agent = agent(Timings(device_watch_interval=0.01))
        old = _Device(agent, "c1")
        agent.enrol(old.key)
        old_handler = await old.connect()

        new_key = replace_agent_key(agent.directory)

        assert await agent.close_request() == ("c1", 4020)
        assert old_handler.stopped.is_set()
        # Paired again: the device pins the new key, and the agent that kept
        # running serves it.
        agent.agent_key = new_key
        again = _Device(agent, "c2")
        agent.enrol(again.key)
        await again.connect()
        assert agent.opened["c2"].closed is False


class TestBrowserSetting:
    """PROTOCOL.md, "Secure channel browser setting"."""

    async def test_a_browser_pairing_secret_is_refused_and_stays_unused_while_browsers_are_refused(
        self, agent
    ):
        agent = agent()
        SecureSettings(agent.directory).set_refuse_browsers(True)
        secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
        browser = _Device(agent, "c1", platform="web")

        await browser.handshake()

        assert await browser.open(pairing_secret=secret) == {
            "ok": False,
            "error": "browsers_refused",
        }
        assert await agent.close_request() == ("c1", 4024)
        assert agent.devices.all() == []
        assert agent.enrolled == []
        # Once browsers are allowed, the user scans the same code again.
        assert consume_pairing_secret(agent.directory, secret) is True

    async def test_the_stored_platform_decides_and_not_the_hello(self, agent):
        agent = agent()
        SecureSettings(agent.directory).set_refuse_browsers(True)
        browser = _Device(agent, "c1", platform="android")
        phone = _Device(agent, "c2", platform="web")
        agent.enrol(browser.key, platform="web")
        agent.enrol(phone.key, platform="android")

        await browser.handshake()
        await phone.handshake()

        assert await browser.open() == {"ok": False, "error": "browsers_refused"}
        assert await agent.close_request() == ("c1", 4024)
        assert await phone.open() == {"ok": True}
        assert agent.handlers.keys() == {"c2"}

    async def test_a_browser_that_pairs_again_with_a_phone_hello_stays_a_browser(self, agent):
        agent = agent()
        key = KeyPair.generate()
        agent.enrol(key, platform="web")
        secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
        paired_again = _Device(agent, "c1", key=key, platform="android")

        await paired_again.handshake()
        assert await paired_again.open(pairing_secret=secret) == {"ok": True}
        (record,) = DeviceList(agent.directory).all()
        SecureSettings(agent.directory).set_refuse_browsers(True)
        later = _Device(agent, "c2", key=key, platform="android")
        await later.handshake()

        assert record.platform == "web"
        assert await later.open() == {"ok": False, "error": "browsers_refused"}

    async def test_a_browser_that_pairs_again_while_browsers_are_refused_is_refused(
        self, agent
    ):
        # The device is on the list, so its record decides and not its hello.
        agent = agent()
        key = KeyPair.generate()
        agent.enrol(key, platform="web")
        SecureSettings(agent.directory).set_refuse_browsers(True)
        secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
        paired_again = _Device(agent, "c1", key=key, platform="android")

        await paired_again.handshake()

        assert await paired_again.open(pairing_secret=secret) == {
            "ok": False,
            "error": "browsers_refused",
        }
        assert await agent.close_request() == ("c1", 4024)
        assert agent.handlers == {}
        assert consume_pairing_secret(agent.directory, secret) is True


_TICKET_CASES = json.loads(
    (FIXTURE_DIR / "approval_ticket.json").read_text(encoding="utf-8")
)["agent_cases"]
_VECTOR_DEVICE_KEYS = {key.public_key.hex(): key for key in (NEW_DEVICE, OTHER_DEVICE)}
_REFUSAL_CLOSE_CODES = {"approval_refused": 4023, "browsers_refused": 4024, "open_refused": 4024}


def _ticket_cases(accepted: bool) -> list:
    cases = [case for case in _TICKET_CASES if case["expect"]["ok"] is accepted]
    assert cases, "a vector list with no cases would assert nothing"
    return [pytest.param(case, id=case["name"]) for case in cases]


async def _present_vector_ticket(make_agent, directory, monkeypatch, case: dict):
    """The agent of an ``agent_cases`` vector gets the open request of the
    vector, after a real handshake of the device key of the vector."""
    # The device list file drops removal records by their age, on its own clock.
    monkeypatch.setattr(
        store_module,
        "time",
        SimpleNamespace(time=lambda: case["now"], monotonic=time.monotonic, sleep=time.sleep),
    )
    devices = [
        {
            **device,
            "name": "Approver",
            "device_id": f"00000000-0000-4000-8000-00000000010{index}",
            "added_at": "2023-11-14T22:13:20Z",
        }
        for index, device in enumerate(case["devices"])
    ]
    (directory / DEVICES_FILE).write_text(
        json.dumps({"devices": devices, "removed": case["removals"]}), encoding="utf-8"
    )
    SecureSettings(directory).set_refuse_browsers(case["refuse_browsers"])
    agent = make_agent(
        agent_id=case["agent_id"],
        agent_key=KeyPair.from_private_key(bytes.fromhex(case["agent_private_hex"])),
    )
    agent.wall = float(case["now"])
    device = _Device(
        agent,
        "c1",
        key=_VECTOR_DEVICE_KEYS[case["device_key_hex"]],
        platform=case["hello_platform"],
    )
    await device.handshake()
    return agent, await device.open(**case["open_request"])


def _ticket_for(
    agent: _Agent, approver: KeyPair, device: _Device, *, ordered_at: int | None = None
) -> str:
    """What the approving device makes for ``device`` at this agent: now on
    the agent's clock, or at ``ordered_at`` on its own clock."""
    return make_ticket(
        approver_key=approver,
        agent_public_key=agent.agent_key.public_key,
        agent_id=agent.agent_id,
        device_key=device.key.public_key,
        platform=device.platform,
        device_id=NEW_DEVICE_ID,
        ordered_at=int(agent.wall) if ordered_at is None else ordered_at,
    )


class TestApprovalTicket:
    """PROTOCOL.md, "Secure channel approval ticket". The vectors are shared
    with Android, iOS and web, which make the tickets; only the agent opens
    them, so ``agent_cases`` runs only here."""

    @pytest.mark.parametrize("case", _ticket_cases(accepted=True))
    async def test_a_vector_ticket_that_passes_every_check_enrols_the_device(
        self, agent, tmp_path, monkeypatch, case
    ):
        agent, result = await _present_vector_ticket(agent, tmp_path, monkeypatch, case)

        assert result == case["expect"] == {"ok": True}
        (approver,) = case["devices"]
        record = DeviceList(tmp_path).get(case["device_key_hex"])
        assert (
            record.added_by, record.approved_by, record.platform, record.device_id, record.name,
        ) == (
            "approval", approver["device_key"], case["hello_platform"],
            case["open_request"]["device_id"], "Pixel 8",
        )
        assert [enrolled.device_key for enrolled in agent.enrolled] == [case["device_key_hex"]]
        await asyncio.wait_for(agent.handlers["c1"].started.wait(), _WAIT)
        assert agent.closes.empty()

    @pytest.mark.parametrize("case", _ticket_cases(accepted=False))
    async def test_a_vector_ticket_that_fails_a_check_gets_its_answer_and_enrols_nothing(
        self, agent, tmp_path, monkeypatch, case
    ):
        agent, result = await _present_vector_ticket(agent, tmp_path, monkeypatch, case)

        assert result == case["expect"]
        assert result["ok"] is False
        assert await agent.close_request() == ("c1", _REFUSAL_CLOSE_CODES[result["error"]])
        assert DeviceList(tmp_path).keys() == {d["device_key"] for d in case["devices"]}
        assert agent.enrolled == []
        assert agent.handlers == {}

    @pytest.mark.parametrize(
        ("approver_stays", "reason"),
        [(True, "device_removed_later"), (False, "approver_not_enrolled")],
        ids=["the approver is still on the list", "the approver was removed too"],
    )
    async def test_a_ticket_enrols_once_and_never_brings_a_removed_device_back(
        self, agent, approver_stays, reason
    ):
        agent = agent()
        agent.wall = time.time()
        approver = KeyPair.generate()
        agent.enrol(approver)
        first = _Device(agent, "c1", platform="ios")
        device_key = first.key.public_key.hex()
        request = {
            "device_id": NEW_DEVICE_ID,
            "approval_ticket": _ticket_for(agent, approver, first),
        }

        await first.handshake()
        enrolled = await first.open(**request)
        if not approver_stays:
            agent.devices.remove(approver.public_key.hex())
        # The device still holds its ticket. It is on the list now, so the
        # agent must not read the ticket, whatever became of the approver.
        again = _Device(agent, "c2", key=first.key, platform="ios")
        await again.handshake()
        listed = await again.open(**request)
        records = len(agent.devices.all())
        for connection_id in ("c1", "c2"):
            agent.connections.handle_close(
                {"type": "secure_close", "connection_id": connection_id}
            )
        agent.devices.remove(device_key)
        returned = _Device(agent, "c3", key=first.key, platform="ios")
        await returned.handshake()
        refused = await returned.open(**request)

        assert (enrolled, listed) == ({"ok": True}, {"ok": True})
        assert records == (2 if approver_stays else 1)
        assert [record.device_key for record in agent.enrolled] == [device_key]
        assert refused == {"ok": False, "error": "approval_refused", "reason": reason}
        assert await agent.close_request() == ("c3", 4023)
        assert device_key not in DeviceList(agent.directory).keys()

    @pytest.mark.parametrize(
        ("removal", "paired_again"),
        [
            ("at_the_computer", False),
            ("device_key", False),
            ("device_id", False),
            ("device_key", True),
        ],
        ids=[
            "command at the computer",
            "remove order for the key",
            "remove order for the device id",
            "remove order after the device paired again",
        ],
    )
    async def test_a_ticket_of_a_phone_with_a_clock_ahead_never_brings_a_removed_device_back(
        self, agent, removal, paired_again
    ):
        # The clock of the approving phone is ten minutes ahead of the
        # computer, so the removal happens "before" the ticket was made.
        agent = agent()
        agent.wall = time.time()
        now = int(agent.wall)
        approver = KeyPair.generate()
        agent.enrol(approver)
        first = _Device(agent, "c1", platform="ios")
        device_key = first.key.public_key.hex()
        request = {
            "device_id": NEW_DEVICE_ID,
            "approval_ticket": _ticket_for(agent, approver, first, ordered_at=now + 600),
        }

        await first.handshake()
        enrolled = await first.open(**request)
        agent.connections.handle_close({"type": "secure_close", "connection_id": "c1"})
        if paired_again:
            secret = new_pairing_secret(agent.directory, expires_at_unix=2**40).hex()
            pairing = _Device(agent, "c2", key=first.key, platform="ios")
            await pairing.handshake()
            assert await pairing.open(device_id=NEW_DEVICE_ID, pairing_secret=secret) == {
                "ok": True,
            }
            agent.connections.handle_close({"type": "secure_close", "connection_id": "c2"})
        # Another process removes: it knows the time of the approval only
        # from the file.
        other_process = DeviceList(agent.directory)
        if removal == "device_id":
            removed = other_process.remove_by_device_id(NEW_DEVICE_ID, ordered_at=now)
        else:
            removed = [
                other_process.remove(
                    device_key, ordered_at=now if removal == "device_key" else None
                )
            ]
        returned = _Device(agent, "c3", key=first.key, platform="ios")
        await returned.handshake()
        refused = await returned.open(**request)

        assert enrolled == {"ok": True}
        assert [record.device_key for record in removed] == [device_key]
        assert refused == {
            "ok": False,
            "error": "approval_refused",
            "reason": "device_removed_later",
        }
        assert await agent.close_request() == ("c3", 4023)
        assert DeviceList(agent.directory).keys() == {approver.public_key.hex()}

    async def test_a_full_list_of_removals_still_refuses_the_ticket_of_a_removed_device(
        self, agent, monkeypatch
    ):
        monkeypatch.setattr(store_module, "MAX_REMOVALS", 4)
        agent = agent()
        agent.wall = time.time()
        removed_at = int(agent.wall) - 60
        approver = KeyPair.generate()
        agent.enrol(approver)
        first = _Device(agent, "c1", platform="ios")
        device_key = first.key.public_key.hex()
        request = {
            "device_id": NEW_DEVICE_ID,
            "approval_ticket": _ticket_for(agent, approver, first, ordered_at=removed_at),
        }

        await first.handshake()
        enrolled = await first.open(**request)
        agent.connections.handle_close({"type": "secure_close", "connection_id": "c1"})
        agent.devices.remove(device_key, ordered_at=removed_at)
        # Any enrolled device can send remove orders for keys that it made
        # up. The list keeps only the newest records, so these push the
        # record of the removed device out.
        for _ in range(store_module.MAX_REMOVALS):
            agent.devices.remove(KeyPair.generate().public_key.hex(), ordered_at=removed_at)
        kept = json.loads((agent.directory / DEVICES_FILE).read_text(encoding="utf-8"))["removed"]
        returned = _Device(agent, "c2", key=first.key, platform="ios")
        await returned.handshake()
        refused = await returned.open(**request)
        # The user approves the device again, after every kept removal.
        approved_again = _Device(agent, "c3", key=first.key, platform="ios")
        await approved_again.handshake()
        new_request = {**request, "approval_ticket": _ticket_for(agent, approver, first)}

        assert enrolled == {"ok": True}
        assert len(kept) == store_module.MAX_REMOVALS
        assert device_key not in {removal["device_key"] for removal in kept}
        assert refused == {
            "ok": False,
            "error": "approval_refused",
            "reason": "device_removed_later",
        }
        assert await agent.close_request() == ("c2", 4023)
        assert await approved_again.open(**new_request) == {"ok": True}
        assert device_key in DeviceList(agent.directory).keys()

    async def test_a_ticket_is_not_read_outside_the_request_channel(self, agent):
        agent = agent()
        agent.wall = time.time()
        approver = KeyPair.generate()
        agent.enrol(approver)
        events = _Device(agent, "c1", Purpose.EVENTS)
        request = {
            "device_id": NEW_DEVICE_ID,
            "approval_ticket": _ticket_for(agent, approver, events),
        }

        await events.handshake()
        refused = await events.open(**request)
        listed_after_the_refusal = agent.devices.keys()
        requests = _Device(agent, "c2", key=events.key)
        await requests.handshake()

        assert refused == {"ok": False, "error": "device_not_enrolled"}
        assert await agent.close_request() == ("c1", 4022)
        assert listed_after_the_refusal == {approver.public_key.hex()}
        assert agent.enrolled == []
        # The ticket was good: the purpose alone refused it.
        assert await requests.open(**request) == {"ok": True}

    async def test_a_full_device_list_refuses_a_ticket_that_stays_valid(
        self, agent, monkeypatch
    ):
        agent = agent()
        agent.wall = time.time()
        approver = KeyPair.generate()
        agent.enrol(approver)
        monkeypatch.setattr(store_module, "MAX_DEVICES", 1)
        device = _Device(agent, "c1")
        request = {
            "device_id": NEW_DEVICE_ID,
            "approval_ticket": _ticket_for(agent, approver, device),
        }

        await device.handshake()
        refused = await device.open(**request)
        listed_after_the_refusal = agent.devices.keys()
        monkeypatch.setattr(store_module, "MAX_DEVICES", 2)
        later = _Device(agent, "c2", key=device.key)
        await later.handshake()

        assert refused == {"ok": False, "error": "open_refused"}
        assert await agent.close_request() == ("c1", 4024)
        assert listed_after_the_refusal == {approver.public_key.hex()}
        assert await later.open(**request) == {"ok": True}


class TestDeviceListNotice:
    async def test_a_change_of_the_list_or_the_setting_goes_to_events_connections_only(
        self, agent, monkeypatch
    ):
        agent = agent(Timings(device_watch_interval=0.01))
        looks: list[int] = []
        read_list = agent.devices.all
        monkeypatch.setattr(agent.devices, "all", lambda: looks.append(1) or read_list())

        async def next_look() -> None:
            """Until the watch has read the files once more."""
            seen = len(looks)
            while len(looks) == seen:
                await asyncio.sleep(0.01)

        events = _Device(agent, "c1", Purpose.EVENTS)
        requests = _Device(agent, "c2", Purpose.REQUESTS)
        agent.enrol(events.key)
        agent.enrol(requests.key)
        await events.connect()
        await requests.connect()
        await next_look()
        newcomer = KeyPair.generate().public_key.hex()

        DeviceList(agent.directory).approve(
            device_key=newcomer, name="Pixel 9", platform="android",
            device_id=DEVICE_ID.lower(), approved_by=events.key.public_key.hex(),
            ordered_at=int(time.time()),
        )
        added = json.loads(await asyncio.wait_for(events.receive(), _WAIT))
        # A time of use is no news; the browser setting is.
        DeviceList(agent.directory).touch(events.key.public_key.hex(), device_id=DEVICE_ID.lower())
        await next_look()
        await next_look()
        SecureSettings(agent.directory).set_refuse_browsers(True)
        refused = json.loads(await asyncio.wait_for(events.receive(), _WAIT))

        assert added["type"] == "secure_devices.changed"
        assert added["payload"]["refuse_browsers"] is False
        listed = {d["device_key"]: d for d in added["payload"]["devices"]}
        assert listed.keys() == {events.key.public_key.hex(), requests.key.public_key.hex(), newcomer}
        assert (listed[newcomer]["added_by"], listed[newcomer]["approved_by"]) == (
            "approval", events.key.public_key.hex(),
        )
        assert refused["type"] == "secure_devices.changed"
        assert refused["payload"]["refuse_browsers"] is True
        assert agent.frames["c2"].empty()
        assert agent.closes.empty()

    async def test_a_device_that_opens_under_a_new_name_is_renamed_and_the_others_hear_of_it(
        self, agent, monkeypatch
    ):
        agent = agent(Timings(device_watch_interval=0.01))
        looks: list[int] = []
        read_list = agent.devices.all
        monkeypatch.setattr(agent.devices, "all", lambda: looks.append(1) or read_list())
        audited: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            connections_module, "audit_event",
            lambda action, **fields: audited.append((action, fields)),
        )
        events = _Device(agent, "c1", Purpose.EVENTS)
        renamed = _Device(agent, "c2", Purpose.REQUESTS)
        agent.enrol(events.key)
        # Listed under the name of an older build; its hello says "Pixel 8".
        agent.devices.enrol(
            device_key=renamed.key.public_key.hex(), name="Apple iPhone17,2",
            platform="android", device_id=DEVICE_ID.lower(),
        )
        await events.connect()
        # Until the watch has read the files once: its first read is no news.
        while not looks:
            await asyncio.sleep(0.01)

        await renamed.connect()
        notice = json.loads(await asyncio.wait_for(events.receive(), _WAIT))

        assert notice["type"] == "secure_devices.changed"
        listed = {d["device_key"]: d["name"] for d in notice["payload"]["devices"]}
        assert listed[renamed.key.public_key.hex()] == "Pixel 8"
        assert DeviceList(agent.directory).get(renamed.key.public_key.hex()).name == "Pixel 8"
        ((action, audit),) = audited
        assert action == "secure_channel.device_renamed"
        assert (audit["actor"], audit["target"], audit["previous"]) == (
            f"device:{renamed.key.public_key.hex()[:16]}", "Pixel 8", "Apple iPhone17,2",
        )

    async def test_a_mode_change_at_the_computer_goes_to_events_connections(
        self, agent, monkeypatch
    ):
        agent = agent(Timings(device_watch_interval=0.01))
        looks: list[int] = []
        read_list = agent.devices.all
        monkeypatch.setattr(agent.devices, "all", lambda: looks.append(1) or read_list())
        events = _Device(agent, "c1", Purpose.EVENTS)
        agent.enrol(events.key)
        await events.connect()
        # Until the watch has read the files once: its first read is no news.
        while not looks:
            await asyncio.sleep(0.01)
        seen = len(looks)
        while len(looks) == seen:
            await asyncio.sleep(0.01)

        SecureSettings(agent.directory).set_strict_mode(False)
        compatible = json.loads(await asyncio.wait_for(events.receive(), _WAIT))
        SecureSettings(agent.directory).set_strict_mode(True)
        strict = json.loads(await asyncio.wait_for(events.receive(), _WAIT))

        assert compatible["type"] == "secure_devices.changed"
        assert (compatible["payload"]["strict_mode"], strict["payload"]["strict_mode"]) == (
            False, True,
        )
