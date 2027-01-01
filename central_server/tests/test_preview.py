"""Dev-server previews, relay side (PROTOCOL.md, "Dev-server preview").

A fake agent drives ``/ws/agent-preview`` straight through the ASGI app, and
each browser request is one ASGI call whose ``Host`` is a preview host, as
Caddy passes it on. The service clock and the UTC day are pinned; no test
opens a socket, and only a wait for the test database takes real time.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import gc
import json
import logging
import time
import tracemalloc
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import aiosqlite
import orjson
import pytest

from central_server import app as app_module
from central_server import monitoring
from central_server.logging_setup import configure_logging, shutdown_logging
from central_server.preview import frames as frames_module
from central_server.preview import host as host_module
from central_server.preview import memory as memory_module
from central_server.preview import pages
from central_server.preview import service as service_module
from central_server.preview import socket as socket_module
from central_server.preview import streams as streams_module
from central_server.preview import usage as usage_module
from central_server.preview.cookie import COOKIE_MAX_AGE, PreviewPass, mint_pass, signing_key
from central_server.preview.frames import (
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
from central_server.preview.host import PreviewResponseAborted
from central_server.preview.router import PreviewLaunchRequest, PreviewLaunchResponse
from central_server.preview.service import ACCESS_CACHE_SECONDS, PreviewService
from central_server.preview.usage import UsageMeter
from central_server.relay.envelope import CH_CONTROL, PROTOCOL_VERSION, encode
from central_server.ws_protocol import CONNECTION, _MessageQueue

from tests.conftest import TEST_JWT_SECRET

DOMAIN = "preview.test"
# Labels as an agent announces them. A preview host is the label that the
# relay derives from the agent and this label (service.host_label).
LABEL = "a" * 26
OTHER_LABEL = "b" * 26
GRANT = "grant-1"
OTHER_GRANT = "grant-2"
PORT = 5173
DAY = "2026-12-15"
DEVICE = "device-1"
COOKIE = "__Host-mobaide_preview"
REOPEN_TEXT = pages.REOPEN[0].encode()
# What each held payload counts besides its bytes (PROTOCOL.md, "Relay limits").
HELD_OVERHEAD = 128


# Fakes ----------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class DatabaseCalls:
    """The queries that the thread of aiosqlite still has to answer. A task that
    waits for one is not idle, however often the loop turns meanwhile."""

    def __init__(self) -> None:
        self.waiting = 0

    def watch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        execute = aiosqlite.Connection._execute

        async def counted(connection, function, *args, **kwargs):
            self.waiting += 1
            try:
                return await execute(connection, function, *args, **kwargs)
            finally:
                self.waiting -= 1

        monkeypatch.setattr(aiosqlite.Connection, "_execute", counted)


DATABASE_CALLS = DatabaseCalls()


@pytest.fixture(autouse=True)
def _watch_database_calls(monkeypatch):
    DATABASE_CALLS.watch(monkeypatch)


async def _turns(count: int) -> AsyncIterator[None]:
    """``count`` turns of the loop, not counting those that a query takes."""
    while count:
        yield
        if DATABASE_CALLS.waiting:
            # Not sleep(0): a loop that never blocks starves the thread.
            await asyncio.sleep(0.001)
        else:
            count -= 1
            await asyncio.sleep(0)


async def _until(condition, what: str = "the condition") -> None:
    """Yield to the loop until ``condition()`` holds."""
    async for _ in _turns(2000):
        if condition():
            return
    raise AssertionError(f"{what} never held")


async def _idle() -> None:
    """Let every task that can run, run."""
    async for _ in _turns(200):
        pass


class LoopTime:
    """The time of the event loop's timers: the real one, plus what the test
    skips."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._real = loop.time
        self._skipped = 0.0

    def __call__(self) -> float:
        return self._real() + self._skipped

    async def advance(self, seconds: float) -> None:
        self._skipped += seconds
        await _idle()


class FakeConnection:
    """The transport side of an ``AsgiSocket`` (ws_protocol.Connection). While
    ``reading`` is clear the peer takes nothing, and as with uvicorn the app's
    send of a message still returns: the bytes stay ``unsent``."""

    def __init__(self, socket: "AsgiSocket") -> None:
        self._socket = socket
        self.reading = asyncio.Event()
        self.reading.set()
        self.unsent = 0
        self.lost = False
        self._unread = 0
        self._count: Callable[[int], None] | None = None

    def wrote(self, message: dict) -> None:
        if not self.reading.is_set():
            self.unsent += len(message.get("bytes") or message.get("text", "").encode())

    def read(self) -> None:
        """The peer takes all that is unsent, and reads on."""
        self.unsent = 0
        self.reading.set()

    def lose(self) -> None:
        self.lost = True
        self.read()

    def keep_utf8(self) -> None:
        self._socket._to_app.keep_utf8()

    def count_unread(self, count: Callable[[int], None] | None) -> None:
        if self._count is not None:
            self._count(-self._unread)
        self._unread = 0
        self._count = count

    def reads_ahead(self, size: int) -> None:
        """uvicorn holds this many bytes more of what the peer sends. A message
        that the app takes goes out of them."""
        self._unread += size
        self._count(size)

    def took(self, size: int) -> None:
        if self._unread:
            self.reads_ahead(-min(size, self._unread))

    async def left(self) -> None:
        await self._socket._to_app.disconnected.wait()

    async def peek(self) -> dict:
        return await self._socket._to_app.peek()

    async def sent(self, *, closing: bool = False) -> None:
        await self.reading.wait()

    def abort(self) -> None:
        self._socket.leave(1006)


class AsgiSocket:
    """One WebSocket client driven straight through the ASGI app."""

    def __init__(self, app, path: str, *, headers=(), send_gate: asyncio.Event | None = None) -> None:
        self._to_app = _MessageQueue()
        self._from_app: asyncio.Queue[dict] = asyncio.Queue()
        self.connection = FakeConnection(self)
        target, _, query = path.partition("?")
        names = {name.lower() for name, _ in headers}
        defaults = [] if "host" in names else [("host", "testserver")]
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "wss",
            "server": ("testserver", 443),
            "client": ("203.0.113.9", 50000),
            "root_path": "",
            "path": target,
            "raw_path": target.encode(),
            "query_string": query.encode(),
            "headers": [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in (*defaults, *headers)
            ],
            "subprotocols": [],
            "extensions": {"websocket.http.response": {}, CONNECTION: self.connection},
        }
        self._to_app.put_nowait({"type": "websocket.connect"})
        # While the gate is closed, the app's send of a message waits, as it
        # does once the write buffer is full.
        self._send_gate = send_gate
        self.task = asyncio.create_task(app(scope, self._receive, self._send))
        self.close_code: int | None = None

    async def _receive(self) -> dict:
        message = await self._to_app.get()
        self.connection.took(len(message.get("bytes") or b""))
        return message

    async def _send(self, message: dict) -> None:
        if self._send_gate is not None and message["type"] == "websocket.send":
            await self._send_gate.wait()
        if self.connection.lost:
            raise OSError("the connection is lost")
        if message["type"] == "websocket.send":
            self.connection.wrote(message)
        await self._from_app.put(message)

    async def next(self) -> dict:
        message = await asyncio.wait_for(self._from_app.get(), timeout=5)
        if message["type"] == "websocket.close":
            self.close_code = message.get("code", 1000)
        return message

    def pending(self) -> list[dict]:
        out = []
        while not self._from_app.empty():
            out.append(self._from_app.get_nowait())
        return out

    def send_text(self, text: str) -> None:
        self._to_app.put_nowait({"type": "websocket.receive", "text": text})

    def send_bytes(self, data: bytes) -> None:
        self._to_app.put_nowait({"type": "websocket.receive", "bytes": data})

    def send_close(self) -> None:
        """A Close frame of the peer, whose connection stays open."""
        self._to_app.put_nowait({"type": "websocket.disconnect", "code": 1000})

    def leave(self, code: int = 1000) -> None:
        """The connection is gone."""
        self.connection.lose()
        self._to_app.put_nowait({"type": "websocket.disconnect", "code": code})

    async def closed(self) -> int | None:
        """The close code the app ends this socket with."""
        while True:
            message = await self.next()
            if message["type"] == "websocket.close":
                return self.close_code

    async def ended(self) -> None:
        done, _ = await asyncio.wait({self.task}, timeout=5)
        assert done, "the app still serves this socket"
        with contextlib.suppress(Exception):
            await self.task


class FakeAgent(AsgiSocket):
    """The agent's end of ``/ws/agent-preview``. While ``reading`` is clear it
    takes no message from its socket, and what it sends still arrives. With
    ``holds_close`` a close waits for ``reading`` too. The real agent answers the
    END of a WebSocket once the dev server has all messages; without
    ``answers_end`` the test does that."""

    def __init__(self, app) -> None:
        self.reading = asyncio.Event()
        self.reading.set()
        self.holds_close = False
        self.answers_end = True
        self._websockets: set[int] = set()
        self.bytes_in = 0
        self.bytes_out = 0
        super().__init__(app, "/ws/agent-preview", send_gate=self.reading)
        self.frames: list[tuple[int, int, bytes]] = []
        self._credit: dict[int, int] = {}

    async def _send(self, message: dict) -> None:
        if self.holds_close and message["type"] == "websocket.close":
            await self.reading.wait()
        await super()._send(message)
        if message["type"] == "websocket.send":
            self.bytes_in += len(message.get("bytes") or message.get("text", "").encode())
        if self.answers_end and message.get("bytes"):
            kind, stream_id, _ = decode_frame(message["bytes"])
            if kind == END and stream_id in self._websockets:
                self.send_frame(END, stream_id)

    def send_text(self, text: str) -> None:
        self.bytes_out += len(text.encode())
        super().send_text(text)

    def send_bytes(self, data: bytes) -> None:
        self.bytes_out += len(data)
        super().send_bytes(data)

    async def auth(self, agent_id: str, token: str, **extra: Any) -> dict:
        """The relay's answer to the auth message: ``auth_ok`` or a close."""
        first = await self.next()
        if first["type"] != "websocket.accept":
            return first
        self.send_text(json.dumps({
            "type": "auth",
            "agent_id": agent_id,
            "token": token,
            "protocol_version": PROTOCOL_VERSION,
            "capabilities": {"preview": True},
            **extra,
        }))
        return await self.next()

    def grants(self, *grants: tuple[str, str, Any]) -> None:
        self.send_text(json.dumps({
            "type": "grants",
            "grants": [{"grant_id": g, "label": label, "port": port} for g, label, port in grants],
        }))

    def send_frame(self, frame_type: int, stream_id: int, payload: bytes = b"") -> None:
        self.send_bytes(encode_frame(frame_type, stream_id, payload))

    def _record(self, message: dict) -> tuple[int, int, bytes] | None:
        data = message.get("bytes")
        if data is None:
            return None
        frame = decode_frame(data)
        self.frames.append(frame)
        if frame[0] == WINDOW:
            self._credit[frame[1]] = (
                self._credit.get(frame[1], INITIAL_WINDOW) + decode_window(frame[2])
            )
        return frame

    async def frame(self, frame_type: int | None = None) -> tuple[int, int, bytes]:
        """The next stream frame (of ``frame_type``); pings are skipped."""
        while True:
            message = await self.next()
            if message["type"] == "websocket.close":
                raise AssertionError(f"preview socket closed with {self.close_code}")
            frame = self._record(message)
            if frame is not None and (frame_type is None or frame[0] == frame_type):
                return frame

    def drain(self) -> list[tuple[int, int, bytes]]:
        """Every frame the relay queued so far, without waiting."""
        seen = []
        for message in self.pending():
            if message["type"] == "websocket.close":
                self.close_code = message.get("code", 1000)
            frame = self._record(message)
            if frame is not None:
                seen.append(frame)
        return seen

    async def opened(self) -> tuple[int, dict]:
        _, stream_id, payload = await self.frame(OPEN)
        return stream_id, orjson.loads(payload)

    def head(self, stream_id: int, status: int = 200, headers=(), subprotocol=None) -> None:
        body: dict[str, Any] = {"status": status, "headers": [list(h) for h in headers]}
        if status == 101:
            body["subprotocol"] = subprotocol
            self._websockets.add(stream_id)
        self.send_frame(HEAD, stream_id, orjson.dumps(body))

    async def body(self, stream_id: int, data: bytes) -> None:
        """``DATA`` frames within the relay's credit, as the agent sends them."""
        for offset in range(0, len(data), MAX_DATA):
            piece = data[offset:offset + MAX_DATA]
            while self._credit.get(stream_id, INITIAL_WINDOW) < len(piece):
                await self.frame(WINDOW)
            self._credit[stream_id] = self._credit.get(stream_id, INITIAL_WINDOW) - len(piece)
            self.send_frame(DATA, stream_id, piece)

    async def message(self, stream_id: int, data: bytes, *, last: bool = True) -> None:
        """A WebSocket message of the dev server, within the relay's credit.
        Without ``last`` more of it is still to come."""
        step = MAX_DATA - 1
        for offset in range(0, len(data), step):
            flags = WS_LAST if last and offset + step >= len(data) else 0
            await self.body(stream_id, bytes([flags]) + data[offset:offset + step])

    async def messages(self, count: int) -> list[tuple[int, bytes]]:
        """The next ``count`` whole messages of the browsers, each with its
        stream. The credit of each frame goes back, as for a dev server that
        reads."""
        parts: dict[int, list[bytes]] = {}
        whole: list[tuple[int, bytes]] = []
        while len(whole) < count:
            _, stream_id, payload = await self.frame(DATA)
            self.send_frame(WINDOW, stream_id, encode_window(len(payload)))
            parts.setdefault(stream_id, []).append(payload[1:])
            if payload[0] & WS_LAST:
                whole.append((stream_id, b"".join(parts.pop(stream_id))))
        return whole

    async def respond(self, stream_id: int, status: int = 200, headers=(), data: bytes = b"") -> None:
        self.head(stream_id, status, headers)
        await self.body(stream_id, data)
        self.send_frame(END, stream_id)

    async def request_body(self, stream_id: int) -> bytes:
        """The request body of a stream, up to its ``END``."""
        received = b""
        while True:
            frame_type, sid, payload = await self.frame()
            if sid != stream_id:
                continue
            if frame_type == END:
                return received
            if frame_type == DATA:
                received += payload
            if frame_type == RESET:
                raise AssertionError(f"stream reset: {payload!r}")

    def opens(self) -> list[tuple[int, int, bytes]]:
        return [f for f in self.frames if f[0] == OPEN]

    def resets(self, stream_id: int) -> list[dict]:
        self.drain()
        return [orjson.loads(f[2]) for f in self.frames if f[0] == RESET and f[1] == stream_id]


class Page:
    """One browser request to a preview host, as one ASGI HTTP call. Like
    uvicorn, it reports a disconnect to the app once the response is complete.

    With ``log_like_uvicorn`` it writes the lines uvicorn writes from inside
    its ``send`` and after a failed app call; both run in the request's task.
    """

    def __init__(
        self,
        app,
        target: str = "/",
        *,
        method: str = "GET",
        host: str,
        headers=(),
        body: list[bytes] | None = None,
        log_like_uvicorn: bool = False,
    ) -> None:
        path, _, query = target.partition("?")
        self._body = list(body or [])
        self._left = asyncio.Event()
        self._log = log_like_uvicorn
        self._target = target
        self.method = method
        self.status: int | None = None
        self.headers: list[tuple[str, str]] = []
        self.body = b""
        self.complete = False
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "server": ("testserver", 443),
            "client": ("203.0.113.9", 50000),
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "headers": [
                (b"host", host.encode()),
                *((n.lower().encode("latin-1"), v.encode("latin-1")) for n, v in headers),
            ],
        }
        self.task = asyncio.create_task(self._run(app, scope))

    async def _run(self, app, scope) -> None:
        try:
            await app(scope, self._receive, self._send)
        except Exception:
            if self._log:
                logging.getLogger("uvicorn.error").exception("Exception in ASGI application\n")
            raise

    async def _receive(self) -> dict:
        if self._body:
            chunk = self._body.pop(0)
            return {"type": "http.request", "body": chunk, "more_body": bool(self._body)}
        await self._left.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = [
                (k.decode("latin-1"), v.decode("latin-1")) for k, v in message["headers"]
            ]
            if self._log:
                logging.getLogger("uvicorn.access").info(
                    '%s - "%s %s HTTP/%s" %d', "203.0.113.9:50000", self.method,
                    self._target, "1.1", self.status,
                )
        elif message["type"] == "http.response.body":
            self.body += message.get("body", b"")
            if not message.get("more_body", False):
                self.complete = True
                self._left.set()

    def leave(self) -> None:
        """The browser closes the connection."""
        self._left.set()

    async def response(self) -> "Page":
        await asyncio.wait_for(self.task, timeout=5)
        return self

    def header(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name]


def _mock_ws() -> MagicMock:
    ws = MagicMock()
    ws.close = AsyncMock()
    return ws


async def _tunnel(app, agent_id: str, *, preview: bool = True):
    """A live tunnel in routing, as after an ``auth`` that offered ``preview``."""
    conn = app.state.routing.register_agent(agent_id, _mock_ws())
    conn.owner_user_id = await app.state.db.get_agent_owner(agent_id)
    conn.protocol_version = PROTOCOL_VERSION
    conn.preview = preview
    return conn


def _pass(
    user_id: str,
    agent_id: str,
    *,
    grant: str = GRANT,
    label: str,
    device: str = DEVICE,
    token_iat: int | None = None,
    key: bytes | None = None,
    now: int | None = None,
) -> str:
    """A preview cookie value as the relay signs it."""
    iat = int(time.time()) - 60 if token_iat is None else token_iat
    return mint_pass(
        signing_key(TEST_JWT_SECRET) if key is None else key,
        PreviewPass(user_id, device, agent_id, grant, label, iat),
        now=now,
    )


def _cookie(value: str, name: str = COOKIE) -> tuple[str, str]:
    return ("cookie", f"theme=dark; {name}={value}; other=1")


# Fixtures -------------------------------------------------------------------


@pytest.fixture
def config(config):
    """The shared config with previews on."""
    return dataclasses.replace(config, preview_enabled=True, preview_domain=DOMAIN)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    """Pins the service clock and the UTC day of the byte counts."""
    pinned = Clock()
    monkeypatch.setattr(service_module, "time", pinned)
    monkeypatch.setattr(usage_module, "today", lambda: DAY)
    return pinned


@pytest.fixture
def install(app, config, clock):
    """Build the preview service from the config (keyword arguments override
    config fields) and wire it into the app, as the lifespan does."""

    def _install(**overrides) -> PreviewService:
        service = PreviewService.from_config(
            app.state.db, app.state.routing, dataclasses.replace(config, **overrides)
        )
        app.state.preview_service = service
        return service

    return _install


@pytest.fixture
def service(install) -> PreviewService:
    return install()


@pytest.fixture
async def other_user(db) -> str:
    return await db.create_user(email="other@test.local", password_hash="h")


@dataclasses.dataclass
class Live:
    """An online agent of the viewer with one open grant, announced on LABEL."""

    agent: FakeAgent
    agent_id: str
    token: str
    user_id: str
    conn: Any
    value: str
    app: Any
    # The host label of the grant: derived from the agent and LABEL.
    label: str

    @property
    def cookie(self) -> tuple[str, str]:
        return _cookie(self.value)

    @property
    def host(self) -> str:
        return f"{self.label}.{DOMAIN}"

    @property
    def origin(self) -> str:
        return f"https://{self.host}"

    def page(self, target: str = "/", **kwargs) -> "Page":
        """A browser request to this preview's host (or ``host``)."""
        kwargs.setdefault("host", self.host)
        return Page(self.app, target, **kwargs)


async def _connect(app, agent_id: str, token: str) -> FakeAgent:
    agent = FakeAgent(app)
    reply = await agent.auth(agent_id, token)
    assert json.loads(reply["text"]) == {"type": "auth_ok"}
    return agent


async def _refused_socket(app, agent_id: str, token: str) -> int:
    """Dial a preview socket that the relay does not take; its close code."""
    agent = FakeAgent(app)
    reply = await agent.auth(agent_id, token)
    assert reply["type"] == "websocket.close"
    await agent.ended()
    return reply["code"]


async def _go_live(app, agent_id: str, token: str, user_id: str) -> Live:
    service = app.state.preview_service
    conn = await _tunnel(app, agent_id)
    agent = await _connect(app, agent_id, token)
    agent.grants((GRANT, LABEL, PORT))
    label = service.host_label(agent_id, LABEL)
    await _until(lambda: service.grant_for_label(label) is not None, "the grant")
    return Live(
        agent, agent_id, token, user_id, conn,
        _pass(user_id, agent_id, label=label), app, label,
    )


@pytest.fixture
async def live(app, service, registered_agent, viewer_user) -> Live:
    state = await _go_live(app, *registered_agent, viewer_user["id"])
    yield state
    state.agent.leave()
    await state.agent.ended()


@pytest.fixture
async def more_live(app, db):
    """Put one more agent online for a user, on the service in use."""
    started: list[Live] = []

    async def _start(user_id: str) -> Live:
        agent_id, token = await db.register_agent("one-more-pc", user_id)
        started.append(await _go_live(app, agent_id, token, user_id))
        return started[-1]

    yield _start
    for state in started:
        state.agent.leave()
        await state.agent.ended()


@pytest.fixture
async def loop_time(monkeypatch) -> LoopTime:
    """Skips the waits of the relay's own timers."""
    loop = asyncio.get_running_loop()
    moved = LoopTime(loop)
    monkeypatch.setattr(loop, "time", moved)
    return moved


async def _mobile_token(app, agent_id: str, user_id: str, device: str = DEVICE) -> str:
    access, _refresh = await app.state.auth_service.create_mobile_tokens(device, agent_id, user_id)
    return access


async def _launch(client, app, live: Live, *, grant: str = GRANT, path: str | None = None, token=None):
    token = token or await _mobile_token(app, live.agent_id, live.user_id)
    return await client.post(
        f"/api/preview/agents/{live.agent_id}/grants/{grant}/launch",
        json={"path": path},
        headers={"Authorization": f"Bearer {token}"},
    )


async def _reannounce(app, live: Live, service: PreviewService) -> None:
    """Move the live agent onto a freshly installed service."""
    live.agent.leave()
    await live.agent.ended()
    live.agent = await _connect(app, live.agent_id, live.token)
    live.agent.grants((GRANT, LABEL, PORT))
    await _until(lambda: service.grant_for_label(live.label) is not None, "the grant")


def _used(service: PreviewService) -> int:
    """The bytes that the service counted, of all accounts."""
    sample = service.sample()
    return sample["preview_bytes_in"] + sample["preview_bytes_out"]


async def _served(live: Live, page: Page, data: bytes = b"ok", headers=()) -> tuple[dict, Page]:
    """Answer the page's stream on the agent; the OPEN and the response."""
    stream_id, request = await live.agent.opened()
    await live.agent.respond(stream_id, 200, headers or (("content-type", "text/plain"),), data)
    return request, await page.response()


def _held(service: PreviewService) -> int:
    return service.sample()["preview_held_bytes"]


async def _refused_before_the_agent(live: Live, page: Page) -> Page:
    await page.response()
    await _idle()
    live.agent.drain()
    assert live.agent.opens() == []
    return page


def _websocket(app, live: Live, path: str = "/hmr", *, headers=()) -> AsgiSocket:
    """A browser WebSocket to the live preview."""
    return AsgiSocket(
        app, path, headers=[("host", live.host), ("origin", live.origin), live.cookie, *headers],
    )


async def _upgraded(app, live: Live, path: str) -> tuple[AsgiSocket, int]:
    """A browser WebSocket on the live preview that the dev server accepted."""
    browser = _websocket(app, live, path)
    stream_id, _ = await live.agent.opened()
    live.agent.head(stream_id, 101)
    assert (await browser.next())["type"] == "websocket.accept"
    return browser, stream_id


async def _real_tunnel(app, agent_id: str, token: str) -> AsgiSocket:
    """``/ws/agent-tunnel`` with an ``auth`` that offers ``preview``."""
    tunnel = AsgiSocket(app, "/ws/agent-tunnel")
    assert (await tunnel.next())["type"] == "websocket.accept"
    tunnel.send_text(json.dumps({
        "type": "auth", "agent_id": agent_id, "token": token,
        "protocol_version": PROTOCOL_VERSION, "capabilities": {"preview": True},
    }))
    while True:
        message = await tunnel.next()
        text = message.get("text")
        if text and json.loads(text).get("type") == "auth_ok":
            assert json.loads(text)["capabilities"] == {
                "plaintext_streams": True, "rich_answers": True,
                "preview": True, "preview_strict": True,
            }
            return tunnel


# The switch -------------------------------------------------------------------


class TestSwitchOff:
    """PREVIEW_ENABLED=false with a PREVIEW_DOMAIN still set: the operator's
    kill switch. Old agents and apps see the relay as before."""

    @pytest.fixture
    def config(self, config):
        return dataclasses.replace(config, preview_enabled=False)

    async def test_no_capability_is_offered_and_both_routes_refuse(
        self, app, client, service, registered_agent, viewer_user
    ):
        agent_id, token = registered_agent
        tunnel = AsgiSocket(app, "/ws/agent-tunnel")
        assert (await tunnel.next())["type"] == "websocket.accept"
        tunnel.send_text(json.dumps({
            "type": "auth", "agent_id": agent_id, "token": token,
            "protocol_version": PROTOCOL_VERSION, "capabilities": {"preview": True},
        }))
        auth_ok = json.loads((await tunnel.next())["text"])
        version = (await client.get("/api/version")).json()
        access = await _mobile_token(app, agent_id, viewer_user["id"])

        agent = FakeAgent(app)
        refused = await agent.auth(agent_id, token)
        launch = await client.post(
            f"/api/preview/agents/{agent_id}/grants/{GRANT}/launch",
            json={"path": None},
            headers={"Authorization": f"Bearer {access}"},
        )

        assert auth_ok["capabilities"] == {"plaintext_streams": True, "rich_answers": True}
        assert version["capabilities"] == {"rich_answers": True}
        # Closed before accept: uvicorn answers the handshake with 403.
        assert refused["type"] == "websocket.close"
        assert refused["code"] == 1008
        assert launch.status_code == 403
        assert launch.json()["detail"]["code"] == "preview_disabled"
        tunnel.leave()
        await tunnel.ended()

    async def test_preview_hosts_answer_404(self, app, service):
        page = await Page(app, "/", host=f"{LABEL}.{DOMAIN}").response()

        assert page.status == 404


async def test_the_version_route_offers_previews_when_they_are_on(client, service):
    golden = _golden_case("agent/VersionInfoResponse", "relay_preview_capability")

    assert (await client.get("/api/version")).json()["capabilities"] == golden["capabilities"]


# Golden fixtures shared with the clients ------------------------------------------

# Resolved from this file, never the CWD.
_FIXTURE_DIR = Path(__file__).resolve().parents[2] / "tests" / "protocol_fixtures" / "dto"


def _golden(path: str) -> list[dict]:
    doc = json.loads((_FIXTURE_DIR / f"{path}.json").read_text(encoding="utf-8"))
    assert doc["type"] == path.rsplit("/", 1)[-1]
    assert doc["cases"], f"{path} has no cases — the golden would assert nothing"
    return doc["cases"]


def _golden_case(path: str, name: str) -> dict:
    [wire] = [case["wire"] for case in _golden(path) if case["name"] == name]
    return wire


@pytest.mark.parametrize(
    ("model", "case"),
    [
        pytest.param(model, case, id=f"{model.__name__}:{case['name']}")
        for model in (PreviewLaunchRequest, PreviewLaunchResponse)
        for case in _golden(f"central/{model.__name__}")
    ],
)
def test_launch_goldens_round_trip_through_the_route_models(model, case):
    assert model.model_validate(case["wire"]).model_dump(mode="json") == case["wire"]


# The preview socket -------------------------------------------------------------


class TestPreviewSocket:
    @pytest.mark.parametrize(
        ("setup", "code"),
        [
            ("no tunnel", 4012),
            ("tunnel without preview", 4012),
            ("tunnel without an owner", 4012),
            ("tunnel gone during the checks", 4012),
            ("wrong token", 4001),
            ("first message not auth", 4001),
            ("auth over 64 KiB", 4001),
        ],
    )
    async def test_the_socket_is_refused(
        self, app, service, registered_agent, monkeypatch, setup, code
    ):
        agent_id, token = registered_agent
        if setup == "tunnel without an owner":
            (await _tunnel(app, agent_id)).owner_user_id = None
        elif setup == "tunnel gone during the checks":
            old = await _tunnel(app, agent_id)
            owner_refusal = service.owner_refusal

            async def slow_refusal(user_id: str) -> str | None:
                refusal = await owner_refusal(user_id)
                app.state.routing.unregister_agent(agent_id, old.conn_id)
                await _tunnel(app, agent_id)
                return refusal

            monkeypatch.setattr(service, "owner_refusal", slow_refusal)
        elif setup == "tunnel without preview":
            await _tunnel(app, agent_id, preview=False)
        elif setup != "no tunnel":
            await _tunnel(app, agent_id)
        agent = FakeAgent(app)
        if setup == "first message not auth":
            assert (await agent.next())["type"] == "websocket.accept"
            agent.send_text(json.dumps({"type": "grants", "grants": []}))
            reply = await agent.next()
        elif setup == "auth over 64 KiB":
            reply = await agent.auth(agent_id, token, pad="x" * socket_module.MAX_AGENT_TEXT)
        else:
            reply = await agent.auth(agent_id, "wrong" if setup == "wrong token" else token)

        assert reply["type"] == "websocket.close"
        assert reply["code"] == code
        assert service.sample()["preview_sockets"] == 0
        await agent.ended()

    async def test_a_new_socket_replaces_the_old_one_and_outlives_its_close(
        self, app, live, service
    ):
        newer = await _connect(app, live.agent_id, live.token)

        assert await live.agent.closed() == 4011
        # Late grants of the replaced socket are ignored; the list it
        # announced stays until the newer socket announces its own.
        live.agent.grants((GRANT, OTHER_LABEL, PORT))
        await _idle()
        assert service.grant_for_label(service.host_label(live.agent_id, OTHER_LABEL)) is None
        assert service.grant_for_label(live.label) is not None
        await live.agent.ended()

        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await newer.opened()
        await newer.respond(stream_id, 200, (("content-type", "text/plain"),), b"via the newer socket")
        assert (await page.response()).body == b"via the newer socket"
        assert service.sample()["preview_sockets"] == 1
        newer.leave()
        await newer.ended()

    @pytest.mark.parametrize(
        ("event", "code", "grants_kept"),
        [("strict", 4013, False), ("tunnel closed", 4012, False), ("new tunnel", 4012, True)],
    )
    async def test_the_tunnel_owns_its_preview_socket(
        self, app, service, registered_agent, event, code, grants_kept
    ):
        agent_id, token = registered_agent
        tunnel = await _real_tunnel(app, agent_id, token)
        agent = await _connect(app, agent_id, token)
        agent.grants((GRANT, LABEL, PORT))
        label = service.host_label(agent_id, LABEL)
        await _until(lambda: service.grant_for_label(label) is not None, "the grant")

        newer = None
        if event == "strict":
            tunnel.send_bytes(encode(
                CH_CONTROL, "", json.dumps({"type": "secure_mode", "strict": True}).encode()
            ))
        elif event == "tunnel closed":
            tunnel.leave()
        else:
            newer = await _real_tunnel(app, agent_id, token)

        assert await agent.closed() == code
        await agent.ended()
        assert (service.grant_for_label(label) is not None) is grants_kept
        # A gone tunnel takes no new preview socket; a new one does, and so does
        # a strict one: only the agent knows whether its user allows previews.
        again = FakeAgent(app)
        reply = await again.auth(agent_id, token)
        if event == "tunnel closed":
            assert reply["code"] == 4012
        else:
            assert json.loads(reply["text"]) == {"type": "auth_ok"}
            again.leave()
        await again.ended()
        for socket in (tunnel, newer):
            if socket is not None:
                socket.leave()
                await socket.ended()

    async def test_ninety_seconds_of_silence_close_the_socket(
        self, app, service, registered_agent, monkeypatch
    ):
        clock = Clock()
        monkeypatch.setattr(socket_module, "time", clock)
        monkeypatch.setattr(socket_module, "_WATCH_STEP", 0)
        agent_id, token = registered_agent
        await _tunnel(app, agent_id)
        agent = await _connect(app, agent_id, token)

        clock.advance(socket_module.SILENCE_TIMEOUT - 10)
        agent.send_text(json.dumps({"type": "pong"}))
        await _idle()
        clock.advance(socket_module.SILENCE_TIMEOUT - 10)
        await _idle()
        assert not agent.task.done()
        assert [m for m in agent.pending() if m["type"] == "websocket.close"] == []

        clock.advance(11)
        assert await agent.closed() == 1011
        await agent.ended()
        assert service.sample()["preview_sockets"] == 0

    @pytest.mark.parametrize(
        "message",
        [
            encode_frame(OPEN, 1, b"{}"),
            encode_frame(99, 1),
            b"",
            b"\x02\x00\x00\x00",
            encode_frame(DATA, 0, b"x"),
            encode_frame(RESET, 2, b'{"code": "cancelled"}'),
            encode_frame(DATA, 2, b"x" * socket_module.MAX_AGENT_MESSAGE),
            "not json",
            '["grants"]',
            "[" * 60_000,
            json.dumps({"type": "pong", "pad": "x" * socket_module.MAX_AGENT_TEXT}),
            json.dumps({"type": "pong", "pad": "\u00e9" * 40_000}, ensure_ascii=False),
        ],
        ids=[
            "OPEN", "unknown type", "empty frame", "4 bytes", "stream 0", "unused stream",
            "unused stream in a large frame", "text that is no JSON", "a JSON list",
            "deep JSON", "text over 64 KiB", "text over 64 KiB in UTF-8",
        ],
    )
    async def test_a_message_that_no_correct_agent_sends_closes_the_socket(
        self, app, live, service, message
    ):
        page = live.page("/", headers=[live.cookie])
        assert (await live.agent.opened())[0] == 1

        if isinstance(message, bytes):
            live.agent.send_bytes(message)
        else:
            live.agent.send_text(message)

        assert await live.agent.closed() == 1008
        assert (await page.response()).status == 503
        await live.agent.ended()
        sample = service.sample()
        assert (sample["preview_violations"], sample["preview_sockets"]) == (1, 0)
        assert _used(service) == live.agent.bytes_in + live.agent.bytes_out
        # The agent can dial again.
        live.agent = await _connect(app, live.agent_id, live.token)
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"

    async def test_text_of_64_kib_and_unknown_kinds_of_it_are_legal(self, app, live, service):
        pad = socket_module.MAX_AGENT_TEXT - len(json.dumps({"type": "later", "pad": ""}))
        live.agent.send_text(json.dumps({"type": "later", "pad": "x" * pad}))
        live.agent.send_text("{}")

        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.body == b"ok"
        assert service.sample()["preview_violations"] == 0


# Grants -------------------------------------------------------------------------


class TestGrants:
    async def test_only_valid_grants_count(self, app, live, service, db, other_user):
        other_agent, other_token = await db.register_agent("other-pc", other_user)
        await _tunnel(app, other_agent)
        other = await _connect(app, other_agent, other_token)
        invalid = [
            ("upper", "C" * 26, 3000),
            ("short", "c" * 25, 3000),
            ("port-zero", "d" * 26, 0),
            ("port-high", "e" * 26, 65536),
            ("port-bool", "f" * 26, True),
            ("bad id!", "g" * 26, 3000),
            ("label-newline", "h" * 26 + "\n", 3000),
            ("id-newline\n", "i" * 26, 3000),
        ]
        # Two lists: the relay reads the first 8 entries of each.
        for good, part in ((OTHER_LABEL, invalid[:4]), ("z" * 26, invalid[4:])):
            other.grants(*part, ("ok", good, 3000))
            ok = service.host_label(other_agent, good)
            await _until(lambda: service.grant_for_label(ok) is not None, "the grant")

            assert service.grant_for_label(ok).grant_id == "ok"
            for _, label, _ in part:
                assert service.grant_for_label(service.host_label(other_agent, label)) is None
        other.leave()
        await other.ended()

    async def test_the_first_eight_grants_of_a_longer_list_count(self, app, live, service):
        labels = [letter * 26 for letter in "cdefghijkl"]
        live.agent.grants(*((f"grant-{label[0]}", label, PORT) for label in labels))
        hosts = [service.host_label(live.agent_id, label) for label in labels]
        await _until(lambda: service.grant_for_label(hosts[0]) is not None, "the new list")

        assert [service.grant_for_label(host) is not None for host in hosts] == [True] * 8 + [False] * 2

    async def test_a_preview_host_belongs_to_one_agent(
        self, app, live, service, install, db, other_user
    ):
        """Two agents that announce the same label get different hosts, and
        the pass of one opens nothing on the other's host. An agent that
        announces its label again, also to a restarted relay, keeps its host,
        so its pass stays good."""
        other_agent, other_token = await db.register_agent("other-pc", other_user)
        await _tunnel(app, other_agent)
        other = await _connect(app, other_agent, other_token)
        other.grants((GRANT, LABEL, PORT))
        other_label = service.host_label(other_agent, LABEL)
        await _until(lambda: service.grant_for_label(other_label) is not None, "the grant")
        other_host = f"{other_label}.{DOMAIN}"
        other_cookie = _cookie(_pass(other_user, other_agent, label=other_label))

        assert other_label != live.label
        assert host_module.LABEL_RE.fullmatch(other_label)
        assert host_module.LABEL_RE.fullmatch(live.label)
        assert service.grant_for_label(live.label).agent_id == live.agent_id
        assert service.grant_for_label(other_label).agent_id == other_agent
        mine_there = await _refused_before_the_agent(
            live, live.page("/", host=other_host, headers=[live.cookie])
        )
        theirs_here = await _refused_before_the_agent(live, live.page("/", headers=[other_cookie]))
        assert (mine_there.status, theirs_here.status) == (403, 403)
        assert [f for f in other.drain() if f[0] == OPEN] == []
        # The other pass is a good one: on its own host it opens a stream.
        theirs = live.page("/", host=other_host, headers=[other_cookie])
        stream_id, _ = await other.opened()
        await other.respond(stream_id, 200, (), b"theirs")
        assert (await theirs.response()).body == b"theirs"

        await _reannounce(app, live, service)
        assert service.grant_for_label(live.label).agent_id == live.agent_id
        restarted = install()
        await _reannounce(app, live, restarted)
        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.status == 200
        other.leave()
        await other.ended()

    async def test_a_grant_that_leaves_the_list_ends_its_open_streams(self, app, live, service):
        page = live.page("/events", headers=[live.cookie])
        await live.agent.opened()

        live.agent.grants()
        await page.response()
        later = await live.page("/", headers=[live.cookie]).response()

        assert (page.status, later.status) == (403, 403)
        assert REOPEN_TEXT in page.body and REOPEN_TEXT in later.body
        live.agent.drain()
        assert len(live.agent.opens()) == 1


# Launch -------------------------------------------------------------------------


def _code(url: str) -> str:
    return parse_qs(urlsplit(url).query)["code"][0]


def _launch_post(app, code: str, *, host: str, fetch_site: str | None = "same-origin") -> Page:
    headers = [("content-type", "application/x-www-form-urlencoded")]
    if fetch_site is not None:
        headers.append(("sec-fetch-site", fetch_site))
    return Page(
        app, "/__mobaide/launch", method="POST", host=host,
        headers=headers, body=[f"code={code}".encode()],
    )


class TestLaunch:
    async def test_a_code_works_once_and_a_get_never_spends_it(self, app, client, live):
        response = await _launch(client, app, live, path="/app/?tab=1")
        assert response.status_code == 200
        body = response.json()
        assert body["expires_in"] == 60
        assert body["url"].startswith(f"{live.origin}/__mobaide/launch?code=")
        code = _code(body["url"])
        assert len(code) >= 43  # 256 bits, URL-safe base64

        for _ in range(2):
            shown = await live.page(f"/__mobaide/launch?code={code}").response()
            assert shown.status == 200
            assert b"<dd>test-agent</dd>" in shown.body
            assert f"<dd>{PORT}</dd>".encode() in shown.body
        cross = await _launch_post(app, code, host=live.host, fetch_site="cross-site").response()
        no_origin = await _launch_post(app, code, host=live.host, fetch_site=None).response()
        spent = await _launch_post(app, code, host=live.host).response()
        again = await _launch_post(app, code, host=live.host).response()

        assert (cross.status, no_origin.status) == (403, 403)
        assert spent.status == 303
        assert spent.header("location") == ["/app/?tab=1"]
        (set_cookie,) = spent.header("set-cookie")
        name_value, *attributes = [part.strip() for part in set_cookie.split(";")]
        assert name_value.startswith(f"{COOKIE}=")
        assert set(attributes) == {
            "Path=/", f"Max-Age={COOKIE_MAX_AGE}", "HttpOnly", "SameSite=Lax", "Secure",
        }
        assert again.status == 403 and REOPEN_TEXT in again.body
        assert (await live.page(f"/__mobaide/launch?code={code}").response()).status == 403

        page = live.page("/app/?tab=1", headers=[("cookie", name_value)])
        request, served = await _served(live, page)
        assert served.status == 200
        assert request["target"] == "/app/?tab=1"

    def test_the_launch_page_escapes_the_computer_name(self):
        page = pages.render_launch(port=PORT, computer_name="<img src=x>&co", code="c").decode()

        assert "<dd>&lt;img src=x&gt;&amp;co</dd>" in page
        assert "<img" not in page

    async def test_a_code_lives_60_seconds_and_only_on_its_own_label(
        self, app, client, live, clock
    ):
        code = _code((await _launch(client, app, live)).json()["url"])

        elsewhere = await _launch_post(app, code, host=f"{OTHER_LABEL}.{DOMAIN}").response()
        clock.advance(service_module.LAUNCH_CODE_SECONDS)
        expired = await live.page(f"/__mobaide/launch?code={code}").response()
        too_late = await _launch_post(app, code, host=live.host).response()

        assert (elsewhere.status, expired.status, too_late.status) == (403, 403, 403)
        assert elsewhere.header("set-cookie") == too_late.header("set-cookie") == []

    async def test_the_launch_waits_for_the_grant_announcement(self, app, client, live, service):
        pending = asyncio.create_task(_launch(client, app, live, grant=OTHER_GRANT))
        await _idle()
        assert not pending.done()

        live.agent.grants((GRANT, LABEL, PORT), (OTHER_GRANT, OTHER_LABEL, 8080))
        response = await asyncio.wait_for(pending, timeout=5)

        assert response.status_code == 200
        assert response.json()["url"].startswith(
            f"https://{service.host_label(live.agent_id, OTHER_LABEL)}.{DOMAIN}/"
        )

    async def test_a_tunnel_that_closes_during_the_wait_is_offline(
        self, app, client, live, service, loop_time
    ):
        pending = asyncio.create_task(_launch(client, app, live, grant=OTHER_GRANT))
        await _until(lambda: live.agent_id in service._changed, "the wait")
        app.state.routing.unregister_agent(live.agent_id, live.conn.conn_id)
        service.on_tunnel_closed(live.agent_id, live.conn.conn_id)
        await _idle()
        await loop_time.advance(service_module.LAUNCH_GRANT_WAIT_SECONDS)

        response = await asyncio.wait_for(pending, timeout=5)
        assert (response.status_code, response.json()["detail"]["code"]) == (409, "agent_offline")

    @pytest.mark.parametrize(
        ("case", "status", "code"),
        [
            ("unknown grant", 404, "grant_not_found"),
            ("agent offline", 409, "agent_offline"),
            ("no preview socket", 409, "preview_connecting"),
            ("grant made while the socket is down", 409, "preview_connecting"),
            ("grant closed on a live socket", 404, "grant_not_found"),
            ("blocked account", 403, "preview_disabled"),
            ("token of another agent", 403, "forbidden"),
            ("agent of another owner", 403, "forbidden"),
            ("path with two slashes", 422, "invalid_path"),
            ("path with a backslash", 422, "invalid_path"),
            ("account budget used up", 429, "budget_exceeded"),
            ("relay budget used up", 429, "budget_exceeded"),
        ],
    )
    async def test_refusals(
        self, app, client, live, install, db, other_user, monkeypatch, case, status, code
    ):
        path = None
        token = None
        grant = GRANT
        if case == "unknown grant":
            monkeypatch.setattr(service_module, "LAUNCH_GRANT_WAIT_SECONDS", 0)
            grant = "nope"
        elif case == "agent offline":
            app.state.routing.unregister_agent(live.agent_id, live.conn.conn_id)
        elif case in ("no preview socket", "grant made while the socket is down"):
            monkeypatch.setattr(service_module, "LAUNCH_GRANT_WAIT_SECONDS", 0)
            live.agent.leave()
            await live.agent.ended()
            if case == "grant made while the socket is down":
                grant = OTHER_GRANT
        elif case == "grant closed on a live socket":
            monkeypatch.setattr(service_module, "LAUNCH_GRANT_WAIT_SECONDS", 0)
            service = app.state.preview_service
            live.agent.grants((OTHER_GRANT, OTHER_LABEL, PORT))
            await _until(lambda: service.grant_for_label(live.label) is None, "the closed grant")
        elif case == "blocked account":
            install(preview_blocked_emails=("viewer@test.local",))
        elif case == "token of another agent":
            second, _ = await db.register_agent("second-pc", live.user_id)
            token = await _mobile_token(app, second, live.user_id)
        elif case == "agent of another owner":
            await db.conn.execute(
                "UPDATE agents SET owner_user_id = ? WHERE agent_id = ?", (other_user, live.agent_id)
            )
            await db.conn.commit()
        elif case == "path with two slashes":
            path = "//evil.example/"
        elif case == "path with a backslash":
            path = "/\\evil.example/"
        elif case == "account budget used up":
            install(preview_user_daily_bytes=1000)
            await db.add_preview_usage([(live.user_id, DAY, 1000)])
        elif case == "relay budget used up":
            install(preview_global_daily_bytes=1000)
            await db.add_preview_usage([(other_user, DAY, 1000)])

        response = await _launch(client, app, live, grant=grant, path=path, token=token)

        assert response.status_code == status
        detail = response.json()["detail"]
        assert set(detail) == {"code", "message"}
        assert detail["code"] == code

    async def test_ten_launches_a_minute_per_account(self, app, client, live):
        statuses = [(await _launch(client, app, live)).status_code for _ in range(11)]

        assert statuses[:10] == [200] * 10
        assert statuses[10] == 429


# Admission ----------------------------------------------------------------------


class TestAdmission:
    @pytest.mark.parametrize(
        "case",
        [
            "no cookie",
            "garbage",
            "signed with the JWT secret itself",
            "older than 24 hours",
            "pass of another label",
            "pass of another account and agent",
            "pass of another account naming this agent",
            "cookie name without the __Host- prefix",
        ],
    )
    async def test_without_a_valid_pass_nothing_reaches_the_agent(
        self, app, live, service, db, other_user, case
    ):
        live.agent.grants((GRANT, LABEL, PORT), (OTHER_GRANT, OTHER_LABEL, PORT))
        other_grant_label = service.host_label(live.agent_id, OTHER_LABEL)
        await _until(lambda: service.grant_for_label(other_grant_label) is not None, "the grant")
        other_agent, _ = await db.register_agent("other-pc", other_user)
        # Online, so only the label can refuse the other account's own pass.
        await _tunnel(app, other_agent)
        headers = {
            "no cookie": [],
            "garbage": [_cookie("not-a-pass")],
            "signed with the JWT secret itself": [
                _cookie(_pass(live.user_id, live.agent_id, key=TEST_JWT_SECRET.encode(), label=live.label))
            ],
            "older than 24 hours": [
                _cookie(_pass(
                    live.user_id, live.agent_id, now=int(time.time()) - COOKIE_MAX_AGE - 1,
                    label=live.label,
                ))
            ],
            "pass of another label": [
                _cookie(_pass(live.user_id, live.agent_id, grant=OTHER_GRANT, label=other_grant_label))
            ],
            "pass of another account and agent": [
                _cookie(_pass(other_user, other_agent, label=live.label))
            ],
            "pass of another account naming this agent": [
                _cookie(_pass(other_user, live.agent_id, label=live.label))
            ],
            "cookie name without the __Host- prefix": [_cookie(live.value, name="mobaide_preview")],
        }[case]

        page = await _refused_before_the_agent(live, live.page("/", headers=headers))

        assert page.status == 403
        assert REOPEN_TEXT in page.body

    @pytest.mark.parametrize("change", ["device revoked", "owner changed", "strict mode"])
    async def test_access_ends_within_30_seconds(
        self, app, live, service, db, clock, other_user, change
    ):
        await db.upsert_mobile_device(device_id=DEVICE, user_id=live.user_id, name="Phone")
        _, first = await _served(live, live.page("/", headers=[live.cookie]))
        assert first.status == 200

        if change == "device revoked":
            assert await db.revoke_mobile_device(DEVICE, live.user_id)
        elif change == "owner changed":
            await db.conn.execute(
                "UPDATE agents SET owner_user_id = ? WHERE agent_id = ?", (other_user, live.agent_id)
            )
            await db.conn.commit()
        else:
            live.conn.strict_mode = True
            service.on_strict(live.agent_id)
        clock.advance(ACCESS_CACHE_SECONDS)

        page = live.page("/", headers=[live.cookie])
        await page.response()
        await _idle()
        live.agent.drain()
        assert page.status == 403
        assert len(live.agent.opens()) == 1

    async def test_a_strict_agent_that_dials_again_serves_its_preview(
        self, app, client, live, service
    ):
        live.conn.strict_mode = True
        service.on_strict(live.agent_id)
        assert await live.agent.closed() == 4013
        await live.agent.ended()
        again = await _connect(app, live.agent_id, live.token)
        again.grants((GRANT, LABEL, PORT))
        await _until(lambda: service.grant_for_label(live.label) is not None, "the grant")

        launch = await _launch(client, app, live)
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await again.opened()
        await again.respond(stream_id, 200, (("content-type", "text/plain"),), b"from a strict agent")

        assert launch.status_code == 200
        assert (await page.response()).body == b"from a strict agent"
        again.leave()
        await again.ended()

    async def test_an_open_websocket_ends_when_access_is_lost(
        self, app, live, db, clock, monkeypatch
    ):
        monkeypatch.setattr(host_module, "ACCESS_RECHECK_SECONDS", 0)
        await db.upsert_mobile_device(device_id=DEVICE, user_id=live.user_id, name="Phone")
        browser = AsgiSocket(app, "/hmr", headers=[("host", live.host), ("origin", live.origin), live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 101)
        assert (await browser.next())["type"] == "websocket.accept"

        assert await db.revoke_mobile_device(DEVICE, live.user_id)
        clock.advance(ACCESS_CACHE_SECONDS)

        assert await browser.closed() == 1008
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
        await browser.ended()

    async def test_the_recheck_of_an_open_websocket_does_not_wait_for_the_cache(
        self, app, live, service, db, clock, monkeypatch
    ):
        """The admission filled the 30 s account cache. The re-check of an
        open socket takes a cached result only while it is at most
        ACCESS_FRESH_SECONDS old, and a re-check that fails for another
        reason keeps the socket open."""
        monkeypatch.setattr(host_module, "ACCESS_RECHECK_SECONDS", 0)
        await db.upsert_mobile_device(device_id=DEVICE, user_id=live.user_id, name="Phone")
        check = service.check_access
        failed: list[bool] = []

        async def flaky_check(preview_pass, label, *, fresh=False):
            if fresh and len(failed) < 3:
                failed.append(fresh)
                raise RuntimeError("database is locked")
            return await check(preview_pass, label, fresh=fresh)

        monkeypatch.setattr(service, "check_access", flaky_check)
        browser, stream_id = await _upgraded(app, live, "/hmr")
        await _until(lambda: len(failed) == 3, "the failed re-checks")

        assert await db.revoke_mobile_device(DEVICE, live.user_id)
        clock.advance(service_module.ACCESS_FRESH_SECONDS)
        await _idle()
        assert browser.pending() == []
        clock.advance(0.5)

        assert await browser.closed() == 1008
        assert service_module.ACCESS_FRESH_SECONDS + 0.5 < ACCESS_CACHE_SECONDS
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        await browser.ended()

    @pytest.mark.parametrize(
        ("method", "headers", "allowed"),
        [
            ("GET", [("sec-fetch-site", "same-site"), ("sec-fetch-mode", "cors"), ("sec-fetch-dest", "empty")], False),
            ("GET", [("sec-fetch-site", "same-site"), ("sec-fetch-mode", "no-cors"), ("sec-fetch-dest", "script")], False),
            ("POST", [("sec-fetch-site", "same-site"), ("sec-fetch-mode", "navigate"), ("sec-fetch-dest", "document")], False),
            ("GET", [("sec-fetch-site", "cross-site"), ("sec-fetch-mode", "navigate"), ("sec-fetch-dest", "iframe")], False),
            ("GET", [("origin", f"https://{OTHER_LABEL}.{DOMAIN}")], False),
            ("POST", [("origin", "http://{host}")], False),
            ("GET", [("sec-fetch-site", "cross-site"), ("sec-fetch-mode", "navigate"), ("sec-fetch-dest", "document")], True),
            ("POST", [("sec-fetch-site", "same-origin"), ("sec-fetch-mode", "cors")], True),
            ("POST", [("origin", "https://{host}")], True),
            ("GET", [], True),
        ],
        ids=[
            "fetch from another preview",
            "script from another preview",
            "form post from another preview",
            "frame from another site",
            "foreign Origin without fetch metadata",
            "Origin of another scheme",
            "top-level navigation from another site",
            "same-origin fetch",
            "own Origin without fetch metadata",
            "no metadata and no Origin",
        ],
    )
    async def test_cross_site_requests_are_refused(self, app, live, method, headers, allowed):
        headers = [(name, value.format(host=live.host)) for name, value in headers]
        page = live.page("/api/data", method=method, headers=[live.cookie, *headers])
        if allowed:
            _, page = await _served(live, page)
            assert page.status == 200
        else:
            await _refused_before_the_agent(live, page)
            assert page.status == 403

    @pytest.mark.parametrize(
        "origin",
        [None, f"https://{OTHER_LABEL}.{DOMAIN}", "http://{host}", "https://evil.example", "https://{host}"],
        ids=["none", "another preview", "another scheme", "another site", "own origin"],
    )
    async def test_a_websocket_needs_the_preview_origin(self, app, live, origin):
        headers = [("host", live.host), live.cookie]
        if origin is not None:
            origin = origin.format(host=live.host)
            headers.append(("origin", origin))
        browser = AsgiSocket(app, "/hmr", headers=headers)
        if origin == live.origin:
            stream_id, request = await live.agent.opened()
            assert request["upgrade"] is True
            live.agent.head(stream_id, 101)
            assert (await browser.next())["type"] == "websocket.accept"
            browser.leave()
        else:
            refusal = await browser.next()
            assert refusal["type"] == "websocket.http.response.start"
            assert refusal["status"] == 403
            # uvicorn's sansio answer adds these three itself: one copy each.
            names = {name for name, _ in refusal["headers"]}
            assert names.isdisjoint({b"content-type", b"content-length", b"connection"})
            assert (await browser.next())["body"] == b""
            await _idle()
            live.agent.drain()
            assert live.agent.opens() == []
        await browser.ended()


# Forwarding ---------------------------------------------------------------------


class TestForwarding:
    async def test_the_dev_server_gets_no_relay_cookie_client_address_or_hop_header(self, app, live):
        page = live.page(
            "/src/main.ts?t=1&x=%20y",
            method="POST",
            headers=[
                live.cookie,
                ("user-agent", "test-browser"),
                ("accept", "*/*"),
                ("x-forwarded-for", "198.51.100.1"),
                ("x-forwarded-proto", "https"),
                ("x-forwarded-host", "evil.example"),
                ("forwarded", "for=198.51.100.1"),
                ("x-real-ip", "198.51.100.1"),
                ("cf-connecting-ip", "198.51.100.1"),
                ("cf-ray", "abc"),
                ("cdn-loop", "cloudflare"),
                ("true-client-ip", "198.51.100.1"),
                ("connection", "keep-alive, x-hop"),
                ("x-hop", "1"),
                ("keep-alive", "timeout=5"),
                ("te", "trailers"),
                ("transfer-encoding", "chunked"),
            ],
            body=[b"first,", b"second"],
        )
        stream_id, request = await live.agent.opened()
        received = await live.agent.request_body(stream_id)
        await live.agent.respond(stream_id, 204)
        await page.response()

        assert (request["grant_id"], request["method"], request["target"], request["upgrade"]) == (
            GRANT, "POST", "/src/main.ts?t=1&x=%20y", False,
        )
        assert sorted(map(tuple, request["headers"])) == sorted([
            ("user-agent", "test-browser"),
            ("accept", "*/*"),
            ("cookie", "theme=dark; other=1"),
            # A body without Content-Length: the agent reads it only with one
            # of the two headers.
            ("transfer-encoding", "chunked"),
        ])
        assert received == b"first,second"

    async def test_preview_responses_carry_the_preview_headers_and_none_of_the_app(
        self, app, client, live
    ):
        app_headers = {name.lower() for name in (await client.get("/api/version")).headers}
        page = live.page("/", headers=[live.cookie])
        _, page = await _served(live, page, b"<p>hi</p>", headers=(
            ("content-type", "text/html"),
            ("cache-control", "public, max-age=31536000"),
            ("CDN-Cache-Control", "max-age=60"),
            ("Cloudflare-CDN-Cache-Control", "max-age=60"),
            ("Surrogate-Control", "max-age=60"),
            ("referrer-policy", "unsafe-url"),
            ("x-robots-tag", "all"),
            ("set-cookie", f"{COOKIE}=forged; Path=/"),
            ("set-cookie", "mobaide_preview=forged"),
            ("set-cookie", "session=1; Domain=preview.test; Path=/"),
            ("set-cookie", "theme=2; path=/; domain=.Preview.Test; HttpOnly"),
            ("set-cookie", "note=domain=x; Path=/"),
            ("connection", "close"),
            ("keep-alive", "timeout=5"),
            ("server", "vite"),
            ("x-dev", "kept"),
        ))

        assert page.status == 200
        assert page.body == b"<p>hi</p>"
        assert page.header("cache-control") == ["private, no-store"]
        # Not no-referrer: a form POST of the page would carry "Origin: null".
        assert page.header("referrer-policy") == ["same-origin"]
        assert page.header("x-robots-tag") == ["noindex"]
        # Host-only: a Domain cookie would reach the user's other previews.
        assert page.header("set-cookie") == [
            "session=1; Path=/", "theme=2; path=/; HttpOnly", "note=domain=x; Path=/",
        ]
        assert page.header("x-dev") == ["kept"]
        names = {name.lower() for name, _ in page.headers}
        assert names & {"connection", "keep-alive", "server", "access-control-allow-origin"} == set()
        # A CDN reads these in place of Cache-Control.
        assert names & {
            "cdn-cache-control", "cloudflare-cdn-cache-control", "surrogate-control",
        } == set()
        product_only = app_headers - {
            "content-type", "content-length", "cache-control", "referrer-policy", "date", "server",
        }
        assert product_only, "the product answer carries headers of its own"
        assert names & product_only == set()

    async def test_websocket_messages_pass_both_ways_in_fragments(self, app, live):
        browser = AsgiSocket(app, "/hmr?token=x", headers=[
            ("host", live.host), ("origin", live.origin), live.cookie, ("sec-websocket-protocol", "vite-hmr"),
        ])
        stream_id, request = await live.agent.opened()
        assert request["target"] == "/hmr?token=x"
        assert ["sec-websocket-protocol", "vite-hmr"] in request["headers"]
        live.agent.head(stream_id, 101, subprotocol="vite-hmr")
        accept = await browser.next()
        assert (accept["type"], accept["subprotocol"]) == ("websocket.accept", "vite-hmr")

        large = "x" * (MAX_DATA + 10)
        browser.send_text(large)
        browser.send_bytes(b"\x00\x01")
        frames = [await live.agent.frame(DATA) for _ in range(3)]
        flags = [payload[0] for _, _, payload in frames]
        assert flags == [WS_TEXT, WS_TEXT | WS_LAST, WS_LAST]
        assert b"".join(p[1:] for _, _, p in frames[:2]).decode() == large
        assert frames[2][2][1:] == b"\x00\x01"

        live.agent.send_frame(DATA, stream_id, bytes([WS_TEXT]) + b'{"type":')
        live.agent.send_frame(DATA, stream_id, bytes([WS_TEXT | WS_LAST]) + b'"update"}')
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"\xff")
        assert await browser.next() == {"type": "websocket.send", "text": '{"type":"update"}'}
        assert await browser.next() == {"type": "websocket.send", "bytes": b"\xff"}

        live.agent.send_frame(END, stream_id)
        assert await browser.closed() == 1000
        await browser.ended()

    @pytest.mark.parametrize("kind", ["page", "websocket"])
    async def test_a_request_left_during_the_checks_never_reaches_the_agent(
        self, app, live, service, monkeypatch, kind
    ):
        monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 1)
        browser = (
            _websocket(app, live, "/left") if kind == "websocket"
            else live.page("/left", headers=[live.cookie])
        )
        browser.leave()

        await asyncio.wait_for(browser.task, timeout=5)
        await _idle()

        assert live.agent.drain() == []
        assert service.sample()["preview_streams"] == 0
        # The grant's only stream is free.
        request, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert (request["target"], after.body) == ("/after", b"ok")

    async def test_a_websocket_left_before_the_answer_of_the_dev_server_ends_its_stream(
        self, app, live, service
    ):
        browser = _websocket(app, live)
        await live.agent.opened()
        browser.leave()

        await asyncio.wait_for(browser.task, timeout=5)
        await _idle()
        live.agent.drain()
        assert [kind for kind, _, _ in live.agent.frames] == [OPEN, RESET]
        assert service.sample()["preview_streams"] == 0

    async def test_a_dev_server_refusal_of_an_upgrade_reaches_the_browser(self, app, live):
        browser = AsgiSocket(
            app, "/hmr", headers=[("host", live.host), ("origin", live.origin), live.cookie]
        )
        stream_id, _ = await live.agent.opened()
        await live.agent.respond(stream_id, 404, (
            ("content-type", "text/html"),
            ("content-length", "9"),
            ("connection", "close"),
            ("cache-control", "public"),
            ("x-dev", "kept"),
            ("set-cookie", "a=1; Domain=preview.test; Path=/"),
        ), b"not found")

        start = await browser.next()
        body = await browser.next()

        assert (start["type"], start["status"]) == ("websocket.http.response.start", 404)
        headers = [(name.decode(), value.decode()) for name, value in start["headers"]]
        names = [name for name, _ in headers]
        assert {"content-type", "content-length", "connection"}.isdisjoint(names)
        assert names.count("cache-control") == 1
        assert ("cache-control", "private, no-store") in headers
        assert ("x-dev", "kept") in headers
        assert ("set-cookie", "a=1; Path=/") in headers
        assert (body["type"], body["body"]) == ("websocket.http.response.body", b"")
        await browser.ended()

    @pytest.mark.parametrize(
        ("path", "status"),
        [("/__mobaide/anything", 404), ("/__mobaide", 404), ("//evil.example/x", 400)],
    )
    async def test_relay_paths_and_bad_targets_never_reach_the_agent(self, app, live, path, status):
        page = await _refused_before_the_agent(live, live.page(path, headers=[live.cookie]))
        assert page.status == status

    @pytest.mark.parametrize(
        "host", [DOMAIN, f"www.{DOMAIN}", f"x.{LABEL}.{DOMAIN}", f"{LABEL}\n.{DOMAIN}"]
    )
    async def test_another_host_under_the_preview_domain_is_404(self, app, live, host):
        page = await _refused_before_the_agent(live, live.page("/", host=host, headers=[live.cookie]))
        assert page.status == 404


# What a browser of another preview would read as its own answer.
FORGED = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nother"

# method, status, body that HTTP gives a response with Content-Length: 5, and
# the Content-Length the browser gets.
HTTP_LENGTHS = pytest.mark.parametrize(
    ("method", "status", "data", "content_length"),
    [
        ("GET", 204, b"", []),
        ("GET", 304, b"", []),
        ("HEAD", 200, b"", ["5"]),
        ("GET", 200, b"hello", ["5"]),
    ],
    ids=["204", "304", "head-request", "content-length"],
)

BAD_HEAD_HEADERS = {
    "two equal lengths": [("content-length", "5"), ("content-length", "5")],
    "two lengths": [("content-length", "5"), ("Content-Length", "6")],
    "signed length": [("content-length", "+5")],
    "length with underscore": [("content-length", "5_0")],
    "length list": [("content-length", "5, 5")],
    "empty length": [("content-length", "")],
    "length in other digits": [("content-length", "\u0665")],
    "length over 18 digits": [("content-length", "1" * 19)],
    "name with newline": [("x-dev\n", "1")],
    "value with newline": [("x-dev", "1\n")],
    "value with backspace": [("x-dev", "a\x08b")],
    "value with vertical tab": [("x-dev", "a\x0bb")],
    "value with unit separator": [("x-dev", "a\x1fb")],
    "value with delete": [("x-dev", "a\x7fb")],
}


class TestResponseHeads:
    """The agent is untrusted, and the proxy in front of the relay uses one
    connection for the previews of many users: nothing of a response may
    follow the point where HTTP ends it."""

    @HTTP_LENGTHS
    async def test_a_response_is_complete_at_its_http_length(
        self, app, live, service, method, status, data, content_length
    ):
        page = live.page("/", method=method, headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, status, (("etag", '"1"'), ("content-length", "5")))
        await live.agent.body(stream_id, data)

        # Before the agent's END: an agent that never sends it must not hold
        # the connection.
        await _until(lambda: page.complete, "the complete response")
        assert (page.status, page.body) == (status, data)
        assert page.header("content-length") == content_length
        assert page.header("etag") == ['"1"']

        live.agent.send_frame(END, stream_id)
        await page.response()
        assert live.agent.resets(stream_id) == []
        assert service.sample()["preview_stream_resets"] == 0
        assert service.sample()["preview_streams"] == 0

    @HTTP_LENGTHS
    async def test_data_past_the_http_length_never_reaches_the_browser(
        self, app, live, method, status, data, content_length
    ):
        page = live.page("/", method=method, headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, status, (("content-length", "5"),))
        await live.agent.body(stream_id, data)
        await live.agent.body(stream_id, FORGED)
        await page.response()

        assert page.complete
        assert (page.status, page.body) == (status, data)
        assert page.header("content-length") == content_length
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"

    async def test_a_frame_across_the_content_length_drops_the_connection(self, app, live):
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200, (("content-length", "5"),))
        await live.agent.body(stream_id, b"hel")
        await live.agent.body(stream_id, b"lo" + FORGED)

        with pytest.raises(PreviewResponseAborted):
            await page.response()
        assert (page.body, page.complete) == (b"hel", False)
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert live.agent.resets(stream_id) == [{"code": "bad_request"}]

    async def test_an_agent_that_never_sends_end_frees_the_stream(
        self, app, live, service, monkeypatch
    ):
        monkeypatch.setattr(host_module, "END_WAIT_SECONDS", 0)
        monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 1)
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 204)
        await page.response()

        assert (page.status, page.complete) == (204, True)
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
        assert service.sample()["preview_streams"] == 0
        # The grant's only stream is free again.
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"

    @pytest.mark.parametrize("last", ["head", "data", "end"])
    async def test_a_budget_used_up_by_the_last_byte_leaves_the_response_complete(
        self, app, live, install, last
    ):
        """An abort here would close a connection that the proxy may already
        use for another user's request."""
        service = install(preview_user_daily_bytes=1_000_000)
        await _reannounce(app, live, service)
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        length = [("content-length", "5")] if last == "data" else []
        if last != "head":
            live.agent.head(stream_id, 200, length)
        if last == "end":
            live.agent.send_frame(DATA, stream_id, b"hello")
        await _idle()
        # The next byte of the agent is over the budget.
        service.usage.add(live.user_id, 1_000_000 - _used(service) - 1)
        if last == "head":
            live.agent.head(stream_id, 204)
        elif last == "data":
            live.agent.send_frame(DATA, stream_id, b"hello")
        else:
            live.agent.send_frame(END, stream_id)
        await page.response()

        assert page.complete
        assert (page.status, page.body) == ((204, b"") if last == "head" else (200, b"hello"))
        assert await live.agent.closed() == 1008
        sample = service.sample()
        assert (sample["preview_stream_resets"], sample["preview_budget_refusals"]) == (0, 0)
        refused = await live.page("/", headers=[live.cookie]).response()
        assert refused.status == 429

    @pytest.mark.parametrize("headers", BAD_HEAD_HEADERS.values(), ids=BAD_HEAD_HEADERS.keys())
    async def test_a_bad_head_gets_the_502_page(self, app, live, headers):
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200, headers)
        await page.response()

        assert page.status == 502
        assert pages.UPSTREAM_ERROR[0].encode() in page.body
        assert page.header("x-dev") == []
        assert live.agent.resets(stream_id) == [{"code": "bad_request"}]

    @pytest.mark.parametrize(
        ("headers", "subprotocol"),
        [
            *((headers, "vite-hmr") for headers in BAD_HEAD_HEADERS.values()),
            ([], "vite-hmr\n"),
        ],
        ids=[*BAD_HEAD_HEADERS.keys(), "subprotocol with newline"],
    )
    async def test_a_bad_head_refuses_the_upgrade(self, app, live, headers, subprotocol):
        browser = AsgiSocket(
            app, "/hmr", headers=[("host", live.host), ("origin", live.origin), live.cookie]
        )
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 101, headers, subprotocol=subprotocol)
        start = await browser.next()
        await browser.ended()

        assert (start["type"], start["status"]) == ("websocket.http.response.start", 502)
        assert b"x-dev" not in dict(start["headers"])
        assert live.agent.resets(stream_id) == [{"code": "bad_request"}]

    @pytest.mark.parametrize("upgrade", [False, True], ids=["page", "websocket"])
    @pytest.mark.parametrize("too_large", ["257 headers", "headers over 256 KiB", "message over 1 MiB"])
    async def test_a_too_large_head_ends_its_stream_with_the_502_page(
        self, app, live, too_large, upgrade
    ):
        browser = _websocket(app, live) if upgrade else live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        status = 101 if upgrade else 200
        if too_large == "257 headers":
            live.agent.head(stream_id, status, [("x-a", "1")] * 257)
        elif too_large == "headers over 256 KiB":
            live.agent.head(stream_id, status, [("x-a", "v" * (128 * 1024 - 3))] * 2 + [("x", "")])
        else:
            live.agent.send_frame(HEAD, stream_id, b" " * (1024 * 1024 - 4))

        if upgrade:
            refused = await browser.next()
            assert (refused["type"], refused["status"]) == ("websocket.http.response.start", 502)
            await browser.ended()
        else:
            await browser.response()
            assert browser.status == 502
            assert pages.UPSTREAM_ERROR[0].encode() in browser.body
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert live.agent.resets(stream_id) == [{"code": "bad_request"}]
        # Only that stream ended.
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"

    async def test_a_message_over_the_limit_drops_a_running_response(self, app, live):
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200)
        await live.agent.body(stream_id, b"start")
        live.agent.send_frame(DATA, stream_id, b"x" * (1024 * 1024))

        with pytest.raises(PreviewResponseAborted):
            await page.response()
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert page.body == b"start"
        assert live.agent.resets(stream_id) == [{"code": "bad_request"}]

    async def test_a_head_at_the_limits_is_good(self, app, live):
        many = [("x-a", "1")] * 254 + [("x-b", "v" * (128 * 1024 - 3))]
        size = sum(len(name) + len(value) for name, value in many)
        headers = [*many, ("x-c", "v" * (256 * 1024 - size - 3))]
        _, page = await _served(live, live.page("/", headers=[live.cookie]), headers=headers)

        assert (page.status, page.body) == (200, b"ok")
        assert page.headers[:256] == headers

    async def test_a_tab_and_an_18_digit_length_are_good(self, app, live):
        page = live.page("/", method="HEAD", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        await live.agent.respond(
            stream_id, 200, (("x-dev", "a\tb"), ("content-length", "9" * 18))
        )
        await page.response()

        assert page.status == 200
        assert page.header("x-dev") == ["a\tb"]
        assert page.header("content-length") == ["9" * 18]

    async def test_an_accepted_upgrade_carries_no_length_and_no_cdn_header(self, app, live):
        browser = AsgiSocket(
            app, "/hmr", headers=[("host", live.host), ("origin", live.origin), live.cookie]
        )
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 101, (
            ("content-length", "5"),
            ("cdn-cache-control", "max-age=60"),
            ("cloudflare-cdn-cache-control", "max-age=60"),
            ("surrogate-control", "max-age=60"),
            ("x-dev", "a\tb"),
        ))
        accept = await browser.next()

        assert (accept["type"], accept["headers"]) == ("websocket.accept", [(b"x-dev", b"a\tb")])
        browser.leave()
        await browser.ended()


# Limits -------------------------------------------------------------------------


class TestLimits:
    async def test_32_streams_per_grant_and_the_next_waits_for_a_free_one(
        self, app, live, monkeypatch
    ):
        pages = [live.page(f"/m/{n}.js", headers=[live.cookie]) for n in range(MAX_STREAMS_PER_GRANT)]
        held = [(await live.agent.opened())[0] for _ in pages]
        waiting = live.page("/m/last.js", headers=[live.cookie])
        await _idle()
        monkeypatch.setattr(service_module, "STREAM_SLOT_WAIT_SECONDS", 0)
        busy = live.page("/m/busy.js", headers=[live.cookie])
        await busy.response()
        assert busy.status == 503
        await _idle()
        assert [f for f in live.agent.drain() if f[0] == OPEN] == []

        await live.agent.respond(held[0], 200, (), b"0")
        last_id, last = await live.agent.opened()
        assert last["target"] == "/m/last.js"
        await live.agent.respond(last_id, 200, (), b"last")
        assert (await waiting.response()).body == b"last"

        for stream_id in held[1:]:
            await live.agent.respond(stream_id, 200, (), b"x")
        assert [(await p.response()).status for p in pages] == [200] * len(pages)

    @pytest.mark.parametrize("limit", ["count", "bytes"])
    async def test_request_headers_over_the_limit_get_431(self, app, live, service, limit):
        """The cookie without the preview cookie is one header of the ``OPEN``."""
        cookie = len("cookie") + len("theme=dark; other=1")
        if limit == "count":
            good, over = [("x-a", "1")] * 255, [("x-a", "1")] * 256
        else:
            good = [("x-a", "v" * (256 * 1024 - cookie - 3))]
            over = [("x-a", good[0][1] + "v")]

        page = await _refused_before_the_agent(live, live.page("/", headers=[live.cookie, *over]))
        browser = _websocket(app, live, headers=over)
        refused = await browser.next()
        await browser.ended()
        await _refused_before_the_agent(live, page)

        assert page.status == 431
        assert pages.HEADERS_TOO_LARGE[0].encode() in page.body
        assert (refused["type"], refused["status"]) == ("websocket.http.response.start", 431)
        assert service.sample()["preview_header_refusals"] == 2
        request, served = await _served(live, live.page("/", headers=[live.cookie, *good]))
        assert served.status == 200
        assert [tuple(h) for h in request["headers"] if h[0] == "x-a"] == good

    async def test_a_request_body_over_the_limit_is_refused(self, app, live, monkeypatch):
        monkeypatch.setattr(host_module, "MAX_REQUEST_BODY", 100_000)
        declared = await _refused_before_the_agent(live, live.page(
            "/upload", method="POST", headers=[live.cookie, ("content-length", "100001")],
            body=[b"x" * 100_001],
        ))
        streamed = live.page(
            "/upload", method="POST",
            headers=[live.cookie, ("transfer-encoding", "chunked")],
            body=[b"x" * 60_000, b"x" * 60_000],
        )
        stream_id, _ = await live.agent.opened()
        await streamed.response()
        await _until(lambda: live.agent.resets(stream_id), "the reset")

        assert (declared.status, streamed.status) == (413, 413)
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]

    async def test_a_response_over_the_limit_drops_the_connection(
        self, app, live, service, monkeypatch
    ):
        monkeypatch.setattr(host_module, "MAX_RESPONSE_BODY", 2 * MAX_DATA)
        page = live.page("/big.bin", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200, (("content-type", "application/octet-stream"),))
        await live.agent.body(stream_id, b"x" * (3 * MAX_DATA))

        with pytest.raises(PreviewResponseAborted):
            await page.response()
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert page.status == 200
        assert len(page.body) == 2 * MAX_DATA
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
        assert service.sample()["preview_stream_resets"] == 1

    async def test_an_upload_waits_for_room_in_the_agent_buffer_and_loses_nothing(
        self, app, live, service, monkeypatch
    ):
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 12_000)
        parts = [bytes([n]) * 5000 for n in range(6)]
        await _hold(live, service)
        upload = live.page(
            "/upload", method="POST",
            headers=[live.cookie, ("content-length", "30000")], body=list(parts),
        )
        await _idle()
        # The ``OPEN`` and two parts have room.
        *_, waiting = service._sockets[live.agent_id]._streams.values()
        assert len(waiting._data) == 2
        assert not upload.task.done()

        live.agent.reading.set()
        await live.agent.opened()
        stream_id, request = await live.agent.opened()
        assert request["target"] == "/upload"
        assert await live.agent.request_body(stream_id) == b"".join(parts)
        await live.agent.respond(stream_id, 200, (), b"saved")
        assert (await upload.response()).body == b"saved"
        assert live.agent.close_code is None

    @pytest.mark.parametrize("scope", ["account", "relay"])
    async def test_a_used_up_budget_refuses_before_the_agent(
        self, app, live, install, db, other_user, scope
    ):
        if scope == "account":
            service = install(preview_user_daily_bytes=1000)
            await db.add_preview_usage([(live.user_id, DAY, 1000)])
        else:
            service = install(preview_global_daily_bytes=1000)
            await db.add_preview_usage([(other_user, DAY, 1000)])

        page = await _refused_before_the_agent(live, live.page("/", headers=[live.cookie]))

        assert page.status == 429
        assert service.sample()["preview_budget_refusals"] == 1

    @pytest.mark.parametrize("headers", [(), (("content-length", str(3 * MAX_DATA)),)])
    async def test_the_budget_cuts_a_running_response(self, app, live, install, headers):
        service = install(preview_user_daily_bytes=100_000)
        await _reannounce(app, live, service)
        page = live.page("/big.bin", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200, headers)
        await live.agent.body(stream_id, b"x" * (2 * MAX_DATA))

        with pytest.raises(PreviewResponseAborted):
            await page.response()
        assert await live.agent.closed() == 1008
        assert service.sample()["preview_budget_refusals"] == 1

    async def test_counted_bytes_are_stored_and_read_back_after_a_restart(
        self, app, live, service, db
    ):
        page = live.page(
            "/save", method="POST",
            headers=[live.cookie, ("content-length", "1000")], body=[b"x" * 1000],
        )
        stream_id, _ = await live.agent.opened()
        assert await live.agent.request_body(stream_id) == b"x" * 1000
        await live.agent.respond(stream_id, 200, (), b"y" * 2000)
        await page.response()

        await service.usage.flush()

        carried = live.agent.bytes_in + live.agent.bytes_out
        assert carried > 3000
        assert await db.get_preview_bytes(live.user_id, DAY) == carried
        restarted = UsageMeter(db, user_daily_bytes=carried, global_daily_bytes=0)
        assert await restarted.check(live.user_id) is True
        restarted.set_limit(live.user_id, carried + 1)
        assert await restarted.check(live.user_id) is False

    async def test_unfinished_websocket_messages_of_one_agent_share_one_buffer(
        self, app, live, service, monkeypatch
    ):
        """Fragments of messages that are still coming count against one
        buffer per agent. The stream that would go over it ends with 1009,
        the others go on, and the count goes back to 0."""
        piece = b"x" * (MAX_DATA - 1)
        counted = len(piece) + HELD_OVERHEAD
        monkeypatch.setattr(host_module, "MAX_WS_BUFFERED_PER_AGENT", 3 * counted)
        socket = service._sockets[live.agent_id]
        first, first_id = await _upgraded(app, live, "/first")
        second, second_id = await _upgraded(app, live, "/second")

        for _ in range(2):
            live.agent.send_frame(DATA, first_id, bytes([0]) + piece)
        await _until(lambda: socket.ws_buffered == 2 * counted, "the first two fragments")
        live.agent.send_frame(DATA, second_id, bytes([0]) + piece)
        live.agent.send_frame(DATA, second_id, bytes([0]) + piece)

        assert await second.closed() == 1009
        await _until(lambda: live.agent.resets(second_id), "the reset")
        assert live.agent.resets(second_id) == [{"code": "cancelled"}]
        await _until(lambda: socket.ws_buffered == 2 * counted, "the second stream's release")
        live.agent.send_frame(DATA, first_id, bytes([WS_LAST]) + b"end")
        assert await first.next() == {"type": "websocket.send", "bytes": piece * 2 + b"end"}
        await _until(lambda: socket.ws_buffered == 0, "the empty buffer")
        first.leave()
        await first.ended()
        await second.ended()

    async def test_a_message_counts_until_the_browser_took_it(self, app, live, service):
        """uvicorn's send returns at once although the browser reads nothing,
        so the count must not end there."""
        socket = service._sockets[live.agent_id]
        browser, stream_id = await _upgraded(app, live, "/slow")
        browser.connection.reading.clear()

        live.agent.send_frame(DATA, stream_id, bytes([0]) + b"a" * 1000)
        await _until(lambda: socket.ws_buffered == 1000 + HELD_OVERHEAD, "the first fragment")
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"b" * 500)
        assert await browser.next() == {"type": "websocket.send", "bytes": b"a" * 1000 + b"b" * 500}
        await _idle()
        assert socket.ws_buffered == 0
        assert _held(service) >= 1500
        browser.connection.read()
        await _until(lambda: _held(service) == 0, "the end of the count")

        browser.connection.reading.clear()
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"c" * 700)
        await browser.next()
        await _idle()
        assert _held(service) >= 700
        browser.leave()
        await browser.ended()
        await _until(lambda: _held(service) == 0, "the count of the ended stream")

    @pytest.mark.parametrize("kind", ["websocket", "http"])
    async def test_a_stream_open_at_midnight_meets_the_new_days_budget(
        self, app, live, install, db, monkeypatch, kind
    ):
        """The next message after 00:00 UTC reads the new day's stored count, so
        a stream opened the day before cannot run on past a used-up budget."""
        next_day = "2026-12-16"
        day = {"now": DAY}
        monkeypatch.setattr(usage_module, "today", lambda: day["now"])
        service = install(preview_user_daily_bytes=10_000)
        await _reannounce(app, live, service)
        await db.add_preview_usage([(live.user_id, next_day, 10_000)])

        if kind == "websocket":
            browser, stream_id = await _upgraded(app, live, "/hmr")
            live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"before")
            assert await browser.next() == {"type": "websocket.send", "bytes": b"before"}
            await _idle()
            day["now"] = next_day
            live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"after")
            assert await browser.next() == {"type": "websocket.send", "bytes": b"after"}
            assert await browser.closed() == 1008
            await browser.ended()
        else:
            page = live.page("/events", headers=[live.cookie])
            stream_id, _ = await live.agent.opened()
            live.agent.head(stream_id, 200)
            await live.agent.body(stream_id, b"before")
            await _until(lambda: page.body == b"before", "the first chunk")
            await _idle()
            day["now"] = next_day
            await live.agent.body(stream_id, b"after")
            with pytest.raises(PreviewResponseAborted):
                await page.response()
        assert await live.agent.closed() == 1008
        assert service.sample()["preview_budget_refusals"] == 1

    async def test_empty_fragments_hold_no_memory_and_the_message_completes(
        self, app, live, service
    ):
        """Fragments without a byte use no credit and count nothing, so
        nothing may be kept for them while the message is unfinished."""
        socket = service._sockets[live.agent_id]
        browser, stream_id = await _upgraded(app, live, "/hmr")
        host_file = tracemalloc.Filter(True, host_module.__file__)
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot().filter_traces([host_file])
            for _ in range(4000):
                live.agent.send_frame(DATA, stream_id, bytes([0]))
            await _idle()
            await _idle()
            after = tracemalloc.take_snapshot().filter_traces([host_file])
        finally:
            tracemalloc.stop()

        grown = sum(stat.size_diff for stat in after.compare_to(before, "filename"))
        assert grown < 4096, f"{grown} bytes held for 4000 empty fragments"
        assert socket.ws_buffered == 0
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"done")
        assert await browser.next() == {"type": "websocket.send", "bytes": b"done"}
        assert live.agent.resets(stream_id) == []
        browser.leave()
        await browser.ended()

    async def test_an_empty_data_frame_is_skipped_on_http_and_refused_on_a_websocket(
        self, app, live, monkeypatch
    ):
        # Empty frames use no credit: skipped, they never wait in the stream,
        # so a run of them cannot reach the cap of waiting frames.
        monkeypatch.setattr(streams_module, "MAX_WAITING_FRAMES", 2)
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200)
        for _ in range(10):
            live.agent.send_frame(DATA, stream_id, b"")
        live.agent.send_frame(DATA, stream_id, b"ok")
        live.agent.send_frame(END, stream_id)
        await page.response()

        assert (page.status, page.body) == (200, b"ok")
        assert live.agent.resets(stream_id) == []

        # An upgraded stream's DATA always starts with its flag byte.
        browser, ws_id = await _upgraded(app, live, "/hmr")
        live.agent.send_frame(DATA, ws_id, b"")
        await _until(lambda: live.agent.resets(ws_id), "the reset")
        assert live.agent.resets(ws_id) == [{"code": "bad_request"}]
        assert await browser.closed() == 1011
        await browser.ended()

    async def test_one_frame_past_the_waiting_cap_resets_the_stream(
        self, app, live, monkeypatch
    ):
        """Credit counts bytes, so tiny frames could pile up while the browser
        does not read; a cap on waiting frames ends the stream instead."""
        monkeypatch.setattr(streams_module, "MAX_WAITING_FRAMES", 4)
        browser, stream_id = await _upgraded(app, live, "/hmr")
        browser.connection.reading.clear()
        # The relay takes the first message and waits for the browser with it.
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"0")
        await _idle()
        for n in range(1, 5):
            live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + str(n).encode())
        await _idle()
        assert live.agent.resets(stream_id) == []

        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"5")
        await _until(lambda: live.agent.resets(stream_id), "the reset")

        assert live.agent.resets(stream_id) == [{"code": "flow_control"}]
        browser.connection.read()
        assert await browser.closed() == 1011
        await browser.ended()


async def _hold(live: Live, service: PreviewService) -> Page:
    """Stop the agent's reads. The ``OPEN`` of the returned page is the frame
    that is on its way, so the relay's writer is busy and later frames wait."""
    before = service.sample()["preview_streams"]
    live.agent.reading.clear()
    page = live.page("/on-its-way", headers=[live.cookie])
    await _until(lambda: service.sample()["preview_streams"] == before + 1, "the held stream")
    await _idle()
    return page


async def _read_again(live: Live) -> list[tuple[int, int, bytes]]:
    """Let the agent read; the frames that waited, without those of ``_hold``."""
    live.agent.reading.set()
    await _idle()
    first, *waited = live.agent.drain()
    assert orjson.loads(first[2])["target"] == "/on-its-way"
    return [frame for frame in waited if frame[1] != first[1]]


class TestSlowAgent:
    """An agent that stops reading its socket: what waits for it is bounded,
    and a correct agent that reads again loses nothing."""

    async def test_many_data_frames_give_one_window_with_the_whole_credit(
        self, app, live, service
    ):
        page = live.page("/events", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        await _idle()
        live.agent.drain()
        await _hold(live, service)

        live.agent.head(stream_id, 200)
        for _ in range(3000):
            live.agent.send_frame(DATA, stream_id, b"x")
        await _until(lambda: page.body == b"x" * 3000, "the whole body")

        assert [(kind, sid, decode_window(payload)) for kind, sid, payload in await _read_again(live)] == [
            (WINDOW, stream_id, 3000)
        ]

    async def test_credit_comes_back_only_with_the_window_frame(self, app, live, service):
        """The agent may not use credit that still waits for it, so the sum
        that waits stays under one window."""
        page = live.page("/events", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        await _idle()
        live.agent.drain()
        await _hold(live, service)
        live.agent.head(stream_id, 200)
        for _ in range(INITIAL_WINDOW // MAX_DATA):
            live.agent.send_frame(DATA, stream_id, b"x" * MAX_DATA)
        await _until(lambda: len(page.body) == INITIAL_WINDOW, "the whole window")

        live.agent.send_frame(DATA, stream_id, b"x")

        with pytest.raises(PreviewResponseAborted):
            await page.response()
        assert [(kind, sid, orjson.loads(payload)) for kind, sid, payload in await _read_again(live)] == [
            (RESET, stream_id, {"code": "flow_control"})
        ]

    async def test_any_number_of_requests_waits_within_the_bound(
        self, app, live, service, monkeypatch
    ):
        """Each round fills the queue, the requests without room get 503, and
        the others leave. Nothing of a round may stay: the next one has the
        same room, and the agent gets none of it."""
        await _served(live, live.page("/", headers=[live.cookie]))
        await _idle()
        live.agent.drain()
        await _hold(live, service)
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 100_000)
        monkeypatch.setattr(service_module, "STREAM_SLOT_WAIT_SECONDS", 0)

        had_room = []
        for _ in range(10):
            requests = [
                live.page("/", headers=[live.cookie, ("x-big", "x" * 10_000)]) for _ in range(30)
            ]
            await _idle()
            waiting = [page for page in requests if not page.task.done()]
            had_room.append(len(waiting))
            assert {page.status for page in requests if page.task.done()} == {503}
            for page in waiting:
                page.leave()
                await page.response()

        assert had_room == [9] * 10
        assert await _read_again(live) == []
        assert service.sample()["preview_streams"] == 1

    async def test_an_open_waits_for_room_and_goes_out_in_order(
        self, app, live, service, monkeypatch
    ):
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 25_000)
        await _hold(live, service)
        requests = [
            live.page(f"/{n}", headers=[live.cookie, ("x-big", "x" * 10_000)]) for n in range(6)
        ]
        await _idle()
        # Two have room, and the others have no stream yet.
        assert service.sample()["preview_streams"] == 1 + 2
        assert not any(page.task.done() for page in requests)

        opens = await _read_again(live)

        assert [kind for kind, _, _ in opens if kind != END] == [OPEN] * 6
        opens = [frame for frame in opens if frame[0] == OPEN]
        ids = [stream_id for _, stream_id, _ in opens]
        assert ids == sorted(set(ids))
        assert {orjson.loads(payload)["target"] for _, _, payload in opens} == {
            f"/{n}" for n in range(6)
        }
        for stream_id in ids:
            await live.agent.respond(stream_id, 200, (), b"ok")
        assert [(await page.response()).status for page in requests] == [200] * 6

    async def test_a_request_that_gets_no_room_in_time_is_busy_and_the_socket_stays(
        self, app, live, service, monkeypatch
    ):
        # The held page has one of the two streams, so a refused request that
        # kept its stream would leave none for the last page.
        monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 2)
        await _hold(live, service)
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 1000)
        monkeypatch.setattr(service_module, "STREAM_SLOT_WAIT_SECONDS", 0)
        big = ("x-big", "x" * 1000)

        page = await live.page("/big", headers=[live.cookie, big]).response()
        browser = _websocket(app, live, headers=[big])
        refused = await browser.next()
        await browser.ended()

        assert (page.status, refused["type"], refused["status"]) == (
            503, "websocket.http.response.start", 503,
        )
        assert b"Preview busy" in page.body
        assert await _read_again(live) == []
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"
        assert live.agent.close_code is None

    @pytest.mark.parametrize("kind", ["page", "upload", "websocket"])
    async def test_a_request_left_before_its_open_was_sent_puts_no_frame_on_the_wire(
        self, app, live, service, kind
    ):
        await _hold(live, service)
        if kind == "websocket":
            browser = _websocket(app, live)
        elif kind == "upload":
            browser = live.page(
                "/upload", method="POST",
                headers=[live.cookie, ("content-length", "100000")], body=[b"x" * 50_000] * 2,
            )
        else:
            browser = live.page("/left", headers=[live.cookie])
        await _until(lambda: service.sample()["preview_streams"] == 2, "the waiting OPEN")
        await _idle()

        browser.leave()
        await _until(browser.task.done, "the end of the request")

        assert service.sample()["preview_streams"] == 1
        assert await _read_again(live) == []
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"

    @pytest.mark.parametrize("wait", ["room", "slot"])
    @pytest.mark.parametrize("kind", ["page", "websocket"])
    async def test_a_browser_that_leaves_while_it_waits_gives_its_place_up(
        self, app, live, service, monkeypatch, wait, kind
    ):
        if wait == "slot":
            monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 1)
        first = await _hold(live, service)
        if wait == "room":
            monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 0)
        browser = (
            _websocket(app, live, "/left") if kind == "websocket"
            else live.page("/left", headers=[live.cookie])
        )
        await _idle()
        assert not browser.task.done()

        browser.leave()
        await _until(browser.task.done, "the end of the request")
        later = live.page("/later", headers=[live.cookie])
        await _idle()
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 10_000)
        live.agent.reading.set()

        first_id, _ = await live.agent.opened()
        await live.agent.respond(first_id, 200, (), b"first")
        request, page = await _served(live, later)
        assert (await first.response()).body == b"first"
        assert (request["target"], page.body) == ("/later", b"ok")

    async def test_a_reset_replaces_all_that_waits_for_its_stream(self, app, live, service):
        browser, stream_id = await _upgraded(app, live, "/hmr")
        await _hold(live, service)
        for _ in range(3):
            browser.send_bytes(b"x" * 1000)
            live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"y")
            await browser.next()
        await _idle()

        live.agent.send_frame(DATA, stream_id, b"")
        assert await browser.closed() == 1011
        await browser.ended()

        assert [(kind, sid, orjson.loads(payload)) for kind, sid, payload in await _read_again(live)] == [
            (RESET, stream_id, {"code": "bad_request"})
        ]

    async def test_a_closed_stream_that_waits_for_its_reset_keeps_no_unread_bytes(
        self, app, live, service, loop_time
    ):
        browser, stream_id = await _upgraded(app, live, "/slow")
        browser.connection.reading.clear()
        await _hold(live, service)
        frames_file = tracemalloc.Filter(True, frames_module.__file__)
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot().filter_traces([frames_file])
            for _ in range(4):
                live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"x" * 60_000)
            await _idle()
            browser.leave()
            await _idle()
            await loop_time.advance(11)
            await browser.ended()
            # The socket's reader holds the last message until the next one.
            live.agent.send_text(json.dumps({"type": "pong"}))
            await _idle()
            gc.collect()
            after = tracemalloc.take_snapshot().filter_traces([frames_file])
        finally:
            tracemalloc.stop()

        grown = sum(stat.size_diff for stat in after.compare_to(before, "filename"))
        assert grown < 4096, f"{grown} bytes held for a closed stream"
        assert [(kind, sid) for kind, sid, _ in await _read_again(live)] == [(RESET, stream_id)]

    async def test_a_frame_for_a_stream_that_the_agent_was_not_sent_is_a_violation(
        self, app, live, service
    ):
        """The next stream IDs are easy to guess."""
        page = live.page("/first", headers=[live.cookie])
        first_id, _ = await live.agent.opened()
        await _hold(live, service)
        guessed = live.page("/guessed", headers=[live.cookie])
        await _until(lambda: service.sample()["preview_streams"] == 3, "the waiting OPEN")
        guessed_id = first_id + 2
        assert guessed_id in service._sockets[live.agent_id]._streams

        await live.agent.respond(guessed_id, 200, (), b"too early")

        assert await live.agent.closed() == 1008
        assert service.sample()["preview_violations"] == 1
        for request in (page, guessed):
            await request.response()
            assert request.status == 503
            assert b"too early" not in request.body


class TestStalledWriter:
    @pytest.fixture
    async def clocked(self, app, live, service, monkeypatch) -> tuple[Live, Clock]:
        """The live agent on a socket whose liveness clock the test moves."""
        clock = Clock()
        monkeypatch.setattr(socket_module, "time", clock)
        monkeypatch.setattr(socket_module, "_WATCH_STEP", 0)
        await _reannounce(app, live, service)
        return live, clock

    async def _pass_time(self, live: Live, clock: Clock, seconds: float) -> None:
        """The agent keeps sending, so it is never silent."""
        live.agent.send_text(json.dumps({"type": "pong"}))
        await _idle()
        clock.advance(seconds)
        await _idle()

    async def test_a_writer_without_progress_for_ninety_seconds_closes_the_socket(
        self, clocked, service
    ):
        live, clock = clocked
        page = await _hold(live, service)

        await self._pass_time(live, clock, socket_module.SILENCE_TIMEOUT - 1)
        assert not live.agent.task.done()
        await self._pass_time(live, clock, 2)

        assert await live.agent.closed() == 1011
        await live.agent.ended()
        assert (await page.response()).status == 503
        sample = service.sample()
        assert (sample["preview_sockets_stalled"], sample["preview_sockets"]) == (1, 0)

    @pytest.mark.parametrize("seconds, stalled", [(5, 0), (40, 1)])
    async def test_a_socket_that_uvicorn_drops_counts_once_when_its_writer_was_stalled(
        self, clocked, service, seconds, stalled
    ):
        """The ping timeout of uvicorn mostly comes before the one of the relay."""
        live, clock = clocked
        await _hold(live, service)
        await self._pass_time(live, clock, seconds)
        assert not live.agent.task.done()

        live.agent.leave(1006)
        await live.agent.ended()

        assert service.sample()["preview_sockets_stalled"] == stalled

    async def test_an_agent_that_takes_a_frame_in_time_keeps_its_socket(self, clocked, service):
        live, clock = clocked
        await _hold(live, service)
        for _ in range(4):
            await self._pass_time(live, clock, socket_module.SILENCE_TIMEOUT - 1)
            live.agent.reading.set()
            await _idle()
            await _hold(live, service)
        # A writer with nothing to send is not stalled.
        live.agent.reading.set()
        await _idle()
        await self._pass_time(live, clock, socket_module.SILENCE_TIMEOUT - 1)
        await self._pass_time(live, clock, socket_module.SILENCE_TIMEOUT - 1)

        assert not live.agent.task.done()
        assert service.sample()["preview_sockets_stalled"] == 0

    async def test_the_socket_ends_although_its_close_cannot_go_out(
        self, clocked, service, monkeypatch
    ):
        """uvicorn holds a close back while its write buffer is full."""
        live, clock = clocked
        monkeypatch.setattr(socket_module, "CLOSE_TIMEOUT", 0)
        live.agent.holds_close = True
        await _hold(live, service)

        await self._pass_time(live, clock, socket_module.SILENCE_TIMEOUT + 1)
        await live.agent.ended()

        assert live.agent.task.done() and not live.agent.task.cancelled()
        assert service.sample()["preview_sockets"] == 0


async def _set_account(db, user_id: str, *, days_old: float, verified: bool) -> None:
    created = datetime.now(timezone.utc) - timedelta(days=days_old)
    await db.conn.execute(
        "UPDATE users SET created_at = ?, email_verified = ? WHERE id = ?",
        (created.isoformat(), int(verified), user_id),
    )
    await db.conn.commit()


class TestDailyBytes:
    async def test_every_message_of_the_socket_counts(
        self, app, live, service, db, loop_time
    ):
        """Also what carries no page body: headers, refused upgrades, empty
        messages, pings, and what the relay drops."""
        note = "n" * 3000
        counted = _used(service)
        page = live.page("/", headers=[live.cookie, ("x-note", note)])
        first_id, _ = await live.agent.opened()
        await _idle()
        assert _used(service) - counted > 3000

        counted = _used(service)
        await live.agent.respond(first_id, 200, (("x-note", note),))
        await page.response()
        await _idle()
        assert _used(service) - counted > 3000

        refused = _websocket(app, live, "/refused")
        stream_id, _ = await live.agent.opened()
        await live.agent.respond(stream_id, 403, (), b"r" * 2000)
        await refused.ended()

        browser, stream_id = await _upgraded(app, live, "/hmr")
        browser.send_text("")
        await live.agent.messages(1)
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]))
        assert await browser.next() == {"type": "websocket.send", "bytes": b""}
        browser.leave()
        await browser.ended()

        counted = _used(service)
        for late in (
            encode_frame(HEAD, first_id, b'{"status": 200, "headers": []}'),
            encode_frame(DATA, first_id, b"late" * 1000),
            encode_frame(DATA, first_id, b"x" * socket_module.MAX_AGENT_MESSAGE),
            encode_frame(WINDOW, first_id, encode_window(1)),
            encode_frame(END, first_id),
            encode_frame(RESET, first_id, b'{"code": "cancelled"}'),
        ):
            live.agent.send_bytes(late)
        await _idle()
        assert _used(service) - counted > 4000 + socket_module.MAX_AGENT_MESSAGE

        counted = _used(service)
        await loop_time.advance(20)
        live.agent.drain()
        assert _used(service) - counted == len('{"type": "ping"}')

        sample = service.sample()
        assert sample["preview_bytes_in"] == live.agent.bytes_in
        assert sample["preview_bytes_out"] == live.agent.bytes_out
        assert sample["preview_violations"] == 0
        await service.usage.flush()
        assert await db.get_preview_bytes(live.user_id, DAY) == _used(service)
        # The late frames did not end the socket.
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))
        assert after.body == b"ok"

    @pytest.mark.parametrize("why", ["blocked", "budget used up", "tunnel without preview"])
    async def test_a_refused_dial_costs_the_relay_nothing(
        self, app, service, registered_agent, viewer_user, db, more_live, other_user, why
    ):
        """An account that gets no socket must not use up the budget of all."""
        agent_id, token = registered_agent
        await _tunnel(app, agent_id, preview=why != "tunnel without preview")
        stored = 0
        if why == "blocked":
            await db.set_preview_blocked(viewer_user["id"], True)
        elif why == "budget used up":
            stored = 2 * 1024**3
            await db.add_preview_usage([(viewer_user["id"], DAY, stored)])

        for _ in range(3):
            code = await _refused_socket(app, agent_id, token)
            assert code == (4012 if why == "tunnel without preview" else 1008)

        assert (_used(service), service.sample()["preview_frames_in"]) == (0, 0)
        await service.usage.flush()
        assert await db.get_preview_bytes_total(DAY) == stored
        other = await more_live(other_user)
        _, page = await _served(other, other.page("/", headers=[other.cookie]))
        assert page.body == b"ok"

    async def test_bytes_count_for_the_owner_of_the_tunnel(
        self, app, live, service, db, other_user
    ):
        await db.conn.execute(
            "UPDATE agents SET owner_user_id = ? WHERE agent_id = ?", (other_user, live.agent_id)
        )
        await db.conn.commit()
        live.agent.send_text(json.dumps({"type": "pong"}))
        await _idle()
        await service.usage.flush()

        assert await db.get_preview_bytes(other_user, DAY) == 0
        assert await db.get_preview_bytes(live.user_id, DAY) == _used(service)

    async def test_an_upload_over_the_budget_gets_429(self, app, live, install):
        service = install(preview_user_daily_bytes=50_000)
        await _reannounce(app, live, service)
        upload = live.page(
            "/upload", method="POST",
            headers=[live.cookie, ("content-length", "200000")], body=[b"x" * 200_000],
        )

        assert (await upload.response()).status == 429
        assert pages.BUDGET[0].encode() in upload.body
        assert await live.agent.closed() == 1008
        assert service.sample()["preview_budget_refusals"] == 1

    @pytest.mark.parametrize("scope", ["account", "relay"])
    async def test_a_used_up_budget_closes_a_socket_that_only_gets_pings(
        self, app, live, install, more_live, other_user, loop_time, scope
    ):
        """The bytes went to another computer of the account, or of the relay."""
        limit = "preview_user_daily_bytes" if scope == "account" else "preview_global_daily_bytes"
        service = install(**{limit: 100_000})
        await _reannounce(app, live, service)
        busy = await more_live(live.user_id if scope == "account" else other_user)
        page = busy.page("/big.bin", headers=[busy.cookie])
        stream_id, _ = await busy.agent.opened()
        busy.agent.head(stream_id, 200)
        await busy.agent.body(stream_id, b"x" * (2 * MAX_DATA))
        with pytest.raises(PreviewResponseAborted):
            await page.response()
        assert await busy.agent.closed() == 1008
        assert live.agent.pending() == []

        await loop_time.advance(20)

        assert await live.agent.closed() == 1008
        await live.agent.ended()
        assert service.sample()["preview_sockets"] == 0
        assert (await live.page("/", headers=[live.cookie]).response()).status == 429

    async def test_a_used_up_budget_refuses_sockets_until_the_next_day(
        self, app, live, install, db, monkeypatch
    ):
        day = {"now": DAY}
        monkeypatch.setattr(usage_module, "today", lambda: day["now"])
        service = install(preview_user_daily_bytes=10_000)
        await db.add_preview_usage([(live.user_id, DAY, 10_000)])

        assert await _refused_socket(app, live.agent_id, live.token) == 1008
        assert (await live.page("/", headers=[live.cookie]).response()).status == 429

        day["now"] = "2026-12-16"
        await _reannounce(app, live, service)
        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.body == b"ok"

    @pytest.mark.parametrize(
        ("days_old", "verified", "overrides", "limit"),
        [
            (6.9, True, {}, 100_000),
            (7.1, False, {}, 100_000),
            (7.1, True, {}, 200_000),
            (0, False, {"preview_new_account_days": 0}, 200_000),
            (0, False, {"preview_new_account_daily_bytes": 0}, 200_000),
            (0, True, {"preview_new_account_daily_bytes": 300_000}, 200_000),
            (0, True, {"preview_user_daily_bytes": 0}, 100_000),
        ],
        ids=[
            "young", "old and not verified", "old and verified", "no days", "no bytes",
            "more than an old account", "no limit for an old account",
        ],
    )
    async def test_a_new_account_has_a_budget_of_its_own(
        self, app, live, install, db, days_old, verified, overrides, limit
    ):
        await _set_account(db, live.user_id, days_old=days_old, verified=verified)
        service = install(**{
            "preview_user_daily_bytes": 200_000,
            "preview_new_account_daily_bytes": 100_000,
            "preview_new_account_days": 7,
            **overrides,
        })
        await _reannounce(app, live, service)
        service.usage.add(live.user_id, limit - 20_000)
        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.status == 200

        service.usage.add(live.user_id, 20_000)

        assert (await live.page("/", headers=[live.cookie]).response()).status == 429
        live.agent.send_text(json.dumps({"type": "pong"}))
        assert await live.agent.closed() == 1008
        assert await _refused_socket(app, live.agent_id, live.token) == 1008

    async def test_a_verified_email_gives_the_whole_budget_within_30_seconds(
        self, app, live, install, db, clock
    ):
        await _set_account(db, live.user_id, days_old=30, verified=False)
        service = install(
            preview_user_daily_bytes=200_000, preview_new_account_daily_bytes=100_000
        )
        service.usage.add(live.user_id, 100_000)
        assert (await live.page("/", headers=[live.cookie]).response()).status == 429

        await _set_account(db, live.user_id, days_old=30, verified=True)
        clock.advance(ACCESS_CACHE_SECONDS)

        await _reannounce(app, live, service)
        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.body == b"ok"


class TestBlock:
    async def test_a_block_ends_previews_at_once_and_an_unblock_brings_them_back(
        self, app, client, live, service, more_live, other_user, dashboard_headers, monkeypatch
    ):
        other = await more_live(other_user)
        browser, _ = await _upgraded(app, live, "/hmr")
        waiting = live.page("/waiting", headers=[live.cookie])
        await live.agent.opened()
        path = f"/dashboard/users/{live.user_id}/preview-block"

        blocked = await client.post(path, headers=dashboard_headers)

        assert blocked.status_code == 200
        assert f'hx-delete="{path}"' in blocked.text
        assert await live.agent.closed() == 1008
        assert await browser.closed() == 1008
        assert (await waiting.response()).status == 403
        refused = await live.page("/", headers=[live.cookie]).response()
        assert (refused.status, REOPEN_TEXT in refused.body) == (403, True)
        assert await _refused_socket(app, live.agent_id, live.token) == 1008
        launch = await _launch(client, app, live)
        assert (launch.status_code, launch.json()["detail"]["code"]) == (403, "preview_disabled")
        _, page = await _served(other, other.page("/", headers=[other.cookie]))
        assert page.body == b"ok"

        unblocked = await client.request("DELETE", path, headers=dashboard_headers)

        assert unblocked.status_code == 200
        assert f'hx-post="{path}"' in unblocked.text
        await browser.ended()
        # The agent dials again only after its reconnect delay.
        with monkeypatch.context() as patch:
            patch.setattr(service_module, "LAUNCH_GRANT_WAIT_SECONDS", 0)
            early = await _launch(client, app, live)
        assert (early.status_code, early.json()["detail"]["code"]) == (409, "preview_connecting")
        await _reannounce(app, live, service)
        assert (await _launch(client, app, live)).status_code == 200
        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.body == b"ok"

    async def test_a_block_set_while_the_counts_load_leaves_no_open_socket(
        self, app, client, service, registered_agent, viewer_user, db, dashboard_headers,
        monkeypatch,
    ):
        """The first dial of a day waits for the stored counts, and the block
        finds no socket to close then."""
        agent_id, token = registered_agent
        await _tunnel(app, agent_id)
        load = db.get_preview_bytes_total
        answers = []

        async def slow_load(day: str) -> int:
            total = await load(day)
            answers.append(await client.post(
                f"/dashboard/users/{viewer_user['id']}/preview-block", headers=dashboard_headers
            ))
            return total

        monkeypatch.setattr(db, "get_preview_bytes_total", slow_load)

        assert await _refused_socket(app, agent_id, token) == 1008
        assert [answer.status_code for answer in answers] == [200]
        assert service.sample()["preview_sockets"] == 0

    async def test_a_block_outlives_a_restart(self, app, live, install, db):
        await db.set_preview_blocked(live.user_id, True)
        install()

        assert await _refused_socket(app, live.agent_id, live.token) == 1008
        assert (await live.page("/", headers=[live.cookie]).response()).status == 403


def _credit(agent: FakeAgent) -> dict[int, int]:
    """The credit that the relay returned since the last look, by stream."""
    returned: dict[int, int] = {}
    for kind, stream_id, payload in agent.drain():
        if kind == WINDOW:
            returned[stream_id] = returned.get(stream_id, 0) + decode_window(payload)
    return returned


async def _answers_before_it_reads_on(
    agent: FakeAgent, streams: list[int], count: int, answer: Callable[[bytes], list[bytes]]
) -> None:
    """A dev server that takes ``count`` messages of each stream. It reads on
    only when its answers to a message are out."""
    waiting: dict[int, asyncio.Queue[bytes]] = {stream_id: asyncio.Queue() for stream_id in streams}
    credit = {stream_id: agent._credit.get(stream_id, INITIAL_WINDOW) for stream_id in streams}
    returned = {stream_id: asyncio.Event() for stream_id in streams}

    async def take_frames() -> None:
        while True:
            kind, stream_id, payload = await agent.frame()
            if kind == DATA:
                waiting[stream_id].put_nowait(payload)
            elif kind == WINDOW:
                credit[stream_id] += decode_window(payload)
                returned[stream_id].set()

    async def serve(stream_id: int) -> None:
        for _ in range(count):
            parts: list[bytes] = []
            flags = 0
            while not flags & WS_LAST:
                payload = await waiting[stream_id].get()
                agent.send_frame(WINDOW, stream_id, encode_window(len(payload)))
                flags = payload[0]
                parts.append(payload[1:])
            for message in answer(b"".join(parts)):
                for offset in range(0, len(message), MAX_DATA - 1):
                    piece = message[offset:offset + MAX_DATA - 1]
                    while credit[stream_id] < 1 + len(piece):
                        returned[stream_id].clear()
                        await returned[stream_id].wait()
                    credit[stream_id] -= 1 + len(piece)
                    last = offset + len(piece) == len(message)
                    agent.send_frame(DATA, stream_id, bytes([WS_LAST if last else 0]) + piece)

    taking = asyncio.create_task(take_frames())
    try:
        await asyncio.wait_for(asyncio.gather(*map(serve, streams)), timeout=5)
    finally:
        taking.cancel()
        await asyncio.gather(taking, return_exceptions=True)


class TestAccountMark:
    async def test_browser_messages_hold_at_most_the_mark_and_one_message(
        self, app, live, install, more_live
    ):
        """No agent of the account returns credit, on 16 open sockets. They
        wait, over all agents, and lose nothing."""
        mark, size = 1_000_000, 300_000
        service = install(preview_held_bytes_per_account=mark)
        await _reannounce(app, live, service)
        agents = (live, await more_live(live.user_id))
        sockets = [
            (owner, *await _upgraded(app, owner, f"/{n}")) for owner in agents for n in range(8)
        ]
        sent = {}
        for n, (owner, browser, stream_id) in enumerate(sockets):
            sent[owner.agent_id, stream_id] = [bytes([n, turn]) * (size // 2) for turn in range(3)]
            for message in sent[owner.agent_id, stream_id]:
                browser.send_bytes(message)
        await _idle()

        assert mark <= _held(service) <= mark + size + HELD_OVERHEAD
        assert [browser.pending() for _, browser, _ in sockets] == [[]] * 16

        received: dict[tuple[str, int], list[bytes]] = {}
        for owner, whole in zip(
            agents, await asyncio.gather(*(owner.agent.messages(24) for owner in agents))
        ):
            for stream_id, message in whole:
                received.setdefault((owner.agent_id, stream_id), []).append(message)
        in_order = received == sent
        assert in_order
        await _idle()
        assert _held(service) == 0
        for _, browser, _ in sockets:
            browser.leave()
            await browser.ended()

    async def test_a_slow_browser_stops_the_credit_of_its_whole_account(
        self, app, live, install, more_live, other_user
    ):
        service = install(preview_held_bytes_per_account=100_000)
        await _reannounce(app, live, service)
        laptop, other = await more_live(live.user_id), await more_live(other_user)
        slow, slow_id = await _upgraded(app, live, "/slow")
        quick, quick_id = await _upgraded(app, laptop, "/quick")
        theirs, theirs_id = await _upgraded(app, other, "/theirs")
        page = laptop.page("/events", headers=[laptop.cookie])
        page_id, _ = await laptop.agent.opened()
        laptop.agent.head(page_id, 200)
        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 150_000)
        await slow.next()
        await _idle()
        _credit(live.agent)
        assert _held(service) >= 150_000

        # What the agents have credit for still passes.
        await laptop.agent.message(quick_id, b"news")
        await laptop.agent.body(page_id, b"event")
        await other.agent.message(theirs_id, b"news")
        assert (await quick.next())["bytes"] == b"news"
        await _until(lambda: page.body == b"event", "the chunk")
        await _idle()
        assert (_credit(live.agent), _credit(laptop.agent)) == ({}, {})
        assert _credit(other.agent) == {theirs_id: 5}

        slow.connection.read()
        await _idle()
        assert _credit(laptop.agent) == {quick_id: 5, page_id: 5}
        assert list(_credit(live.agent)) == [slow_id]
        assert (_held(service), slow.pending(), quick.pending()) == (0, [], [])
        page.leave()
        for browser in (slow, quick, theirs):
            browser.leave()
            await browser.ended()

    async def test_above_the_mark_a_started_message_ends_and_a_new_one_waits(
        self, app, live, install
    ):
        """A message frees what it holds only when it is complete. So the one
        that already got credit gets more, and a new one uses only what its
        stream has left."""
        service = install(preview_held_bytes_per_account=1_000_000)
        await _reannounce(app, live, service)
        slow, slow_id = await _upgraded(app, live, "/slow")
        busy, busy_id = await _upgraded(app, live, "/busy")
        late, late_id = await _upgraded(app, live, "/late")
        await live.agent.message(busy_id, b"b" * 1000, last=False)
        await _idle()
        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 1_200_000)
        await slow.next()

        await live.agent.message(busy_id, b"b" * 1_000_000)
        assert len((await busy.next())["bytes"]) == 1_001_000
        await _idle()
        live.agent.drain()
        returned = [
            decode_window(payload) for kind, stream_id, payload in live.agent.frames
            if kind == WINDOW and stream_id == busy_id
        ]
        # Not for the last frame, which a new message could use.
        assert sum(returned) == 1001 + 15 * MAX_DATA
        sending = asyncio.create_task(live.agent.message(late_id, b"n" * 400_000))
        await _idle()
        assert not sending.done()
        assert late.pending() == []

        slow.connection.read()
        await sending
        assert len((await late.next())["bytes"]) == 400_000
        assert live.agent.resets(slow_id) == live.agent.resets(late_id) == []
        for browser in (slow, busy, late):
            browser.leave()
            await browser.ended()

    async def test_a_small_browser_message_does_not_wait_at_the_mark(self, app, live, install):
        """While a message waits, uvicorn sees no pong of the browser and closes
        the socket in the end. A larger one still waits, with all behind it."""
        service = install(preview_held_bytes_per_account=100_000)
        await _reannounce(app, live, service)
        slow, slow_id = await _upgraded(app, live, "/slow")
        hmr, hmr_id = await _upgraded(app, live, "/hmr")
        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 150_000)
        await slow.next()

        small = [b"s" * 4096, "\N{PARTY POPPER}".encode() * 1024]
        hmr.send_bytes(small[0])
        hmr.send_text(small[1].decode())
        assert await live.agent.messages(2) == [(hmr_id, message) for message in small]

        hmr.send_bytes(b"l" * 4097)
        hmr.send_bytes(b"behind it")
        await _idle()
        assert DATA not in [kind for kind, _, _ in live.agent.drain()]
        assert _held(service) >= 150_000

        slow.connection.read()
        assert await live.agent.messages(2) == [(hmr_id, b"l" * 4097), (hmr_id, b"behind it")]
        for browser in (slow, hmr):
            browser.leave()
            await browser.ended()

    async def test_small_browser_messages_wait_once_the_spare_is_used_too(
        self, app, live, install, more_live, monkeypatch, loop_time
    ):
        """The bound is for the account, also when its agents do not read their
        sockets. A browser that leaves does not wait for room."""
        mark, spare, count = 100_000, 100_000, 2000
        monkeypatch.setattr(memory_module, "SPARE_FOR_SMALL", spare)
        service = install(preview_held_bytes_per_account=mark)
        await _reannounce(app, live, service)
        agents = [live, *[await more_live(live.user_id) for _ in range(2)]]
        slow, slow_id = await _upgraded(app, live, "/slow")
        leaving, leaving_id = await _upgraded(app, live, "/leaving")
        sockets = [(owner, *await _upgraded(app, owner, "/hmr")) for owner in agents]
        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 150_000)
        await slow.next()
        for owner in agents:
            owner.agent.reading.clear()

        for _, browser, _ in sockets:
            for _ in range(count):
                browser.send_bytes(b"s")
        await _until(lambda: _held(service) >= mark + spare, "the end of the spare")
        await _idle()
        # The last one counts as a message and as a frame.
        assert _held(service) <= mark + spare + 2 * (1 + HELD_OVERHEAD)
        leaving.leave()
        await _idle()
        await loop_time.advance(11)
        await leaving.ended()

        slow.connection.read()
        for owner in agents:
            owner.agent.reading.set()
        for owner, browser, stream_id in sockets:
            assert await owner.agent.messages(count) == [(stream_id, b"s")] * count
            browser.leave()
            await browser.ended()
        assert live.agent.resets(leaving_id) == [{"code": "cancelled"}]
        assert _held(service) == 0
        slow.leave()
        await slow.ended()

    @pytest.mark.parametrize("answers", ["one large", "many small"])
    async def test_a_dev_server_that_answers_before_it_reads_on_gets_all(
        self, app, live, install, answers
    ):
        """The messages that wait for such a dev server hold the mark. Without
        credit for its answers it would never take them."""
        size = 400_000
        service = install(preview_held_bytes_per_account=4 * size)
        await _reannounce(app, live, service)
        sockets = [await _upgraded(app, live, f"/{n}") for n in range(6)]
        for browser, _ in sockets:
            for turn in range(3):
                browser.send_bytes(bytes([turn]) * size)
        # More than the credit of a stream in both cases.
        parts = 1 if answers == "one large" else 400

        await _answers_before_it_reads_on(
            live.agent, [stream_id for _, stream_id in sockets], 3,
            lambda message: [message[:size // parts]] * parts,
        )

        await _idle()
        expected = [
            {"type": "websocket.send", "bytes": bytes([turn]) * (size // parts)}
            for turn in range(3) for _ in range(parts)
        ]
        complete = all(browser.pending() == expected for browser, _ in sockets)
        assert complete
        assert service.sample()["preview_account_waits"] > 0
        assert _held(service) == 0
        for browser, _ in sockets:
            browser.leave()
            await browser.ended()

    @pytest.mark.parametrize("news, answer", [(0, 100_000), (0, 400_000), (3, 100_000)], ids=[
        "answers", "an answer above the credit", "answers after the credit was used",
    ])
    async def test_a_dev_server_that_answers_first_gets_the_last_messages_at_the_mark(
        self, app, live, install, news, answer
    ):
        """Nobody takes the answers for a browser that left. So they hold no
        memory, and need no room of the account."""
        service = install(preview_held_bytes_per_account=100_000)
        await _reannounce(app, live, service)
        live.agent.answers_end = False
        slow, slow_id = await _upgraded(app, live, "/slow")
        browser, stream_id = await _upgraded(app, live, "/save")
        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 150_000)
        await slow.next()
        for _ in range(news):
            await live.agent.message(stream_id, b"n" * 80_000)
            await browser.next()
        for turn in range(4):
            browser.send_bytes(bytes([turn]))
        await _idle()
        browser.leave()
        await _idle()

        await _answers_before_it_reads_on(live.agent, [stream_id], 4, lambda _: [b"y" * answer])

        live.agent.send_frame(END, stream_id)
        await browser.ended()
        live.agent.drain()
        assert live.agent.resets(stream_id) == []
        live.agent.answers_end = True
        slow.connection.read()
        slow.leave()
        await slow.ended()
        assert _held(service) == 0

    async def test_browsers_that_hold_the_mark_alone_stop_the_credit(self, app, live, install):
        """Bytes on their way to the agent do not stop it, also when more of
        them wait."""
        service = install(preview_held_bytes_per_account=1_000_000)
        await _reannounce(app, live, service)
        upload, _ = await _upgraded(app, live, "/upload")
        slow, slow_id = await _upgraded(app, live, "/slow")
        quick, quick_id = await _upgraded(app, live, "/quick")
        upload.send_bytes(b"u" * 1_500_000)
        await _idle()
        live.agent.drain()
        assert _held(service) >= 1_500_000

        await live.agent.message(quick_id, b"news")
        await _idle()
        assert _credit(live.agent) == {quick_id: 5}

        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 1_100_000)
        await slow.next()
        await _idle()
        live.agent.drain()
        await live.agent.message(quick_id, b"news")
        await _idle()
        assert _credit(live.agent) == {}

        slow.connection.read()
        await _idle()
        assert _credit(live.agent)[quick_id] == 5
        for browser in (upload, slow, quick):
            browser.leave()
        live.agent.send_frame(RESET, 1, b'{"code": "upstream_error"}')
        for browser in (upload, slow, quick):
            await browser.ended()

    @pytest.mark.parametrize("reads", [True, False], ids=["read at once", "not read"])
    async def test_one_unfinished_message_at_a_time_gets_credit(self, app, live, install, reads):
        """The next one follows when the message is complete, and does not
        wait for the browser that gets it."""
        service = install(preview_held_bytes_per_account=1_000_000)
        await _reannounce(app, live, service)
        upload, upload_id = await _upgraded(app, live, "/upload")
        first, first_id = await _upgraded(app, live, "/first")
        second, second_id = await _upgraded(app, live, "/second")
        upload.send_bytes(b"u" * 1_500_000)
        await _idle()
        live.agent.drain()

        for stream_id in (first_id, second_id):
            await live.agent.message(stream_id, b"x" * 100_000, last=False)
        await _idle()
        assert list(_credit(live.agent)) == [first_id]

        if not reads:
            first.connection.reading.clear()
        await live.agent.message(first_id, b"end")
        assert len((await first.next())["bytes"]) == 100_003
        await _idle()
        assert _credit(live.agent).get(second_id) == 100_002
        first.connection.read()
        for browser in (upload, first, second):
            browser.leave()
        live.agent.send_frame(RESET, upload_id, b'{"code": "upstream_error"}')
        for browser in (upload, first, second):
            await browser.ended()

    async def test_a_complete_message_takes_no_turn(self, app, live, install):
        """Its credit can still wait from the time when it was unfinished."""
        service = install(preview_held_bytes_per_account=1_000_000)
        await _reannounce(app, live, service)
        upload, upload_id = await _upgraded(app, live, "/upload")
        first, first_id = await _upgraded(app, live, "/first")
        slow, slow_id = await _upgraded(app, live, "/slow")
        third, third_id = await _upgraded(app, live, "/third")
        upload.send_bytes(b"u" * 1_500_000)
        await _idle()
        live.agent.drain()
        for stream_id in (first_id, slow_id, third_id):
            await live.agent.message(stream_id, b"x" * 100_000, last=False)
        await _idle()
        assert list(_credit(live.agent)) == [first_id]

        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"end")
        await slow.next()
        await live.agent.message(first_id, b"end")
        await first.next()
        await _idle()

        assert _credit(live.agent) == {first_id: 4, third_id: 100_002}
        for browser in (upload, first, slow, third):
            browser.leave()
        live.agent.send_frame(RESET, upload_id, b'{"code": "upstream_error"}')
        for browser in (upload, first, slow, third):
            await browser.ended()

    async def test_a_message_that_completes_gives_no_credit_out(self, app, live, install):
        """Its count moves from the fragments to the whole message. The account
        stays at its mark all the time."""
        service = install(preview_held_bytes_per_account=500_000)
        await _reannounce(app, live, service)
        slow, slow_id = await _upgraded(app, live, "/slow")
        quick, quick_id = await _upgraded(app, live, "/quick")
        slow.connection.reading.clear()
        await live.agent.message(slow_id, b"x" * 1_000_000, last=False)
        await live.agent.message(quick_id, b"news")
        await quick.next()
        await _idle()
        live.agent.drain()

        await live.agent.message(slow_id, b"end")
        await slow.next()
        await _idle()

        assert _credit(live.agent) == {}
        assert _held(service) >= 1_000_000
        for browser in (slow, quick):
            browser.leave()
            await browser.ended()

    async def test_small_fragments_count_at_least_what_they_cost(
        self, app, live, service, monkeypatch
    ):
        payload = b"ab"
        monkeypatch.setattr(
            host_module, "MAX_WS_BUFFERED_PER_AGENT", 1000 * (len(payload) + HELD_OVERHEAD)
        )
        browser, stream_id = await _upgraded(app, live, "/hmr")
        package = tracemalloc.Filter(True, str(Path(host_module.__file__).parent / "*"))
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot().filter_traces([package])
            for _ in range(1000):
                live.agent.send_frame(DATA, stream_id, bytes([0]) + payload)
            await _until(lambda: _held(service) >= 1000 * len(payload), "the fragments")
            await _idle()
            await _idle()
            live.agent.pending()
            after = tracemalloc.take_snapshot().filter_traces([package])
        finally:
            tracemalloc.stop()

        cost = sum(stat.size_diff for stat in after.compare_to(before, "filename"))
        assert 1000 * len(payload) < cost <= _held(service)
        assert browser.pending() == []
        live.agent.send_frame(DATA, stream_id, bytes([0]) + payload)
        assert await browser.closed() == 1009
        await browser.ended()
        assert _held(service) == 0

    @pytest.mark.parametrize("place", ["inbox", "upload", "agent queue"])
    async def test_what_waits_in_a_stream_counts_until_the_stream_ends(
        self, app, live, service, loop_time, place
    ):
        if place == "upload":
            # More than the credit of a stream.
            browser = live.page(
                "/upload", method="POST",
                headers=[live.cookie, ("content-length", "400000")], body=[b"x" * 400_000],
            )
            stream_id, _ = await live.agent.opened()
            before, waits = 0, 400_000 + HELD_OVERHEAD
        elif place == "inbox":
            browser, stream_id = await _upgraded(app, live, "/slow")
            browser.connection.reading.clear()
            await live.agent.message(stream_id, b"x")
            await browser.next()
            await _idle()
            before, waits = _held(service), 100 * (2 + HELD_OVERHEAD)
            for _ in range(100):
                await live.agent.message(stream_id, b"y")
        else:
            browser, stream_id = await _upgraded(app, live, "/hmr")
            await _hold(live, service)
            before, waits = _held(service), 1000 + 1 + frames_module.FRAME_HEADER_SIZE + 64
            browser.send_bytes(b"x" * 1000)
        await _idle()

        assert _held(service) == before + waits
        if place == "upload":
            live.agent.send_frame(RESET, stream_id, b'{"code": "upstream_error"}')
        else:
            browser.leave()
            await _idle()
            await loop_time.advance(11)
        await _until(browser.task.done, "the end of the request")
        live.agent.reading.set()
        await _idle()
        assert _held(service) == 0

    async def test_a_message_of_16_mib_passes_in_each_direction(self, app, live, service):
        browser, stream_id = await _upgraded(app, live, "/large")
        data = bytes(range(256)) * 65536

        browser.send_bytes(data)
        [(_, sent)] = await live.agent.messages(1)
        await live.agent.message(stream_id, data)
        received = (await browser.next())["bytes"]

        # Compared here: a failed assert would print both.
        same = sent == data and received == data
        assert same
        await _idle()
        assert _held(service) == 0
        browser.leave()
        await browser.ended()

    async def test_a_reset_replaces_the_credit_that_waits_for_the_mark(
        self, app, live, install, loop_time
    ):
        """The stream's own frames for the agent keep its account at the mark.
        They go with the stream, and its credit must not go out then."""
        service = install(preview_held_bytes_per_account=50_000)
        await _reannounce(app, live, service)
        browser, stream_id = await _upgraded(app, live, "/hmr")
        await _hold(live, service)
        browser.send_bytes(b"x" * 60_000)
        await _idle()
        await live.agent.message(stream_id, b"news")
        await browser.next()
        await _idle()

        browser.leave()
        await _idle()
        await loop_time.advance(11)
        await browser.ended()

        assert [(kind, sid) for kind, sid, _ in await _read_again(live)] == [(RESET, stream_id)]


class TestUpgradeLimit:
    async def test_a_handshake_above_the_limit_waits_and_then_gets_503(
        self, app, live, install, more_live, other_user, loop_time
    ):
        """The limit is for the account, over its agents. A handshake that
        waits takes no stream from the pages."""
        service = install(preview_upgrades_per_account=2)
        await _reannounce(app, live, service)
        laptop, other = await more_live(live.user_id), await more_live(other_user)
        opened = [
            (live, *await _upgraded(app, live, "/1")), (laptop, *await _upgraded(app, laptop, "/2")),
        ]
        waiting = [_websocket(app, live, "/late") for _ in range(MAX_STREAMS_PER_GRANT)]
        await _idle()

        _, page = await _served(live, live.page("/", headers=[live.cookie]))
        assert page.status == 200
        opened.append((other, *await _upgraded(app, other, "/theirs")))
        await loop_time.advance(29)
        assert not any(browser.task.done() for browser in waiting)
        await loop_time.advance(2)
        answers = [await browser.next() for browser in waiting]

        assert {(a["type"], a["status"]) for a in answers} == {("websocket.http.response.start", 503)}
        live.agent.drain()
        assert [orjson.loads(f[2])["target"] for f in live.agent.opens()] == ["/1", "/"]
        for owner, browser, stream_id in opened:
            browser.send_bytes(b"up")
            assert await owner.agent.messages(1) == [(stream_id, b"up")]
            await owner.agent.message(stream_id, b"down")
            assert await browser.next() == {"type": "websocket.send", "bytes": b"down"}
            browser.leave()
            await browser.ended()

    async def test_a_place_is_free_once_the_browser_took_all_that_was_sent(
        self, app, live, install
    ):
        """A browser that closes and does not read still holds memory here."""
        service = install(preview_upgrades_per_account=1)
        await _reannounce(app, live, service)
        browser, stream_id = await _upgraded(app, live, "/first")
        browser.connection.reading.clear()
        await live.agent.message(stream_id, b"x" * 1000)
        await browser.next()
        later = _websocket(app, live, "/later")

        browser.send_close()
        await _idle()
        assert service.sample()["preview_streams"] == 0
        assert _held(service) >= 1000
        live.agent.drain()
        assert len(live.agent.opens()) == 1

        browser.connection.read()
        await browser.ended()
        _, request = await live.agent.opened()
        assert request["target"] == "/later"
        later.leave()
        await later.ended()

    async def test_the_slot_of_a_closed_websocket_waits_for_the_end_of_the_agent(
        self, app, live, service, loop_time, monkeypatch
    ):
        """The agent counts the stream until the dev server answered the close,
        and it resets a stream above its limit."""
        monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 1)
        live.agent.answers_end = False
        browser, stream_id = await _upgraded(app, live, "/hmr")
        waiting = live.page("/next", headers=[live.cookie])
        await _idle()

        browser.leave()
        # Longer than the agent waits for the dev server.
        await loop_time.advance(8.5)
        live.agent.drain()
        assert len(live.agent.opens()) == 1
        live.agent.send_frame(END, stream_id)
        await _idle()

        live.agent.drain()
        assert len(live.agent.opens()) == 2
        await live.agent.respond(live.agent.opens()[1][1], 200, (), b"next")
        assert (await waiting.response()).body == b"next"
        await browser.ended()
        assert live.agent.resets(stream_id) == []

    async def test_the_last_frame_of_an_ended_socket_keeps_the_limit(
        self, app, live, install, loop_time
    ):
        """A slow agent takes it after the account opened its next socket."""
        service = install(preview_upgrades_per_account=1)
        await _reannounce(app, live, service)
        first, _ = await _upgraded(app, live, "/first")
        live.agent.reading.clear()
        first.leave()
        await _idle()
        await loop_time.advance(11)
        await first.ended()
        second = _websocket(app, live, "/second")
        await _idle()
        live.agent.reading.set()
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 101)
        assert (await second.next())["type"] == "websocket.accept"

        third = _websocket(app, live, "/third")
        await _idle()

        live.agent.drain()
        targets = [orjson.loads(f[2])["target"] for f in live.agent.opens()]
        assert targets == ["/first", "/second"]
        assert service.sample()["preview_upgrades"] == 1
        for browser in (third, second):
            browser.leave()
            await browser.ended()

    @pytest.mark.parametrize("waits_for", ["a place", "the dev server"])
    async def test_a_client_that_sends_before_the_answer_gives_its_place_up(
        self, app, live, install, waits_for
    ):
        """uvicorn reads no more after the message, so the relay could not see
        that this client left. A browser sends nothing before the answer."""
        service = install(preview_upgrades_per_account=1)
        await _reannounce(app, live, service)
        opened = [await _upgraded(app, live, "/open")] if waits_for == "a place" else []
        early = _websocket(app, live, "/early")
        await _idle()
        later = _websocket(app, live, "/later")
        await _idle()

        early.send_bytes(b"early")
        await early.ended()

        assert early.pending() == []
        for browser, _ in opened:
            assert not browser.task.done()
            browser.leave()
            await browser.ended()
        await _idle()
        live.agent.drain()
        targets = {f[1]: orjson.loads(f[2])["target"] for f in live.agent.opens()}
        first = "/open" if opened else "/early"
        assert list(targets.values()) == [first, "/later"]
        if not opened:
            assert live.agent.resets(min(targets)) == [{"code": "cancelled"}]
        later.leave()
        await later.ended()
        assert service.sample()["preview_upgrades"] == 0

    @pytest.mark.parametrize("size", [400_000, 1000], ids=["no credit", "no END"])
    async def test_a_browser_that_left_gives_its_place_up_when_the_agent_does_no_more(
        self, app, live, install, loop_time, monkeypatch, size
    ):
        """The agent takes no more data, or has all and never answers the END."""
        monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 1)
        service = install(preview_upgrades_per_account=1)
        await _reannounce(app, live, service)
        live.agent.answers_end = False
        browser, stream_id = await _upgraded(app, live, "/first")
        browser.send_bytes(b"x" * size)
        browser.send_bytes(b"next")
        await _idle()
        browser.leave()
        later = _websocket(app, live, "/later")
        await _idle()

        await loop_time.advance(9)
        live.agent.drain()
        assert (len(live.agent.opens()), live.agent.resets(stream_id)) == (1, [])
        await loop_time.advance(2)

        await browser.ended()
        _, request = await live.agent.opened()
        assert request["target"] == "/later"
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
        later.leave()
        await later.ended()
        assert _held(service) == 0

    async def test_what_a_browser_sent_before_it_left_still_reaches_a_slow_dev_server(
        self, app, live, service, loop_time
    ):
        """The agent drops what it still has when it gets a RESET, so none may
        come before its own END. The dev server answers before it reads on."""
        live.agent.answers_end = False
        browser, stream_id = await _upgraded(app, live, "/save")
        browser.send_bytes(b"x" * 800_000)
        browser.send_text("last \N{PARTY POPPER}")
        await _idle()
        browser.leave()

        def received(kind: int) -> list[bytes]:
            live.agent.drain()
            return [f[2] for f in live.agent.frames if f[:2] == (kind, stream_id)]

        for taken in range(14):
            await loop_time.advance(9)
            live.agent.send_frame(WINDOW, stream_id, encode_window(len(received(DATA)[taken])))
            await live.agent.message(stream_id, b"y" * 100_000)
        await _idle()

        data = received(DATA)
        assert b"".join(payload[1:] for payload in data) == (
            b"x" * 800_000 + "last \N{PARTY POPPER}".encode()
        )
        assert [payload[0] for payload in data[-2:]] == [WS_LAST, WS_LAST | WS_TEXT]
        assert (len(data), received(END), received(RESET)) == (14, [b""], [])
        live.agent.send_frame(END, stream_id)
        await browser.ended()
        await _idle()
        assert received(RESET) == []
        assert _held(service) == 0

    async def test_what_a_browser_sent_before_it_left_waits_for_an_agent_that_reads_slowly(
        self, app, live, service, loop_time
    ):
        browser, stream_id = await _upgraded(app, live, "/save")
        await _hold(live, service)
        sent = [b"%d" % number for number in range(6)]
        for data in sent:
            browser.send_bytes(data)
        await _idle()
        browser.leave()
        await _idle()
        # The dev server does not know yet that the browser left.
        await live.agent.message(stream_id, b"news")

        for _ in range(10):
            await loop_time.advance(4)
            # The agent takes one message.
            live.agent.reading.set()
            live.agent.reading.clear()
        frames = await _read_again(live)
        await browser.ended()

        assert [(kind, payload) for kind, _, payload in frames if kind != WINDOW] == [
            *((DATA, bytes([WS_LAST]) + data) for data in sent),
            (END, b""),
        ]
        assert _held(service) == 0

    async def test_a_message_that_a_browser_left_behind_is_freed_while_its_own_ones_wait(
        self, app, live, service
    ):
        """No count holds it any more, and a slow agent can keep the stream open
        for minutes."""
        browser, stream_id = await _upgraded(app, live, "/save")
        await _hold(live, service)
        browser.send_bytes(b"last")
        await _idle()
        browser.leave()
        await _idle()
        tracemalloc.start()
        try:
            await live.agent.message(stream_id, b"x" * 200_000)
            await _idle()
            gc.collect()
            left = tracemalloc.take_snapshot().filter_traces(
                [tracemalloc.Filter(True, host_module.__file__)]
            )
        finally:
            tracemalloc.stop()

        assert not browser.task.done()
        size = sum(stat.size for stat in left.statistics("filename"))
        assert size < 10_000, f"{size} bytes held for a browser that left"

    @pytest.mark.parametrize("limit, request_args", [
        # 10,000 bytes and the overhead of a request.
        (40_000, {"headers": [("x-big", "x" * 10_000)]}),
        # 64 KiB for the body that waits here, and the overhead.
        (150_000, {
            "method": "POST", "headers": [("content-length", "100000")], "body": [b"x" * 100_000],
        }),
    ], ids=["headers", "uploads"])
    async def test_waiting_requests_with_too_many_bytes_get_503_at_once(
        self, app, live, service, monkeypatch, limit, request_args
    ):
        monkeypatch.setattr(service_module, "MAX_STREAMS_PER_GRANT", 1)
        monkeypatch.setattr(service_module, "MAX_WAITING_BYTES_PER_ACCOUNT", limit)
        first = live.page("/first", headers=[live.cookie])
        first_id, _ = await live.agent.opened()
        large = {**request_args, "headers": [live.cookie, *request_args["headers"]]}
        waiting = [live.page("/", **large) for _ in range(5)]
        small = live.page("/", headers=[live.cookie])
        await _idle()

        assert [page.status for page in waiting] == [None, None, 503, 503, 503]
        assert small.status is None
        await live.agent.respond(first_id, 200, (), b"first")
        await first.response()
        for page in (*waiting[:2], small):
            assert (await _served(live, page))[1].status == 200


class TestRelayMark:
    """The total of all accounts. The mark of an account is out of the way."""

    @pytest.fixture
    async def limited(self, app, live, install) -> PreviewService:
        service = install(
            preview_held_bytes_per_account=10_000_000, preview_held_bytes_total=500_000
        )
        await _reannounce(app, live, service)
        return service

    async def _slow(self, app, owner: Live, size: int) -> tuple[AsgiSocket, int]:
        """A browser that did not take a message of ``size`` bytes."""
        browser, stream_id = await _upgraded(app, owner, "/slow")
        browser.connection.reading.clear()
        await owner.agent.message(stream_id, b"x" * size)
        await browser.next()
        await _idle()
        return browser, stream_id

    async def test_the_account_that_holds_the_most_loses_its_streams(
        self, app, live, limited, more_live, other_user, loop_time
    ):
        largest = await more_live(other_user)
        slow, slow_id = await self._slow(app, largest, 400_000)
        idle, idle_id = await _upgraded(app, largest, "/hmr")
        waiting = largest.page("/waiting", headers=[largest.cookie])
        waiting_id, _ = await largest.agent.opened()
        running = largest.page("/running", headers=[largest.cookie])
        running_id, _ = await largest.agent.opened()
        largest.agent.head(running_id, 200)
        page = live.page("/page", headers=[live.cookie])
        page_id, _ = await live.agent.opened()
        assert _held(limited) < 500_000
        kept, kept_id = await self._slow(app, live, 200_000)
        assert _held(limited) > 600_000

        await loop_time.advance(9)
        assert slow.pending() == idle.pending() == []
        await loop_time.advance(2)

        # Its connection is dropped: a close would wait behind the message.
        assert (slow.connection.lost, slow.pending()) == (True, [])
        assert await idle.closed() == 1013
        assert (await waiting.response()).status == 503
        assert pages.BUSY[0].encode() in waiting.body
        with pytest.raises(PreviewResponseAborted):
            await running.response()
        await _idle()
        for stream_id in (slow_id, idle_id, waiting_id, running_id):
            assert largest.agent.resets(stream_id) == [{"code": "cancelled"}]
        assert limited.sample()["preview_relay_full_resets"] == 4
        assert 200_000 <= _held(limited) < 300_000

        await loop_time.advance(30)
        kept.connection.read()
        await live.agent.message(kept_id, b"next")
        assert await kept.next() == {"type": "websocket.send", "bytes": b"next"}
        await live.agent.respond(page_id, 200, (), b"page")
        assert (await page.response()).body == b"page"
        assert limited.sample()["preview_relay_full_resets"] == 4
        kept.leave()
        for browser in (kept, slow, idle):
            await browser.ended()

    async def test_what_uvicorn_reads_ahead_counts_for_the_relay_but_holds_no_account_back(
        self, app, live, install, more_live, other_user, loop_time
    ):
        """It waits while the account is at its mark, so it must not keep it there."""
        service = install(
            preview_held_bytes_per_account=100_000, preview_held_bytes_total=500_000
        )
        await _reannounce(app, live, service)
        largest = await more_live(other_user)
        kept, _ = await self._slow(app, live, 200_000)
        early, early_id = await _upgraded(app, largest, "/upload")
        early.connection.reads_ahead(400_000)
        assert _held(service) > 600_000

        early.send_bytes(b"x" * 5000)
        assert await largest.agent.messages(1) == [(early_id, b"x" * 5000)]
        await largest.agent.message(early_id, b"answer")
        assert (await early.next())["bytes"] == b"answer"
        await _idle()
        assert _credit(largest.agent) == {early_id: 7}
        await loop_time.advance(9)
        assert early.pending() == []
        await loop_time.advance(2)

        assert await early.closed() == 1013
        await early.ended()
        assert 200_000 <= _held(service) < 300_000
        await loop_time.advance(30)
        assert not kept.connection.lost
        kept.leave()
        await kept.ended()

    async def test_a_message_that_the_relay_takes_from_uvicorn_does_not_restart_the_wait(
        self, app, live, limited, loop_time
    ):
        """It holds memory all the time: before, in uvicorn, and after, on its way
        to the agent. So the total stays above the mark."""
        slow, _ = await self._slow(app, live, 300_000)
        browser, _ = await _upgraded(app, live, "/upload")

        async def send() -> None:
            browser.send_bytes(b"x" * 400_000)
            browser.connection.reads_ahead(400_000)
            await _idle()

        await send()
        await send()
        for _ in range(2):
            await loop_time.advance(4.5)
            await live.agent.messages(1)
            await _idle()
            assert _held(limited) > 700_000
            await send()
        assert not slow.connection.lost
        await loop_time.advance(2)

        assert slow.connection.lost
        for socket in (slow, browser):
            await socket.ended()

    async def test_the_next_account_follows_while_the_total_stays_above_the_mark(
        self, app, live, limited, more_live, other_user, loop_time
    ):
        largest, _ = await self._slow(app, await more_live(other_user), 900_000)
        second, _ = await self._slow(app, live, 600_000)

        await loop_time.advance(10.5)
        assert (largest.connection.lost, second.connection.lost) == (True, False)
        await loop_time.advance(1)

        assert second.connection.lost
        assert _held(limited) == 0
        for browser in (largest, second):
            await browser.ended()

    async def test_a_total_that_falls_below_the_mark_in_time_resets_nothing(
        self, app, live, limited, loop_time
    ):
        browser, stream_id = await self._slow(app, live, 600_000)
        for _ in range(3):
            await loop_time.advance(9)
            browser.connection.read()
            await _idle()
            assert _held(limited) == 0
            browser.connection.reading.clear()
            await live.agent.message(stream_id, b"x" * 600_000)
            await browser.next()
            await _idle()
        assert not browser.connection.lost

        await loop_time.advance(11)
        assert browser.connection.lost
        await browser.ended()

    async def test_a_stream_that_failed_just_before_keeps_its_own_answer(self, app, live, limited):
        """The drop empties what waits for the browser, and with it the end of
        a stream whose reader did not run yet."""
        page = live.page("/", headers=[live.cookie])
        stream_id, _ = await live.agent.opened()
        await _idle()
        stream = limited._sockets[live.agent_id]._streams[stream_id]

        stream.fail("connect_failed")
        stream.account.drop()

        assert (await page.response()).status == 502
        assert _held(limited) == 0

    async def test_an_upload_to_an_agent_that_does_not_read_is_freed(
        self, app, live, limited, monkeypatch, loop_time
    ):
        """Its bytes wait in three places: the part that waits for room, the
        queue, and the frame on its way."""
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 300_000)
        await _hold(live, limited)
        uploads = [
            live.page(
                f"/{n}", method="POST",
                headers=[live.cookie, ("content-length", "200000")], body=[b"x" * 200_000],
            )
            for n in range(4)
        ]
        await _idle()
        assert _held(limited) > 800_000

        await loop_time.advance(10.5)

        assert [(await page.response()).status for page in uploads] == [503] * 4
        assert _held(limited) < 1000


# Metrics and logs -----------------------------------------------------------------


class _Recorder:
    def __init__(self) -> None:
        self.samples: list[dict] = []

    def info(self, event: str, **fields) -> None:
        if event == "monitoring.sample":
            self.samples.append(fields)


async def test_monitoring_sample_shows_the_preview_counters(app, live, service, monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(monitoring, "logger", recorder)
    page = live.page(
        "/a", method="POST",
        headers=[live.cookie, ("content-length", "10")], body=[b"0123456789"],
    )
    stream_id, _ = await live.agent.opened()
    assert await live.agent.request_body(stream_id) == b"0123456789"
    monitoring._emit_sample(app.state.routing, 0.0, 0.0, service)
    await live.agent.respond(stream_id, 200, (), b"abc")
    await page.response()
    refused = live.page("/b", headers=[live.cookie])
    failed_id, _ = await live.agent.opened()
    live.agent.send_frame(RESET, failed_id, b'{"code": "connect_failed"}')
    await refused.response()
    monitoring._emit_sample(app.state.routing, 0.0, 0.0, service)

    during, after = recorder.samples
    assert (during["preview_sockets"], during["preview_streams"]) == (1, 1)
    assert refused.status == 502
    assert f"port {PORT}".encode() in refused.body
    assert after.pop("preview_held_bytes_peak") == after.pop("preview_held_bytes_account_peak") > 0
    assert {key: after[key] for key in after if key.startswith("preview_")} == {
        "preview_bytes_in": live.agent.bytes_in,
        "preview_bytes_out": live.agent.bytes_out,
        # auth, grants, HEAD, DATA, END and RESET
        "preview_frames_in": 6,
        "preview_streams_opened": 2,
        "preview_stream_resets": 1,
        "preview_budget_refusals": 0,
        "preview_header_refusals": 0,
        "preview_sockets_stalled": 0,
        "preview_violations": 0,
        "preview_sockets": 1,
        "preview_streams": 0,
        "preview_upgrades": 0,
        "preview_upgrade_waits": 0,
        "preview_held_bytes": 0,
        "preview_account_waits": 0,
        "preview_relay_full_resets": 0,
    }


async def test_monitoring_sample_shows_the_held_memory(app, live, install, monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(monitoring, "logger", recorder)
    service = install(preview_held_bytes_per_account=5_000, preview_upgrades_per_account=1)
    await _reannounce(app, live, service)
    browser, stream_id = await _upgraded(app, live, "/hmr")
    waiting = _websocket(app, live, "/later")
    browser.connection.reading.clear()
    await live.agent.message(stream_id, b"x" * 10_000)
    await browser.next()
    await _idle()
    monitoring._emit_sample(app.state.routing, 0.0, 0.0, service)
    for socket in (waiting, browser):
        socket.leave()
        await socket.ended()
    await _idle()
    monitoring._emit_sample(app.state.routing, 0.0, 0.0, service)

    during, after = recorder.samples
    fields = (
        "preview_upgrades", "preview_upgrade_waits", "preview_account_waits",
        "preview_relay_full_resets",
    )
    assert during["preview_held_bytes"] >= 10_000
    assert [during[field] for field in fields] == [1, 1, 1, 0]
    assert after["preview_held_bytes"] == 0
    assert [after[field] for field in fields] == [0, 1, 1, 0]
    peaks = (after["preview_held_bytes_peak"], after["preview_held_bytes_account_peak"])
    assert min(peaks) >= during["preview_held_bytes"]


async def test_no_preview_path_query_header_or_body_reaches_a_log(app, live, capsys, monkeypatch):
    secrets = (
        "s3cr3t-path", "s3cr3t-query", "s3cr3t-header", "s3cr3t-body", "s3cr3t-answer", live.value,
    )
    monkeypatch.setattr(host_module, "MAX_RESPONSE_BODY", MAX_DATA)
    configure_logging(SimpleNamespace(log_format="json", log_level="DEBUG"))
    try:
        control = await live.page(
            "/api/version?control-marker=1", host="testserver", log_like_uvicorn=True
        ).response()
        assert control.status == 200

        served = live.page(
            "/s3cr3t-path?q=s3cr3t-query", method="POST", log_like_uvicorn=True,
            headers=[live.cookie, ("x-note", "s3cr3t-header"), ("content-length", "11")],
            body=[b"s3cr3t-body"],
        )
        stream_id, _ = await live.agent.opened()
        await live.agent.request_body(stream_id)
        await live.agent.respond(stream_id, 200, (("x-answer", "s3cr3t-answer"),), b"s3cr3t-answer")
        await served.response()

        await live.page("/s3cr3t-path?q=s3cr3t-query", log_like_uvicorn=True).response()

        aborted = live.page(
            "/s3cr3t-path/big?q=s3cr3t-query", headers=[live.cookie], log_like_uvicorn=True
        )
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 200)
        await live.agent.body(stream_id, b"s3cr3t-answer".ljust(2 * MAX_DATA, b"."))
        with pytest.raises(PreviewResponseAborted):
            await aborted.response()

        browser = AsgiSocket(
            app, "/s3cr3t-path/hmr?q=s3cr3t-query",
            headers=[("host", live.host), ("origin", live.origin), live.cookie],
        )
        stream_id, _ = await live.agent.opened()
        live.agent.head(stream_id, 101)
        assert (await browser.next())["type"] == "websocket.accept"
        browser.leave()
        await browser.ended()

        live.agent.send_text("s3cr3t-answer")
        assert await live.agent.closed() == 1008
        await live.agent.ended()
    finally:
        shutdown_logging()

    out = capsys.readouterr().out
    assert "control-marker" in out, "the capture sees uvicorn's lines of other hosts"
    assert "preview.stream_reset" in out
    assert "preview.socket_violation" in out
    for secret in secrets:
        assert secret not in out


# Store ----------------------------------------------------------------------------


async def test_usage_rows_add_up_and_go_with_their_account_and_age(db):
    first = await db.create_user(email="first@test.local", password_hash="h")
    second = await db.create_user(email="second@test.local", password_hash="h")
    old_day = "2000-01-01"
    await db.add_preview_usage([(first, DAY, 30), (second, DAY, 5), (first, old_day, 7)])
    # A row of an account that is gone is skipped, not a failed batch.
    await db.add_preview_usage([(first, DAY, 12), ("no-such-user", DAY, 99)])

    assert await db.get_preview_bytes(first, DAY) == 42
    assert await db.get_preview_bytes_total(DAY) == 47

    await app_module._purge_expired_rows(db)
    await db.delete_user(second)

    assert await db.get_preview_bytes(first, old_day) == 0
    assert await db.get_preview_bytes(first, DAY) == 42
    assert await db.get_preview_bytes_total(DAY) == 42
