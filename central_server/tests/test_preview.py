"""Dev-server previews, relay side (PROTOCOL.md, "Dev-server preview").

A fake agent drives ``/ws/agent-preview`` straight through the ASGI app, and
each browser request is one ASGI call whose ``Host`` is a preview host, as
Caddy passes it on. The service clock and the UTC day are pinned; no test
opens a socket or sleeps.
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
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import orjson
import pytest

from central_server import app as app_module
from central_server import monitoring
from central_server.logging_setup import configure_logging, shutdown_logging
from central_server.preview import frames as frames_module
from central_server.preview import host as host_module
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
)
from central_server.preview.host import PreviewResponseAborted
from central_server.preview.router import PreviewLaunchRequest, PreviewLaunchResponse
from central_server.preview.service import ACCESS_CACHE_SECONDS, PreviewService
from central_server.preview.usage import UsageMeter
from central_server.relay.envelope import CH_CONTROL, PROTOCOL_VERSION, encode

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


# Fakes ----------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def _until(condition, what: str = "the condition") -> None:
    """Yield to the loop until ``condition()`` holds."""
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError(f"{what} never held")


async def _idle() -> None:
    """Let every task that can run, run."""
    for _ in range(200):
        await asyncio.sleep(0)


class AsgiSocket:
    """One WebSocket client driven straight through the ASGI app."""

    def __init__(self, app, path: str, *, headers=(), send_gate: asyncio.Event | None = None) -> None:
        self._to_app: asyncio.Queue[dict] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict] = asyncio.Queue()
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
            "extensions": {"websocket.http.response": {}},
        }
        self._to_app.put_nowait({"type": "websocket.connect"})
        # While the gate is closed, the app's send of a message waits, as
        # for a browser that reads slowly.
        self._send_gate = send_gate
        self.task = asyncio.create_task(app(scope, self._to_app.get, self._send))
        self.close_code: int | None = None

    async def _send(self, message: dict) -> None:
        if self._send_gate is not None and message["type"] == "websocket.send":
            await self._send_gate.wait()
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

    def leave(self, code: int = 1000) -> None:
        self._to_app.put_nowait({"type": "websocket.disconnect", "code": code})

    async def closed(self) -> int | None:
        """The close code the app ends this socket with."""
        while True:
            message = await self.next()
            if message["type"] == "websocket.close":
                return self.close_code

    async def ended(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.task, timeout=5)


class FakeAgent(AsgiSocket):
    """The agent's end of ``/ws/agent-preview``. While ``reading`` is clear it
    takes no message from its socket, and what it sends still arrives. With
    ``holds_close`` a close waits for ``reading`` too."""

    def __init__(self, app) -> None:
        self.reading = asyncio.Event()
        self.reading.set()
        self.holds_close = False
        super().__init__(app, "/ws/agent-preview", send_gate=self.reading)
        self.frames: list[tuple[int, int, bytes]] = []
        self._credit: dict[int, int] = {}

    async def _send(self, message: dict) -> None:
        if self.holds_close and message["type"] == "websocket.close":
            await self.reading.wait()
        await super()._send(message)

    async def auth(self, agent_id: str, token: str) -> dict:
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
        self.send_frame(HEAD, stream_id, orjson.dumps(body))

    async def body(self, stream_id: int, data: bytes) -> None:
        """``DATA`` frames within the relay's credit, as the agent sends them."""
        for offset in range(0, len(data), MAX_DATA):
            piece = data[offset:offset + MAX_DATA]
            while self._credit.get(stream_id, INITIAL_WINDOW) < len(piece):
                await self.frame(WINDOW)
            self._credit[stream_id] = self._credit.get(stream_id, INITIAL_WINDOW) - len(piece)
            self.send_frame(DATA, stream_id, piece)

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


def _tunnel(app, agent_id: str, *, preview: bool = True, strict: bool = False):
    """A live tunnel in routing, as after an ``auth`` that offered ``preview``."""
    conn = app.state.routing.register_agent(agent_id, _mock_ws())
    conn.protocol_version = PROTOCOL_VERSION
    conn.preview = preview
    conn.strict_mode = strict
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


@pytest.fixture
async def live(app, service, registered_agent, viewer_user) -> Live:
    agent_id, token = registered_agent
    conn = _tunnel(app, agent_id)
    agent = await _connect(app, agent_id, token)
    agent.grants((GRANT, LABEL, PORT))
    label = service.host_label(agent_id, LABEL)
    await _until(lambda: service.grant_for_label(label) is not None, "the grant")
    state = Live(
        agent, agent_id, token, viewer_user["id"], conn,
        _pass(viewer_user["id"], agent_id, label=label), app, label,
    )
    yield state
    state.agent.leave()
    await state.agent.ended()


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


async def _served(live: Live, page: Page, data: bytes = b"ok", headers=()) -> tuple[dict, Page]:
    """Answer the page's stream on the agent; the OPEN and the response."""
    stream_id, request = await live.agent.opened()
    await live.agent.respond(stream_id, 200, headers or (("content-type", "text/plain"),), data)
    return request, await page.response()


async def _refused_before_the_agent(live: Live, page: Page) -> Page:
    await page.response()
    await _idle()
    live.agent.drain()
    assert live.agent.opens() == []
    return page


def _websocket(
    app, live: Live, path: str = "/hmr", *, headers=(), send_gate: asyncio.Event | None = None
) -> AsgiSocket:
    """A browser WebSocket to the live preview."""
    return AsgiSocket(
        app, path, headers=[("host", live.host), ("origin", live.origin), live.cookie, *headers],
        send_gate=send_gate,
    )


async def _upgraded(
    app, live: Live, path: str, *, send_gate: asyncio.Event | None = None
) -> tuple[AsgiSocket, int]:
    """A browser WebSocket on the live preview that the dev server accepted."""
    browser = _websocket(app, live, path, send_gate=send_gate)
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
            assert json.loads(text)["capabilities"] == {"plaintext_streams": True, "preview": True}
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

        assert auth_ok["capabilities"] == {"plaintext_streams": True}
        assert version["capabilities"] == {}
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
            ("strict tunnel", 4012),
            ("wrong token", 4001),
            ("first message not auth", 4001),
        ],
    )
    async def test_the_socket_is_refused(self, app, service, registered_agent, setup, code):
        agent_id, token = registered_agent
        if setup == "tunnel without preview":
            _tunnel(app, agent_id, preview=False)
        elif setup == "strict tunnel":
            _tunnel(app, agent_id, strict=True)
        elif setup != "no tunnel":
            _tunnel(app, agent_id)
        agent = FakeAgent(app)
        if setup == "first message not auth":
            assert (await agent.next())["type"] == "websocket.accept"
            agent.send_text(json.dumps({"type": "grants", "grants": []}))
            reply = await agent.next()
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
        # A strict or gone tunnel takes no new preview socket; a new one does.
        again = FakeAgent(app)
        reply = await again.auth(agent_id, token)
        if event == "new tunnel":
            assert json.loads(reply["text"]) == {"type": "auth_ok"}
            again.leave()
        else:
            assert reply["code"] == 4012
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
        _tunnel(app, agent_id)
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


# Grants -------------------------------------------------------------------------


class TestGrants:
    async def test_only_valid_grants_count(self, app, live, service, db, other_user):
        other_agent, other_token = await db.register_agent("other-pc", other_user)
        _tunnel(app, other_agent)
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
        _tunnel(app, other_agent)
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

    @pytest.mark.parametrize(
        ("case", "status", "code"),
        [
            ("unknown grant", 404, "grant_not_found"),
            ("agent offline", 409, "agent_offline"),
            ("strict agent", 403, "strict_mode"),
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
        elif case == "strict agent":
            live.conn.strict_mode = True
        elif case == "blocked account":
            await _reannounce(app, live, install(preview_blocked_emails=("viewer@test.local",)))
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
            await _reannounce(app, live, install(preview_user_daily_bytes=1000))
            await db.add_preview_usage([(live.user_id, DAY, 1000)])
        elif case == "relay budget used up":
            await _reannounce(app, live, install(preview_global_daily_bytes=1000))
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
        _tunnel(app, other_agent)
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
        assert page.header("referrer-policy") == ["no-referrer"]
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


# Response heads -----------------------------------------------------------------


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

    async def test_a_budget_used_up_by_the_last_byte_leaves_the_response_complete(
        self, app, live, install
    ):
        """An abort here would close a connection that the proxy may already
        use for another user's request."""
        service = install(preview_user_daily_bytes=5)
        await _reannounce(app, live, service)
        page = live.page("/", headers=[live.cookie])
        _, page = await _served(live, page, b"hello", headers=(("content-length", "5"),))

        assert (page.status, page.body, page.complete) == (200, b"hello", True)
        assert service.sample()["preview_stream_resets"] == 0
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

    async def test_a_full_agent_buffer_resets_only_that_stream(self, app, live, monkeypatch):
        monkeypatch.setattr(socket_module, "MAX_QUEUED_BYTES", 1000)
        upload = live.page(
            "/upload", method="POST",
            headers=[live.cookie, ("content-length", "5000")], body=[b"x" * 5000],
        )
        await live.agent.opened()
        await upload.response()
        _, after = await _served(live, live.page("/after", headers=[live.cookie]))

        assert upload.status == 503
        assert after.status == 200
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
        await _reannounce(app, live, service)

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
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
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

        assert await db.get_preview_bytes(live.user_id, DAY) == 3000
        restarted = UsageMeter(db, user_daily_bytes=3000, global_daily_bytes=0)
        assert await restarted.check(live.user_id) is True

    async def test_unfinished_websocket_messages_of_one_agent_share_one_buffer(
        self, app, live, service, monkeypatch
    ):
        """Fragments of messages that are still coming count against one
        buffer per agent. The stream that would go over it ends with 1009,
        the others go on, and the count goes back to 0."""
        piece = b"x" * (MAX_DATA - 1)
        monkeypatch.setattr(host_module, "MAX_WS_BUFFERED_PER_AGENT", 3 * len(piece))
        socket = service._sockets[live.agent_id]
        first, first_id = await _upgraded(app, live, "/first")
        second, second_id = await _upgraded(app, live, "/second")

        for _ in range(2):
            live.agent.send_frame(DATA, first_id, bytes([0]) + piece)
        await _until(lambda: socket.ws_buffered == 2 * len(piece), "the first two fragments")
        live.agent.send_frame(DATA, second_id, bytes([0]) + piece)
        live.agent.send_frame(DATA, second_id, bytes([0]) + piece)

        assert await second.closed() == 1009
        await _until(lambda: live.agent.resets(second_id), "the reset")
        assert live.agent.resets(second_id) == [{"code": "cancelled"}]
        await _until(lambda: socket.ws_buffered == 2 * len(piece), "the second stream's release")
        live.agent.send_frame(DATA, first_id, bytes([WS_LAST]) + b"end")
        assert await first.next() == {"type": "websocket.send", "bytes": piece * 2 + b"end"}
        await _until(lambda: socket.ws_buffered == 0, "the empty buffer")
        first.leave()
        await first.ended()
        await second.ended()

    async def test_a_message_counts_in_the_buffer_until_the_browser_takes_it(
        self, app, live, service
    ):
        socket = service._sockets[live.agent_id]
        gate = asyncio.Event()
        browser, stream_id = await _upgraded(app, live, "/slow", send_gate=gate)

        live.agent.send_frame(DATA, stream_id, bytes([0]) + b"a" * 1000)
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"b" * 500)
        await _until(lambda: socket.ws_buffered == 1500, "the whole message in the buffer")
        await _idle()
        assert socket.ws_buffered == 1500
        gate.set()
        assert await browser.next() == {"type": "websocket.send", "bytes": b"a" * 1000 + b"b" * 500}
        await _until(lambda: socket.ws_buffered == 0, "the empty buffer")

        gate.clear()
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"c" * 700)
        await _until(lambda: socket.ws_buffered == 700, "the second message")
        browser.leave()
        await _until(lambda: socket.ws_buffered == 0, "the buffer of the ended stream")
        await browser.ended()

    @pytest.mark.parametrize("kind", ["websocket", "http"])
    async def test_a_stream_open_at_midnight_meets_the_new_days_budget(
        self, app, live, install, db, monkeypatch, kind
    ):
        """The next chunk after 00:00 UTC reads the new day's stored count, so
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
        await _until(lambda: live.agent.resets(stream_id), "the reset")
        assert live.agent.resets(stream_id) == [{"code": "cancelled"}]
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
        gate = asyncio.Event()
        browser, stream_id = await _upgraded(app, live, "/hmr", send_gate=gate)
        # The relay takes the first message and waits in send with it.
        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"0")
        await _idle()
        for n in range(1, 5):
            live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + str(n).encode())
        await _idle()
        assert live.agent.resets(stream_id) == []

        live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"5")
        await _until(lambda: live.agent.resets(stream_id), "the reset")

        assert live.agent.resets(stream_id) == [{"code": "flow_control"}]
        gate.set()
        assert await browser.closed() == 1011
        await browser.ended()


# An agent that reads slowly -------------------------------------------------------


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
        self, app, live, service
    ):
        browser, stream_id = await _upgraded(app, live, "/slow", send_gate=asyncio.Event())
        await _hold(live, service)
        frames_file = tracemalloc.Filter(True, frames_module.__file__)
        tracemalloc.start()
        try:
            before = tracemalloc.take_snapshot().filter_traces([frames_file])
            for _ in range(4):
                live.agent.send_frame(DATA, stream_id, bytes([WS_LAST]) + b"x" * 60_000)
            await _idle()
            browser.leave()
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

    async def test_frames_for_a_stream_that_the_agent_was_not_sent_are_ignored(
        self, app, live, service
    ):
        """The next stream IDs are easy to guess."""
        page = live.page("/first", headers=[live.cookie])
        first_id, _ = await live.agent.opened()
        await _hold(live, service)
        guessed = live.page("/guessed", headers=[live.cookie])
        await _until(lambda: service.sample()["preview_streams"] == 3, "the waiting OPEN")

        await live.agent.respond(first_id + 2, 200, (), b"too early")
        live.agent.send_frame(RESET, first_id + 2, b'{"code": "connect_failed"}')
        live.agent.send_frame(HEAD, first_id + 2, b"x" * socket_module.MAX_AGENT_MESSAGE)
        await _idle()
        assert not guessed.task.done()

        live.agent.reading.set()
        await live.agent.opened()
        guessed_id, request = await live.agent.opened()
        assert (guessed_id, request["target"]) == (first_id + 2, "/guessed")
        await live.agent.respond(guessed_id, 200, (), b"in time")
        assert (await guessed.response()).body == b"in time"
        await live.agent.respond(first_id, 200, (), b"first")
        assert (await page.response()).body == b"first"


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
    assert {key: after[key] for key in after if key.startswith("preview_")} == {
        "preview_bytes_in": 10,
        "preview_bytes_out": 3,
        "preview_streams_opened": 2,
        "preview_stream_resets": 1,
        "preview_budget_refusals": 0,
        "preview_header_refusals": 0,
        "preview_sockets_stalled": 0,
        "preview_sockets": 1,
        "preview_streams": 0,
    }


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
    finally:
        shutdown_logging()

    out = capsys.readouterr().out
    assert "control-marker" in out, "the capture sees uvicorn's lines of other hosts"
    assert "preview.stream_reset" in out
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
