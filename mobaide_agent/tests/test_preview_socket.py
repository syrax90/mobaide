"""The preview socket and the loopback proxy (PROTOCOL.md "Dev-server preview"),
end to end over real loopback sockets: a fake relay on one side, stub dev
servers on the other."""
from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from collections import defaultdict
from types import SimpleNamespace

import orjson
import pytest
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed
from websockets.frames import Frame, Opcode
from websockets.server import ServerProtocol

from mobaide.preview import proxy as proxy_module
from mobaide.preview.frames import (
    DATA,
    END,
    HEAD,
    INITIAL_WINDOW,
    MAX_DATA,
    MAX_STREAMS_PER_GRANT,
    OPEN,
    RESET,
    WINDOW,
    WS_LAST,
    WS_TEXT,
    decode_frame,
    decode_window,
    encode_frame,
    encode_window,
)
from mobaide.preview.proxy import MAX_WS_MESSAGE
from mobaide.preview.service import PreviewService
from mobaide.preview.socket import PreviewSocket

AGENT_PORT = 8765
_WAIT = 5.0
AUTH = {"type": "auth", "agent_id": "agent-42", "token": "tok-secret", "capabilities": {"preview": True}}


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


LOOPBACKS = [
    "127.0.0.1",
    pytest.param("::1", marks=pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback")),
]


class _RelaySide:
    """One preview socket as the relay sees it."""

    def __init__(self, ws) -> None:
        self.ws = ws
        self.path = ws.request.path
        self.auth: dict = {}
        self.texts: asyncio.Queue[dict] = asyncio.Queue()
        self.frames: dict[int, asyncio.Queue[tuple[int, bytes]]] = defaultdict(asyncio.Queue)
        self.closed = asyncio.Event()
        # Credit of the relay on each stream: what it sent, what came back.
        self.sent: dict[int, int] = defaultdict(int)
        self.returned: dict[int, int] = defaultdict(int)
        self._credit_back = asyncio.Event()

    async def run(self) -> None:
        try:
            async for message in self.ws:
                if isinstance(message, str):
                    self.texts.put_nowait(json.loads(message))
                else:
                    frame_type, stream_id, payload = decode_frame(message)
                    if frame_type == WINDOW:
                        self.returned[stream_id] += decode_window(payload)
                        self._credit_back.set()
                    self.frames[stream_id].put_nowait((frame_type, payload))
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()

    async def text(self) -> dict:
        return await asyncio.wait_for(self.texts.get(), _WAIT)

    async def frame(self, stream_id: int) -> tuple[int, bytes]:
        return await asyncio.wait_for(self.frames[stream_id].get(), _WAIT)

    async def send(self, frame_type: int, stream_id: int, payload: bytes = b"") -> None:
        await self.ws.send(encode_frame(frame_type, stream_id, payload))

    async def turns(self) -> None:
        """Give the agent time to act on all that it got."""
        for _ in range(20):
            await self.ws.send(json.dumps({"type": "ping"}))
            assert await self.text() == {"type": "pong"}

    async def open(
        self, stream_id: int, grant_id: str, target: str = "/", *, method: str = "GET",
        headers: list[list[str]] | None = None, upgrade: bool = False,
    ) -> None:
        body = {
            "grant_id": grant_id, "method": method, "target": target,
            "headers": headers if headers is not None else [], "upgrade": upgrade,
        }
        await self.send(OPEN, stream_id, orjson.dumps(body))

    async def reset_code(self, stream_id: int) -> str:
        frame_type, payload = await self.frame(stream_id)
        while frame_type == WINDOW:
            frame_type, payload = await self.frame(stream_id)
        assert frame_type == RESET, (frame_type, payload)
        return json.loads(payload)["code"]

    async def send_message(self, stream_id: int, flags: int, data: bytes) -> None:
        """One WebSocket message in fragments, each sent only within the credit
        that the agent gave back."""
        step = MAX_DATA - 1
        pieces = [data[i:i + step] for i in range(0, len(data), step)]
        for n, piece in enumerate(pieces):
            frame = bytes([flags | (WS_LAST if n == len(pieces) - 1 else 0)]) + piece
            while self.sent[stream_id] + len(frame) > INITIAL_WINDOW + self.returned[stream_id]:
                self._credit_back.clear()
                await asyncio.wait_for(self._credit_back.wait(), _WAIT)
            self.sent[stream_id] += len(frame)
            await self.send(DATA, stream_id, frame)

    async def head(self, stream_id: int) -> dict:
        frame_type, payload = await self.frame(stream_id)
        assert frame_type == HEAD, (frame_type, payload)
        return json.loads(payload)

    async def body(self, stream_id: int) -> bytes:
        """DATA up to END, returning credit for each piece."""
        body = bytearray()
        while True:
            frame_type, payload = await self.frame(stream_id)
            if frame_type == END:
                return bytes(body)
            if frame_type == WINDOW:
                continue
            assert frame_type == DATA, (frame_type, payload)
            body += payload
            await self.send(WINDOW, stream_id, encode_window(len(payload)))

    async def message(self, stream_id: int) -> tuple[int, bytes]:
        """One WebSocket message of an upgraded stream: its flags and data."""
        parts = bytearray()
        while True:
            frame_type, payload = await self.frame(stream_id)
            if frame_type == WINDOW:
                continue
            assert frame_type == DATA, (frame_type, payload)
            await self.send(WINDOW, stream_id, encode_window(len(payload)))
            parts += payload[1:]
            if payload[0] & WS_LAST:
                return payload[0] & WS_TEXT, bytes(parts)


class _Relay:
    def __init__(self) -> None:
        self.sockets: asyncio.Queue[_RelaySide] = asyncio.Queue()
        self.url = ""

    async def handler(self, ws) -> None:
        side = _RelaySide(ws)
        side.auth = json.loads(await ws.recv())
        await ws.send(json.dumps({"type": "auth_ok"}))
        self.sockets.put_nowait(side)
        await side.run()

    async def accept(self) -> _RelaySide:
        return await asyncio.wait_for(self.sockets.get(), _WAIT)


class _DevServer:
    """An HTTP/1.1 dev server that keeps each request and answers with
    ``respond``; the default answer is 200 "ok"."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.respond = self._ok
        self.port = 0
        self._handlers: set[asyncio.Task] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._server: asyncio.Server | None = None

    async def start(self, host: str = "127.0.0.1") -> _DevServer:
        self._server = await asyncio.start_server(self._serve, host, 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        # Abort: a connection with unsent bytes would wait for a reader.
        for writer in list(self._writers):
            writer.transport.abort()
        for handler in list(self._handlers):
            handler.cancel()
        self._server.close()
        await self._server.wait_closed()

    def header(self, request: dict, name: str) -> list[str]:
        return [value for key, value in request["headers"] if key.lower() == name.lower()]

    async def _serve(self, reader, writer) -> None:
        self._handlers.add(asyncio.current_task())
        self._writers.add(writer)
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            first, *lines = head.split("\r\n")
            method, target, _ = first.split(" ", 2)
            headers = []
            for line in lines:
                if line:
                    name, _, value = line.partition(":")
                    headers.append((name, value.strip()))
            request = {"method": method, "target": target, "headers": headers, "body": b""}
            length = [v for k, v in headers if k.lower() == "content-length"]
            if length:
                request["body"] = await reader.readexactly(int(length[0]))
            self.requests.append(request)
            await self.respond(request, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._handlers.discard(asyncio.current_task())
            self._writers.discard(writer)
            writer.close()

    @staticmethod
    async def _ok(request, writer) -> None:
        await _reply(writer, 200, [], b"ok")


async def _reply(writer, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
    lines = [f"HTTP/1.1 {status} X", *(f"{n}: {v}" for n, v in headers), f"Content-Length: {len(body)}"]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body)
    await writer.drain()


async def _hang(request, writer) -> None:
    await asyncio.Event().wait()


@pytest.fixture
async def relay():
    fake = _Relay()
    async with serve(fake.handler, "127.0.0.1", 0, max_size=None) as server:
        fake.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/agent-preview"
        yield fake


@pytest.fixture
async def dev_server():
    started: list[_DevServer] = []

    async def start(host: str = "127.0.0.1") -> _DevServer:
        server = await _DevServer().start(host)
        started.append(server)
        return server

    yield start
    for server in started:
        await server.stop()


@pytest.fixture
def mode() -> SimpleNamespace:
    """The agent's mode, and the stored "Allow previews" choice of each mode."""
    return SimpleNamespace(strict=False, allowed=True, allowed_strict=False)


@pytest.fixture
async def previews(mode):
    service = PreviewService(
        agent_port=AGENT_PORT,
        allowed=lambda strict: mode.allowed_strict if strict else mode.allowed,
        strict_mode=lambda: mode.strict,
    )
    service.set_relay_supported(True, strict=True)
    yield service
    await service.shutdown()


@pytest.fixture
async def preview_socket(previews, relay):
    made: list[PreviewSocket] = []

    def make(**kwargs) -> PreviewSocket:
        kwargs.setdefault("read_timeout", 90.0)
        sock = PreviewSocket(
            service=previews,
            url=relay.url,
            ssl_context=None,
            auth_message=lambda: dict(AUTH),
            reconnect_base_delay=0.01,
            reconnect_max_delay=0.05,
            reconnect_stability_threshold=60.0,
            **kwargs,
        )
        made.append(sock)
        return sock

    yield make
    for sock in made:
        await sock.stop()


async def _connected(previews, relay, preview_socket, port: int, **kwargs):
    """A grant for ``port`` and the preview socket that it opens."""
    grant, _ = await previews.create(port, None)
    sock = preview_socket(**kwargs)
    sock.tunnel_up()
    side = await relay.accept()
    assert await side.text() == {"type": "grants", "grants": previews.relay_grants()}
    return sock, side, grant


class TestSocket:
    async def test_the_agent_authenticates_announces_its_grants_and_answers_pings(
        self, previews, relay, preview_socket, dev_server
    ):
        first = await dev_server()
        sock, side, grant = await _connected(previews, relay, preview_socket, first.port)

        assert side.path == "/ws/agent-preview"
        assert side.auth == AUTH
        await side.ws.send(json.dumps({"type": "ping"}))
        assert await side.text() == {"type": "pong"}

        second = await dev_server()
        await previews.create(second.port, None)
        announced = await side.text()

        assert announced["type"] == "grants"
        assert [g["port"] for g in announced["grants"]] == [first.port, second.port]
        assert announced["grants"] == previews.relay_grants()

    async def test_no_socket_while_the_relay_does_not_offer_previews(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        await previews.create(server.port, None)
        sock = preview_socket()

        previews.set_relay_supported(False)
        sock.tunnel_up()
        await asyncio.sleep(0)

        assert not sock.connected
        assert sock._task is None
        assert relay.sockets.empty()

    async def test_the_socket_stays_a_while_after_the_last_grant_then_closes(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port, linger_seconds=0.2)

        await previews.delete(grant.id)

        assert await side.text() == {"type": "grants", "grants": []}
        assert sock.connected
        await asyncio.wait_for(side.closed.wait(), _WAIT)
        assert side.ws.close_code == 1000
        assert not sock.connected

    @pytest.mark.parametrize(
        "turn_off",
        [
            lambda sock, previews, mode: setattr(mode, "allowed", False),
            lambda sock, previews, mode: setattr(mode, "strict", True),
            lambda sock, previews, mode: previews.set_relay_supported(False),
            lambda sock, previews, mode: sock.tunnel_down(),
        ],
        ids=["switch off", "strict mode without the consent", "relay without previews", "tunnel down"],
    )
    async def test_the_socket_closes_at_once_when_previews_turn_off(
        self, previews, mode, relay, preview_socket, dev_server, turn_off
    ):
        server = await dev_server()
        server.respond = _hang
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port, linger_seconds=60.0)
        await side.open(1, grant.id)
        await _until(lambda: server.requests)

        turn_off(sock, previews, mode)
        previews.settle()

        await asyncio.wait_for(side.closed.wait(), _WAIT)
        assert not sock.connected

    async def test_with_the_consent_the_agent_dials_again_after_the_relay_ends_the_socket_for_strict_mode(
        self, previews, mode, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        _, side, grant = await _connected(previews, relay, preview_socket, server.port)
        mode.allowed_strict = True

        mode.strict = True
        previews.settle()
        await side.ws.close(4013, "strict_mode")

        again = await relay.accept()
        assert await again.text() == {"type": "grants", "grants": previews.relay_grants()}
        assert previews.grant(grant.id) is not None

    async def test_a_silent_relay_is_left_and_dialled_again(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port, read_timeout=0.3)

        await asyncio.wait_for(side.closed.wait(), _WAIT)
        again = await relay.accept()

        assert again.auth == AUTH
        assert await again.text() == {"type": "grants", "grants": previews.relay_grants()}


class TestHttp:
    @pytest.mark.parametrize("host", LOOPBACKS)
    async def test_the_dev_server_sees_localhost_and_the_browser_sees_the_preview_origin(
        self, previews, relay, preview_socket, dev_server, host
    ):
        server = await dev_server(host)

        async def respond(request, writer):
            await _reply(writer, 302, [
                ("Location", f"http://localhost:{server.port}/x"),
                ("Set-Cookie", "sid=1; Domain=localhost; Path=/; HttpOnly"),
                ("Content-Type", "text/plain"),
            ], b"moved")

        server.respond = respond
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)

        await side.open(1, grant.id, "/app?q=1", method="POST", headers=[
            ["Host", "k7x2.preview.example"],
            ["Origin", "https://k7x2.preview.example"],
            ["Referer", "https://k7x2.preview.example/app?q=1"],
            ["X-Forwarded-For", "203.0.113.9"],
            ["X-Forwarded-Host", "k7x2.preview.example"],
            ["Forwarded", "for=203.0.113.9"],
            ["Content-Type", "application/json"],
            ["Content-Length", "11"],
        ])
        await side.send(DATA, 1, b'{"a": true}')
        await side.send(END, 1)

        assert await side.frame(1) == (WINDOW, encode_window(11))
        head = await side.head(1)
        assert await side.body(1) == b"moved"
        [request] = server.requests
        assert (request["method"], request["target"], request["body"]) == ("POST", "/app?q=1", b'{"a": true}')
        assert request["headers"] == [
            ("Host", f"localhost:{server.port}"),
            ("Origin", f"http://localhost:{server.port}"),
            ("Referer", f"http://localhost:{server.port}/app?q=1"),
            ("Content-Type", "application/json"),
            ("Content-Length", "11"),
        ]
        assert head == {
            "status": 302,
            "headers": [
                ["Location", "/x"],
                ["Set-Cookie", "sid=1; Path=/; HttpOnly"],
                ["Content-Type", "text/plain"],
                ["Content-Length", "5"],
            ],
        }
        assert previews.public_grants()[0].last_used_at is not None

    async def test_no_target_or_header_reaches_another_port(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        decoy = await dev_server()
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)
        other = f"127.0.0.1:{decoy.port}"

        await side.open(1, grant.id, f"http://{other}/")
        await side.open(2, grant.id, f"//{other}/")
        await side.open(3, grant.id, other)
        await side.open(4, grant.id, f"//{other}/", upgrade=True)
        await side.open(5, grant.id, "/", method="POST", upgrade=True)
        await side.open(6, "no-such-grant", "/")
        await side.open(7, grant.id, "/../..//@127.0.0.1/%2e%2e", headers=[["Host", other]])
        await side.send(END, 7)

        assert [await side.reset_code(i) for i in range(1, 6)] == ["bad_request"] * 5
        assert await side.reset_code(6) == "grant_closed"
        assert (await side.head(7))["status"] == 200
        assert decoy.requests == []
        [request] = server.requests
        assert server.header(request, "Host") == [f"localhost:{server.port}"]

    async def test_a_cookie_set_by_a_dev_server_reaches_only_the_browser(
        self, previews, relay, preview_socket, dev_server
    ):
        first = await dev_server()
        second = await dev_server()

        async def set_cookie(request, writer):
            await _reply(writer, 200, [("Set-Cookie", "sid=secret; Path=/")], b"ok")

        first.respond = set_cookie
        sock, side, grant = await _connected(previews, relay, preview_socket, first.port)
        other, _ = await previews.create(second.port, None)
        await side.text()

        await side.open(1, grant.id, "/login")
        await side.send(END, 1)
        head = await side.head(1)
        await side.body(1)
        for stream_id, grant_id, headers in [
            (2, grant.id, []),
            (3, other.id, []),
            (4, grant.id, [["Cookie", "theme=dark"]]),
        ]:
            await side.open(stream_id, grant_id, "/next", headers=headers)
            await side.send(END, stream_id)
            assert (await side.head(stream_id))["status"] == 200
            await side.body(stream_id)

        assert ["Set-Cookie", "sid=secret; Path=/"] in head["headers"]
        assert [first.header(r, "Cookie") for r in first.requests] == [[], [], ["theme=dark"]]
        assert [second.header(r, "Cookie") for r in second.requests] == [[]]

    async def test_a_large_response_streams_within_the_credit_of_the_relay(
        self, previews, relay, preview_socket, dev_server
    ):
        size = 50 * 1024 * 1024
        chunk = bytes(range(256)) * 256
        server = await dev_server()

        async def respond(request, writer):
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\n\r\n".encode())
            for _ in range(size // len(chunk)):
                writer.write(chunk)
                await writer.drain()

        server.respond = respond
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)

        await side.open(1, grant.id, "/big.bin")
        await side.send(END, 1)
        assert (await side.head(1))["status"] == 200
        digest = hashlib.sha256()
        received = 0
        granted = INITIAL_WINDOW
        unreturned = 0
        while True:
            frame_type, payload = await side.frame(1)
            if frame_type == END:
                break
            assert frame_type == DATA and len(payload) <= MAX_DATA
            received += len(payload)
            unreturned += len(payload)
            assert received <= granted
            digest.update(payload)
            # Credit comes back in halves of the window.
            if unreturned >= INITIAL_WINDOW // 2:
                await side.send(WINDOW, 1, encode_window(unreturned))
                granted += unreturned
                unreturned = 0

        assert received == size
        assert digest.hexdigest() == hashlib.sha256(chunk * (size // len(chunk))).hexdigest()

    async def test_a_relay_that_sends_past_its_credit_is_reset(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        server.respond = _hang
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)

        await side.open(1, grant.id, "/")
        for _ in range(INITIAL_WINDOW // MAX_DATA):
            await side.send(DATA, 1, b"x" * MAX_DATA)
        await side.send(DATA, 1, b"x")

        assert await side.reset_code(1) == "flow_control"

    async def test_a_33rd_stream_of_one_grant_is_refused(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        server.respond = _hang
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)

        for stream_id in range(1, MAX_STREAMS_PER_GRANT + 2):
            await side.open(stream_id, grant.id, "/")

        assert await side.reset_code(MAX_STREAMS_PER_GRANT + 1) == "too_many_streams"
        await _until(lambda: len(server.requests) == MAX_STREAMS_PER_GRANT)
        assert all(side.frames[i].empty() for i in range(1, MAX_STREAMS_PER_GRANT + 1))

    async def test_a_stream_id_that_does_not_grow_is_refused(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)

        await side.open(5, grant.id, "/")
        await side.send(END, 5)
        assert (await side.head(5))["status"] == 200
        await side.body(5)
        await side.open(5, grant.id, "/again")
        await side.open(3, grant.id, "/again")

        assert await side.reset_code(5) == "bad_request"
        assert await side.reset_code(3) == "bad_request"
        assert [r["target"] for r in server.requests] == ["/"]

    async def test_closing_a_grant_resets_its_open_streams(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        server.respond = _hang
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port, linger_seconds=60.0)
        await side.open(1, grant.id, "/events")
        await _until(lambda: server.requests)

        await previews.delete(grant.id)

        assert await side.reset_code(1) == "grant_closed"
        await side.open(2, grant.id, "/")
        assert await side.reset_code(2) == "grant_closed"

    async def test_a_port_where_nothing_listens_any_more_is_connect_failed(
        self, previews, relay, preview_socket, dev_server
    ):
        server = await dev_server()
        sock, side, grant = await _connected(previews, relay, preview_socket, server.port)
        await server.stop()

        await side.open(1, grant.id, "/")
        await side.send(END, 1)

        assert await side.reset_code(1) == "connect_failed"


class _WsDevServer:
    """A WebSocket dev server that echoes each message and keeps each handshake."""

    def __init__(self) -> None:
        self.handshakes: list = []
        self.port = 0

    @staticmethod
    def select_subprotocol(connection, offered):
        return "vite-hmr" if "vite-hmr" in offered else None

    def process_request(self, connection, request):
        self.handshakes.append(request)
        if request.path == "/refuse":
            return connection.respond(403, "no\n")
        if request.path == "/moved":
            response = connection.respond(302, "")
            response.headers["Location"] = f"http://localhost:{self.port}/elsewhere"
            return response
        return None

    @staticmethod
    async def echo(ws) -> None:
        try:
            async for message in ws:
                await ws.send(message)
        except ConnectionClosed:
            pass


@pytest.fixture
async def ws_dev_server(request):
    host = getattr(request, "param", "127.0.0.1")
    stub = _WsDevServer()
    async with serve(
        stub.echo, host, 0, process_request=stub.process_request,
        select_subprotocol=stub.select_subprotocol, max_size=None,
    ) as server:
        stub.port = server.sockets[0].getsockname()[1]
        yield stub


class _BusyWsDevServer:
    """A WebSocket dev server that does nothing after its handshakes until
    ``free`` is set. Then it sends ``answers``, reads the messages and answers
    the close."""

    def __init__(self) -> None:
        self.free = asyncio.Event()
        self.answers: list[bytes] = []
        self.messages: list[bytes] = []
        self.close_codes: list[int] = []
        self.open = 0
        self.port = 0

    async def handle(self, reader, writer) -> None:
        protocol = ServerProtocol()
        self.open += 1

        async def flush() -> None:
            for data in protocol.data_to_send():
                writer.write(data)
            await writer.drain()

        try:
            protocol.receive_data(await reader.readuntil(b"\r\n\r\n"))
            [request] = protocol.events_received()
            protocol.send_response(protocol.accept(request))
            await flush()
            await self.free.wait()
            for answer in self.answers:
                protocol.send_binary(answer)
                await flush()
            while protocol.close_rcvd is None and (data := await reader.read(65536)):
                protocol.receive_data(data)
                for event in protocol.events_received():
                    if isinstance(event, Frame) and event.opcode is Opcode.BINARY:
                        self.messages.append(bytes(event.data))
                await flush()
            if protocol.close_rcvd is not None:
                self.close_codes.append(protocol.close_rcvd.code)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.open -= 1
            writer.close()


@pytest.fixture
async def busy_dev_server():
    stub = _BusyWsDevServer()
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0)
    stub.port = server.sockets[0].getsockname()[1]
    yield stub
    stub.free.set()
    server.close()
    await server.wait_closed()


_UPGRADE = [
    ["Host", "k7x2.preview.example"],
    ["Origin", "https://k7x2.preview.example"],
    ["Upgrade", "websocket"],
    ["Connection", "Upgrade"],
    ["Sec-WebSocket-Key", "dGhlIHNhbXBsZSBub25jZQ=="],
    ["Sec-WebSocket-Version", "13"],
    ["Sec-WebSocket-Protocol", "vite-hmr"],
    ["X-Forwarded-Host", "k7x2.preview.example"],
    ["User-Agent", "Mozilla/5.0"],
]


class TestWebSocket:
    @pytest.mark.parametrize("ws_dev_server", LOOPBACKS, indirect=True)
    async def test_messages_pass_both_ways_and_the_dev_server_sees_localhost(
        self, previews, relay, preview_socket, ws_dev_server
    ):
        sock, side, grant = await _connected(previews, relay, preview_socket, ws_dev_server.port)

        await side.open(1, grant.id, "/?token=abc", headers=_UPGRADE, upgrade=True)
        head = await side.head(1)
        await side.send(DATA, 1, bytes([WS_TEXT | WS_LAST]) + "héllo".encode())
        text = await side.message(1)
        big = bytes(range(256)) * 600
        await side.send(DATA, 1, bytes([0]) + big[:MAX_DATA - 1])
        await side.send(DATA, 1, bytes([0]) + big[MAX_DATA - 1:2 * (MAX_DATA - 1)])
        await side.send(DATA, 1, bytes([WS_LAST]) + big[2 * (MAX_DATA - 1):])
        binary = await side.message(1)
        await side.send(END, 1)

        assert (head["status"], head["subprotocol"]) == (101, "vite-hmr")
        assert text == (WS_TEXT, "héllo".encode())
        assert binary == (0, big)
        assert (await side.frame(1))[0] == END
        [handshake] = ws_dev_server.handshakes
        assert handshake.path == "/?token=abc"
        assert handshake.headers["Host"] == f"localhost:{ws_dev_server.port}"
        assert handshake.headers["Origin"] == f"http://localhost:{ws_dev_server.port}"
        assert handshake.headers["Sec-WebSocket-Protocol"] == "vite-hmr"
        assert handshake.headers["User-Agent"] == "Mozilla/5.0"
        assert "X-Forwarded-Host" not in handshake.headers

    async def test_a_refused_upgrade_reaches_the_browser_and_no_redirect_is_followed(
        self, previews, relay, preview_socket, ws_dev_server
    ):
        sock, side, grant = await _connected(previews, relay, preview_socket, ws_dev_server.port)

        await side.open(1, grant.id, "/refuse", headers=_UPGRADE, upgrade=True)
        refused = await side.head(1)
        refused_body = await side.body(1)
        await side.open(2, grant.id, "/moved", headers=_UPGRADE, upgrade=True)
        moved = await side.head(2)
        await side.body(2)

        assert refused["status"] == 403 and refused_body == b"no\n"
        assert moved["status"] == 302
        assert ["Location", "/elsewhere"] in moved["headers"]
        assert [h.path for h in ws_dev_server.handshakes] == ["/refuse", "/moved"]

    async def test_messages_larger_than_the_window_pass_on_as_their_fragments_arrive(
        self, previews, relay, preview_socket, ws_dev_server
    ):
        sock, side, grant = await _connected(previews, relay, preview_socket, ws_dev_server.port)
        no_subprotocol = [h for h in _UPGRADE if h[0] != "Sec-WebSocket-Protocol"]
        binary = bytes(range(256)) * 4096
        # 65535-byte fragments cut some of the two-byte characters in half.
        text = "é" * 300_000

        await side.open(1, grant.id, "/", headers=no_subprotocol, upgrade=True)
        head = await side.head(1)
        await side.send_message(1, 0, binary)
        echoed_binary = await side.message(1)
        await side.send_message(1, WS_TEXT, text.encode())
        echoed_text = await side.message(1)

        assert head["status"] == 101
        assert "subprotocol" in head and head["subprotocol"] is None
        assert echoed_binary == (0, binary)
        assert echoed_text == (WS_TEXT, text.encode())

    @pytest.mark.parametrize(
        "frames",
        [
            [bytes([WS_TEXT]) + b"ok\xc3", bytes([WS_TEXT | WS_LAST]) + b"("],
            [bytes([WS_TEXT | WS_LAST]) + b"\xff"],
            [bytes([0]) + b"part", None],
            [bytes([0]) + b"part", b""],
        ],
        ids=["invalid utf-8 across fragments", "invalid utf-8", "END inside a message", "empty frame inside a message"],
    )
    async def test_a_broken_message_resets_the_stream(
        self, previews, relay, preview_socket, ws_dev_server, frames
    ):
        sock, side, grant = await _connected(previews, relay, preview_socket, ws_dev_server.port)
        await side.open(1, grant.id, "/", headers=_UPGRADE, upgrade=True)
        assert (await side.head(1))["status"] == 101

        for frame in frames:
            if frame is None:
                await side.send(END, 1)
            else:
                await side.send(DATA, 1, frame)

        assert await side.reset_code(1) == "bad_request"

    async def test_a_busy_dev_server_gets_the_last_messages_and_the_end_comes_after_them(
        self, previews, relay, preview_socket, busy_dev_server
    ):
        """The browser left. Before the dev server reads on, it sends more than the
        buffers and the window of the stream hold. The relay gives the slot of the
        stream away at the END."""
        busy_dev_server.answers = [b"y" * 100_000] * 100
        sock, side, grant = await _connected(previews, relay, preview_socket, busy_dev_server.port)
        await side.open(1, grant.id, "/", headers=_UPGRADE, upgrade=True)
        assert (await side.head(1))["status"] == 101

        for message in (b"save", b"last"):
            await side.send(DATA, 1, bytes([WS_LAST]) + message)
        await side.send(END, 1)
        ending = asyncio.create_task(side.body(1))
        await _until(lambda: side.returned[1] == len(b"save" + b"last") + 2)
        await side.turns()
        assert not ending.done()
        busy_dev_server.free.set()

        await asyncio.wait_for(ending, _WAIT)
        assert busy_dev_server.messages == [b"save", b"last"]
        assert busy_dev_server.close_codes == [1000]

    async def test_a_dev_server_that_reads_nothing_is_left_after_the_close_timeout(
        self, previews, relay, preview_socket, busy_dev_server, monkeypatch
    ):
        """Also with data on its way, which keeps the close waiting too."""
        monkeypatch.setattr(proxy_module, "CLOSE_TIMEOUT", 0.05)
        sock, side, grant = await _connected(previews, relay, preview_socket, busy_dev_server.port)
        for stream_id in (1, 2):
            await side.open(stream_id, grant.id, "/", headers=_UPGRADE, upgrade=True)
            assert (await side.head(stream_id))["status"] == 101

        await side.send(END, 1)
        assert await side.frame(1) == (END, b"")

        task = sock._streams[2].task
        # More than the buffers hold: the agent returns no more credit at some point.
        sending = asyncio.create_task(side.send_message(2, 0, b"x" * MAX_WS_MESSAGE))
        returned = -1
        while side.returned[2] > returned:
            returned = side.returned[2]
            await side.turns()
        sending.cancel()
        await side.send(RESET, 2, b'{"code": "cancelled"}')
        await asyncio.wait_for(asyncio.wait({task}), _WAIT)
        busy_dev_server.free.set()
        await _until(lambda: not busy_dev_server.open)


async def _until(condition) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the agent did not get there")
