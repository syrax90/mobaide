"""RelayWebSocketProtocol on a real uvicorn server: what it tells an app about
the connection.

The peers are plain sockets on loopback, which read only when the test says so.
Each test runs on asyncio's loop and on uvloop, the loop of the relay.
"""
from __future__ import annotations

import asyncio
import contextlib
import socket
from collections import deque
from types import SimpleNamespace

import pytest
import uvicorn
from starlette.websockets import WebSocket
from websockets.client import ClientProtocol
from websockets.frames import Frame, Opcode
from websockets.protocol import State
from websockets.uri import parse_uri

import central_server.__main__ as entrypoint
from central_server import ws_protocol
from central_server.preview import socket as preview_socket
from central_server.ws_protocol import CONNECTION, UTF8, Connection

try:
    import uvloop
except ImportError:
    uvloop = None

# More than the buffers of the two sockets hold.
LARGE = 16 * 1024 * 1024
TIMEOUT = 10
PING = Frame(Opcode.PING, b"x" * 125).serialize(mask=True)
PONG_SIZE = 127


@pytest.fixture(
    params=[
        "asyncio",
        pytest.param("uvloop", marks=pytest.mark.skipif(uvloop is None, reason="no uvloop")),
    ]
)
def run(request):
    """Runs a coroutine to its end on this loop."""
    factory = uvloop.new_event_loop if request.param == "uvloop" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        yield runner.run


class Peer:
    """A WebSocket client that reads its socket only in ``read``."""

    def __init__(self, sock: socket.socket, port: int) -> None:
        self._sock = sock
        self._protocol = ClientProtocol(parse_uri(f"ws://127.0.0.1:{port}/"), max_size=None)
        self._messages: deque[bytes] = deque()
        self.received = 0
        self.pongs = 0

    @classmethod
    async def connect(cls, port: int) -> Peer:
        """A peer that sent its handshake; ``opened`` waits for the answer."""
        sock = socket.socket()
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, ("127.0.0.1", port))
        peer = cls(sock, port)
        peer._protocol.send_request(peer._protocol.connect())
        await peer._flush()
        return peer

    async def opened(self) -> None:
        while self._protocol.state is not State.OPEN:
            assert await self.read(), "the connection is gone"

    async def send_raw(self, data: bytes) -> None:
        await asyncio.get_running_loop().sock_sendall(self._sock, data)

    async def _flush(self) -> None:
        for data in self._protocol.data_to_send():
            await self.send_raw(data)

    @property
    def close_code(self) -> int | None:
        """The code of the server's Close frame."""
        received = self._protocol.close_rcvd
        return None if received is None else received.code

    async def send(self, data: bytes) -> None:
        self._protocol.send_binary(data)
        await self._flush()

    async def send_close(self) -> None:
        self._protocol.send_close(1000)
        await self._flush()

    async def read(self) -> int:
        """Take what is there, up to 1 MiB; 0 once the server dropped the
        connection."""
        try:
            data = await asyncio.wait_for(
                asyncio.get_running_loop().sock_recv(self._sock, 1024 * 1024), TIMEOUT
            )
        except ConnectionError:
            return 0
        self._protocol.receive_data(data)
        for event in self._protocol.events_received():
            if isinstance(event, Frame) and event.opcode is Opcode.BINARY:
                self._messages.append(bytes(event.data))
            elif isinstance(event, Frame) and event.opcode is Opcode.PONG:
                self.pongs += 1
        self.received += len(data)
        return len(data)

    async def message(self) -> bytes:
        while not self._messages:
            assert await self.read(), "the connection is gone"
        return self._messages.popleft()

    async def dropped(self) -> bool:
        """The connection ends before all of a ``LARGE`` message arrived."""
        while await self.read():
            pass
        return self.received < LARGE

    def close(self) -> None:
        self._sock.close()


class Server:
    """One uvicorn server with the arguments of the relay's ``main()``. Its app
    accepts each socket and runs ``handler(connection, receive, send)``."""

    def __init__(self, kwargs: dict) -> None:
        self._kwargs = kwargs
        self._peers: list[Peer] = []
        self.scope: dict = {}
        self.app_done = asyncio.Event()
        self.port = 0

    @contextlib.asynccontextmanager
    async def running(self, handler, *, accept: bool = True):
        """Without ``accept`` the handler starts before the handshake is over."""

        async def app(scope, receive, send) -> None:
            self.scope = scope
            assert (await receive())["type"] == "websocket.connect"
            if accept:
                await send({"type": "websocket.accept"})
            try:
                await handler(scope["extensions"][CONNECTION], receive, send)
            finally:
                self.app_done.set()

        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", **self._kwargs))
        serving = asyncio.create_task(server.serve())
        async with asyncio.timeout(TIMEOUT):
            while not server.started:
                await asyncio.sleep(0.01)
        self.port = server.servers[0].sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            for peer in self._peers:
                peer.close()
            server.should_exit = True
            await serving

    async def connect(self) -> Peer:
        peer = await self.dial()
        await peer.opened()
        return peer

    async def dial(self) -> Peer:
        """A peer whose handshake reached the app, which did not answer yet."""
        self._peers.append(await Peer.connect(self.port))
        async with asyncio.timeout(TIMEOUT):
            while not self.scope:
                await asyncio.sleep(0.01)
        return self._peers[-1]


@pytest.fixture
def server(monkeypatch) -> Server:
    captured: dict = {}
    fake_app = SimpleNamespace(state=SimpleNamespace(config=SimpleNamespace(host="127.0.0.1", port=0)))
    monkeypatch.setattr(entrypoint, "create_app", lambda: fake_app)
    monkeypatch.setattr(entrypoint.uvicorn, "run", lambda app, **kw: captured.update(kw))
    entrypoint.main()
    return Server(captured)


async def _within(awaitable):
    return await asyncio.wait_for(awaitable, TIMEOUT)


def _frame(opcode: Opcode, data: bytes, *, fin: bool = True) -> bytes:
    return Frame(opcode, data, fin=fin).serialize(mask=True)


def _message(fragments: int, piece: bytes) -> bytes:
    """A binary message in this number of frames."""
    return (
        _frame(Opcode.BINARY, piece, fin=False)
        + _frame(Opcode.CONT, piece, fin=False) * (fragments - 2)
        + _frame(Opcode.CONT, piece)
    )


def test_what_uvicorn_holds_of_the_peers_messages_is_counted(server, run):
    """A message that waits, and one that is still coming: in one frame, or in
    fragments."""
    counted: list[int] = []
    received: asyncio.Queue[int] = asyncio.Queue()
    take = asyncio.Semaphore(0)

    async def handler(connection: Connection, receive, send) -> None:
        connection.count_unread(counted.append)
        for _ in range(3):
            await take.acquire()
            received.put_nowait(len((await receive())["bytes"]))
        await take.acquire()
        connection.count_unread(None)

    async def holds(size: int) -> None:
        """About this many bytes: frame headers and overhead are not exact."""
        async with asyncio.timeout(TIMEOUT):
            while abs(sum(counted) - size) > 1000:
                await asyncio.sleep(0.01)

    async def taken() -> int:
        take.release()
        size = await _within(received.get())
        assert sum(counted) == 0
        return size

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            frame = _frame(Opcode.BINARY, b"x" * 1_000_000)
            await peer.send_raw(frame[:600_000])
            await holds(600_000)
            await peer.send_raw(frame[600_000:])
            await holds(1_000_000)
            assert await taken() == 1_000_000

            last = _frame(Opcode.CONT, b"x" * 300_000)
            await peer.send_raw(
                _frame(Opcode.BINARY, b"x" * 200_000, fin=False)
                + _frame(Opcode.CONT, b"x" * 300_000, fin=False)
                + last[:100_000]
            )
            await holds(600_000)
            await peer.send_raw(last[100_000:])
            await holds(800_000)
            assert await taken() == 800_000

            # The fragments of the message before are not in it.
            await peer.send_raw(_frame(Opcode.BINARY, b"x" * 100_000, fin=False))
            await holds(100_000)
            await peer.send_raw(_frame(Opcode.CONT, b""))
            assert await taken() == 100_000

            await peer.send_raw(frame[:600_000])
            await holds(600_000)
            take.release()
            await _within(server.app_done.wait())
            assert sum(counted) == 0

    run(scenario())


def test_a_message_that_waits_can_be_seen_without_taking_it(server, run):
    seen: asyncio.Queue = asyncio.Queue()
    take = asyncio.Event()

    async def handler(connection: Connection, receive, send) -> None:
        for _ in range(2):
            seen.put_nowait(await connection.peek())
        await take.wait()
        for _ in range(2):
            seen.put_nowait(await receive())
        seen.put_nowait(await connection.peek())

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await peer.send(b"first")
            first = {"type": "websocket.receive", "bytes": b"first"}
            assert [await _within(seen.get()) for _ in range(2)] == [first, first]

            await peer.send(b"second")
            take.set()
            assert await _within(seen.get()) == first
            assert (await _within(seen.get()))["bytes"] == b"second"
            # An empty queue: the look waits for the next one.
            peer.close()
            assert (await _within(seen.get()))["type"] == "websocket.disconnect"

    run(scenario())


def test_sent_waits_until_the_peer_took_all(server, run):
    events: list[str] = []
    unsent: list[int] = []
    returned = asyncio.Event()

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"small"})
        await connection.sent()
        unsent.append(connection.unsent)
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        unsent.append(connection.unsent)
        returned.set()
        await connection.sent()
        events.append("sent")
        unsent.append(connection.unsent)
        await receive()

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            # The send returns although nobody reads.
            await _within(returned.wait())
            await asyncio.sleep(0.1)
            assert events == []
            assert await peer.message() == b"small"
            assert len(await _within(peer.message())) == LARGE
            async with asyncio.timeout(TIMEOUT):
                while not events:
                    await asyncio.sleep(0.01)
        assert unsent[0] == unsent[2] == 0
        assert unsent[1] > 0

    run(scenario())


def test_no_small_rest_counts_as_sent(server, run):
    """The transport reports itself writable with up to 64 KiB left."""
    left: list[int] = []
    connections: list[Connection] = []

    async def handler(connection: Connection, receive, send) -> None:
        connections.append(connection)
        while True:
            await send({"type": "websocket.send", "bytes": b"x" * 8192})
            await connection.sent()
            left.append(connection.unsent)

    async def scenario() -> None:
        async with server.running(handler):
            await server.connect()
            async with asyncio.timeout(TIMEOUT):
                while not connections or not connections[0].unsent:
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert left and not any(left)
            assert connections[0].unsent

    run(scenario())


@pytest.mark.parametrize("end", ["the app closes", "the browser closes", "uvicorn's ping timeout"])
def test_a_closing_connection_whose_peer_takes_nothing_is_dropped(server, monkeypatch, end, run):
    """uvicorn's own close waits for the write buffer for ever."""
    monkeypatch.setattr(ws_protocol, "STALL_SECONDS", 0.1)
    if end == "uvicorn's ping timeout":
        server._kwargs.update(ws_ping_interval=0.05, ws_ping_timeout=0.05)
    unsent: list[int] = []

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        await connection.sent(closing=end == "the app closes")
        # uvloop frees the buffer one turn after it reports the end.
        await asyncio.sleep(0.01)
        unsent.append(connection.unsent)

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            if end == "the browser closes":
                await peer.send_close()
            await _within(server.app_done.wait())
            assert unsent == [0]
            assert await peer.dropped()

    run(scenario())


def test_an_ended_preview_socket_whose_agent_takes_nothing_is_dropped(server, monkeypatch, run):
    """The relay ends the socket itself, for example because the agent dialed
    again. No ping runs any more then, so what is unsent would stay for as long
    as the agent likes, once for each dial."""
    monkeypatch.setattr(ws_protocol, "STALL_SECONDS", 0.1)
    monkeypatch.setattr(preview_socket, "CLOSE_TIMEOUT", 0.05)
    connections: list[Connection] = []

    async def handler(connection: Connection, receive, send) -> None:
        connections.append(connection)
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        await preview_socket._safe_close(
            WebSocket(server.scope, receive, send), preview_socket.WS_CLOSE_REPLACED, "replaced"
        )

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await _within(server.app_done.wait())
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(TIMEOUT):
                    while connections[0].unsent:
                        await asyncio.sleep(0.01)
            assert connections[0].unsent == 0
            assert await peer.dropped()

    run(scenario())


def test_after_the_ping_timeout_a_peer_that_takes_nothing_is_dropped(server, monkeypatch, run):
    """Also when the app only waits for the next message."""
    monkeypatch.setattr(ws_protocol, "STALL_SECONDS", 0.1)
    server._kwargs.update(ws_ping_interval=0.05, ws_ping_timeout=0.05)
    received: list[str] = []

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        received.append((await receive())["type"])

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await _within(server.app_done.wait())
            assert received == ["websocket.disconnect"]
            assert await peer.dropped()

    run(scenario())


def test_after_the_ping_timeout_a_slow_peer_still_gets_all(server, monkeypatch, run):
    monkeypatch.setattr(ws_protocol, "STALL_SECONDS", 0.3)
    server._kwargs.update(ws_ping_interval=0.05, ws_ping_timeout=0.05)

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        await receive()

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            # At most 1 MiB each time: more than two times STALL_SECONDS in all.
            while await peer.read():
                await asyncio.sleep(0.05)
            assert len(await peer.message()) == LARGE
            assert peer.close_code == 1011

    run(scenario())


def test_a_peer_that_reads_no_answer_to_its_pings_is_dropped(server, monkeypatch, run):
    monkeypatch.setattr(ws_protocol, "MAX_UNREAD_PONGS", 800 * PONG_SIZE)
    received: list[str] = []

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        for _ in range(2):
            received.append((await receive())["type"])

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await peer.send_raw(PING * 800 + _frame(Opcode.BINARY, b"all sent"))
            await asyncio.sleep(0.1)
            assert received == ["websocket.receive"]
            await peer.send_raw(PING)
            await _within(server.app_done.wait())
            assert received == ["websocket.receive", "websocket.disconnect"]
            assert await peer.dropped()

    run(scenario())


def test_a_peer_that_reads_gets_the_answer_to_each_ping(server, monkeypatch, run):
    """In all more than the limit, but never at one time."""
    monkeypatch.setattr(ws_protocol, "MAX_UNREAD_PONGS", 800 * PONG_SIZE)

    async def handler(connection: Connection, receive, send) -> None:
        await receive()

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            for count in (600, 1200, 1800):
                await peer.send_raw(PING * 600)
                while peer.pongs < count:
                    assert await peer.read(), "the connection is gone"
            assert not server.app_done.is_set()

    run(scenario())


def test_the_answers_to_pings_wait_behind_a_large_message(server, monkeypatch, run):
    """Those that the peer took do not count against the next ones."""
    monkeypatch.setattr(ws_protocol, "MAX_UNREAD_PONGS", 800 * PONG_SIZE)

    async def handler(connection: Connection, receive, send) -> None:
        for _ in range(3):
            await send({"type": "websocket.send", "bytes": b"x" * LARGE})
            await receive()

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            for count in (600, 1200, 1800):
                # The next message is on its way when the pings arrive.
                assert await peer.read()
                await peer.send_raw(PING * 600 + _frame(Opcode.BINARY, b"next"))
                assert len(await peer.message()) == LARGE
                while peer.pongs < count:
                    assert await peer.read(), "the connection is gone"

    run(scenario())


def test_an_open_connection_whose_peer_takes_nothing_stays(server, monkeypatch, run):
    monkeypatch.setattr(ws_protocol, "STALL_SECONDS", 0.02)

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        await connection.sent()

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await asyncio.sleep(0.3)
            assert not server.app_done.is_set()
            assert len(await _within(peer.message())) == LARGE
            await _within(server.app_done.wait())

    run(scenario())


def test_a_closing_connection_whose_peer_still_reads_is_not_dropped(server, monkeypatch, run):
    monkeypatch.setattr(ws_protocol, "STALL_SECONDS", 0.5)

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        await connection.sent(closing=True)

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            started = asyncio.get_running_loop().time()
            while peer.received < LARGE:
                count = await peer.read()
                assert count, "the connection is gone"
                await asyncio.sleep(0.1 * count / (1024 * 1024))
            assert asyncio.get_running_loop().time() - started > 2 * ws_protocol.STALL_SECONDS
            assert len(await _within(peer.message())) == LARGE

    run(scenario())


def test_abort_drops_the_connection_and_what_is_unsent(server, run):
    after: list = []
    aborted = asyncio.Event()

    async def handler(connection: Connection, receive, send) -> None:
        await send({"type": "websocket.send", "bytes": b"x" * LARGE})
        connection.abort()
        aborted.set()
        await connection.sent()
        after.append((await receive())["type"])
        after.append(connection.unsent)
        try:
            await send({"type": "websocket.send", "bytes": b"late"})
        except OSError:
            after.append("OSError")

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await _within(aborted.wait())
            await _within(server.app_done.wait())
            assert after == ["websocket.disconnect", 0, "OSError"]
            assert await peer.dropped()

    run(scenario())


@pytest.mark.parametrize("end", ["a Close behind it", "uvicorn's ping timeout"])
def test_a_peer_that_left_is_seen_behind_a_message_that_waits(server, run, end):
    """uvicorn reads nothing more while a message waits, so only its ping finds
    a lost connection then."""
    if end == "uvicorn's ping timeout":
        server._kwargs.update(ws_ping_interval=0.05, ws_ping_timeout=0.05)
    received: list[str] = []

    async def handler(connection: Connection, receive, send) -> None:
        await connection.left()
        received.extend([(await receive())["type"] for _ in range(2)])

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            first = _frame(Opcode.BINARY, b"first")
            if end == "a Close behind it":
                await peer.send_raw(first + _frame(Opcode.CLOSE, b"\x03\xe8"))
            else:
                await peer.send_raw(first)
                peer.close()
            await _within(server.app_done.wait())
        assert received == ["websocket.receive", "websocket.disconnect"]

    run(scenario())


def test_a_peer_with_a_message_that_waits_did_not_leave(server, run):
    seen: list[bool] = []

    async def handler(connection: Connection, receive, send) -> None:
        leaving = asyncio.create_task(connection.left())
        await connection.peek()
        await asyncio.sleep(0.05)
        seen.append(leaving.done())
        leaving.cancel()

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await peer.send(b"first")
            await _within(server.app_done.wait())
        assert seen == [False]

    run(scenario())


def test_text_waits_as_utf8_once_the_app_asks_for_it(server, run):
    """Also a message that came before the app answered the handshake."""
    first, second = "early \N{PARTY POPPER}", "late \N{PARTY POPPER}"
    received: list[dict] = []

    async def handler(connection: Connection, receive, send) -> None:
        received.append(await connection.peek())
        connection.keep_utf8()
        await send({"type": "websocket.accept"})
        received.extend([await receive() for _ in range(3)])

    async def scenario() -> None:
        async with server.running(handler, accept=False):
            peer = await server.dial()
            await peer.send_raw(_frame(Opcode.TEXT, first.encode()))
            await peer.opened()
            await peer.send_raw(_frame(Opcode.TEXT, second.encode()))
            await peer.send(b"binary")
            await _within(server.app_done.wait())
        assert received == [
            {"type": "websocket.receive", "text": first},
            {"type": "websocket.receive", "bytes": first.encode(), UTF8: True},
            {"type": "websocket.receive", "bytes": second.encode(), UTF8: True},
            {"type": "websocket.receive", "bytes": b"binary"},
        ]

    run(scenario())


def test_text_stays_text_for_the_other_sockets(server, run):
    received: list[dict] = []

    async def handler(connection: Connection, receive, send) -> None:
        received.append(await receive())

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await peer.send_raw(_frame(Opcode.TEXT, b"hi"))
            await _within(server.app_done.wait())
        assert received == [{"type": "websocket.receive", "text": "hi"}]

    run(scenario())


@pytest.mark.parametrize("piece", [b"x", b""], ids=["one byte", "empty"])
def test_a_message_with_too_many_fragments_closes_the_socket(server, monkeypatch, run, piece):
    monkeypatch.setattr(ws_protocol, "MAX_FRAGMENTS", 1000)
    received: list[dict] = []

    async def handler(connection: Connection, receive, send) -> None:
        received.extend([await receive() for _ in range(2)])

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await peer.send_raw(_message(1000, piece) + _message(1001, piece))
            await _within(server.app_done.wait())
            assert received[0] == {"type": "websocket.receive", "bytes": piece * 1000}
            assert (received[1]["type"], received[1]["code"]) == ("websocket.disconnect", 1009)
            while await peer.read():
                pass
            assert peer.close_code == 1009

    run(scenario())


def test_too_many_fragments_before_the_handshake_is_over_drop_the_connection(
    server, monkeypatch, run
):
    """There is no WebSocket yet that could close."""
    monkeypatch.setattr(ws_protocol, "MAX_FRAGMENTS", 1000)
    received: list[dict] = []

    async def handler(connection: Connection, receive, send) -> None:
        received.append(await receive())

    async def scenario() -> None:
        async with server.running(handler, accept=False):
            peer = await server.dial()
            await peer.send_raw(_message(1001, b""))
            await _within(server.app_done.wait())
            assert [message["type"] for message in received] == ["websocket.disconnect"]
            while await peer.read():
                pass
            assert peer.received == 0

    run(scenario())


def test_an_app_that_ended_leaves_no_message_and_no_connection_behind(server, run):
    queues: list[asyncio.Queue] = []

    async def handler(connection: Connection, receive, send) -> None:
        await connection.peek()
        queues.append(connection._protocol.queue)

    async def scenario() -> None:
        async with server.running(handler):
            peer = await server.connect()
            await peer.send(b"x" * 1000)
            await _within(server.app_done.wait())
            async with asyncio.timeout(TIMEOUT):
                while CONNECTION in server.scope["extensions"]:
                    await asyncio.sleep(0.01)
            assert not any(m["type"] == "websocket.receive" for m in queues[0]._queue)

    run(scenario())
