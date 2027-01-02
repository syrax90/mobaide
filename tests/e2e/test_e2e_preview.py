"""Dev-server previews through the real relay and agent (PROTOCOL.md,
"Dev-server preview").

``preview_stack`` boots a relay with previews on and an agent on it. A test opens
a grant, spends the launch link as a browser does (the GET page, then its
same-origin POST) and sends the preview cookie with each request. No DNS name
resolves a preview host: the test connects to 127.0.0.1 and sends the preview
``Host`` itself.

The tests before the opt-in part run by default, with small Python servers as
the dev server. The others are opt-in:

- ``MOBAIDE_E2E_PREVIEW=1``: Vite and Next.js dev servers, installed from npm
  into a temp dir (skipped without node, npm or the npm registry), and a 50 MB
  response next to terminal echo.
- ``MOBAIDE_E2E_PREVIEW_SLOW=1``: the same, plus an HMR socket that stays idle
  for 10 minutes.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import http
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest
import websockets
from websockets.sync.server import serve as serve_websocket

from hostile_relay import leaked_frames, plaintext_refusals, proxy_refusal
from mobaide.preview.socket import PREVIEW_SOCKET_PATH
from mock_mobile_client import FRAME_INPUT

pytestmark = pytest.mark.timeout(300)

SLOW = os.environ.get("MOBAIDE_E2E_PREVIEW_SLOW") == "1"
OPT_IN = SLOW or os.environ.get("MOBAIDE_E2E_PREVIEW") == "1"

BIG_SIZE = 50_000_000
_BIG_BLOCK = hashlib.sha256(b"preview").digest() * 2048  # 64 KiB

PREVIEW_SETTING = "/api/agent/settings/previews"
CONSENT = {"allowed": True, "accept_unencrypted": True}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _big_chunks() -> Iterator[bytes]:
    left = BIG_SIZE
    while left:
        chunk = _BIG_BLOCK[: min(left, len(_BIG_BLOCK))]
        left -= len(chunk)
        yield chunk


class PreviewTab:
    """One preview origin as a browser tab uses it: a grant, its spent launch
    link, and the preview cookie that the launch set."""

    def __init__(self, stack, port: int) -> None:
        self.stack = stack
        created = stack.app.call("POST", "/api/previews", {"port": port})
        assert created.status in (200, 201), created
        self.grant_id = created.body["id"]
        launched = httpx.post(
            f"{stack.server_base}/api/preview/agents/{stack.app.agent_id}"
            f"/grants/{self.grant_id}/launch",
            json={},
            headers={"Authorization": f"Bearer {stack.app.token}"},
            timeout=30,
            trust_env=False,
        )
        assert launched.status_code == 200, launched.text
        link = httpx.URL(launched.json()["url"])
        self.host = link.netloc.decode("ascii")
        self.origin = f"{link.scheme}://{self.host}"
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{stack.server_port}",
            headers={"Host": self.host},
            timeout=120,
            trust_env=False,
        )
        launch_page = self.http.get(link.raw_path.decode("ascii"))
        assert launch_page.status_code == 200
        spent = self.http.post(
            "/__mobaide/launch",
            data={"code": link.params["code"]},
            headers={"Origin": self.origin, "Sec-Fetch-Site": "same-origin"},
        )
        assert spent.status_code == 303, spent.text
        self.cookie = spent.headers["set-cookie"].split(";", 1)[0]
        # The jar keys cookies by 127.0.0.1, which every preview shares.
        self.http.cookies.clear()

    def get(self, target: str, headers: dict[str, str] | None = None) -> httpx.Response:
        return self.http.get(target, headers={"Cookie": self.cookie, **(headers or {})})

    async def websocket(
        self, target: str, *, origin: str | None = None, subprotocols: list[str] | None = None
    ):
        return await websockets.connect(
            f"ws://{self.host}{target}",
            host="127.0.0.1",
            port=self.stack.server_port,
            origin=origin or self.origin,
            subprotocols=subprotocols,
            additional_headers={"Cookie": self.cookie},
            # A browser sends no pings, so an idle socket stays idle.
            ping_interval=None,
            max_size=None,
            open_timeout=30,
            proxy=None,
        )

    def close(self) -> None:
        self.http.close()
        self.stack.app.call("DELETE", f"/api/previews/{self.grant_id}")


@contextmanager
def _tab(stack, port: int) -> Iterator[PreviewTab]:
    tab = PreviewTab(stack, port)
    try:
        yield tab
    finally:
        tab.close()


def _seen_by_the_phone(preview_stack, tapped):
    """``preview_stack`` with the tapped agent as its computer."""
    return dataclasses.replace(
        preview_stack, app=tapped.agent.app, agent_prefix=tapped.agent.prefix
    )


@pytest.fixture(params=["compatible", "strict-with-consent"])
def computer(request, preview_stack):
    """The computer of a preview in each mode that serves one."""
    if request.param == "compatible":
        yield preview_stack
        return
    tapped = request.getfixturevalue("tapped_preview_agent")
    stack = _seen_by_the_phone(preview_stack, tapped)
    with tapped.strict():
        assert stack.app.call("PUT", PREVIEW_SETTING, CONSENT).status == 200
        yield stack
        assert stack.app.call("PUT", PREVIEW_SETTING, {"allowed": False}).status == 200


def _read_body(handler: http.server.BaseHTTPRequestHandler) -> bytes:
    if "chunked" in (handler.headers.get("Transfer-Encoding") or "").lower():
        body = bytearray()
        while True:
            size = int(handler.rfile.readline().split(b";")[0], 16)
            if size == 0:
                handler.rfile.readline()
                return bytes(body)
            body += handler.rfile.read(size)
            handler.rfile.readline()
    return handler.rfile.read(int(handler.headers.get("Content-Length") or 0))


@pytest.fixture
def dev_server() -> Iterator[SimpleNamespace]:
    """An HTTP server that records each request it gets. ``/big`` answers
    BIG_SIZE bytes, ``/cached`` a 304; a POST answers the SHA-256 of its body."""
    seen: list[dict] = []
    greeting = b"hello from the dev server"

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args) -> None:
            pass

        def _record(self, body: bytes = b"") -> None:
            seen.append({
                "target": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            })

        def do_GET(self) -> None:
            self._record()
            if self.path == "/big":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(BIG_SIZE))
                self.end_headers()
                for chunk in _big_chunks():
                    self.wfile.write(chunk)
                return
            if self.path == "/cached":
                self.send_response(304)
                self.send_header("Content-Length", str(len(greeting)))
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(greeting)))
            self.send_header("Set-Cookie", "app=2; Domain=localhost; Path=/")
            self.send_header("Set-Cookie", "mobaide_preview=forged; Path=/")
            self.end_headers()
            self.wfile.write(greeting)

        def do_HEAD(self) -> None:
            self._record()
            self.send_response(200)
            self.send_header("Content-Length", str(len(greeting)))
            self.end_headers()

        def do_POST(self) -> None:
            body = _read_body(self)
            self._record(body)
            digest = hashlib.sha256(body).hexdigest().encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(digest)))
            self.end_headers()
            self.wfile.write(digest)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(port=server.server_address[1], seen=seen)
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def echo_server() -> Iterator[SimpleNamespace]:
    """A WebSocket server that echoes each message and records each handshake;
    it refuses ``/refuse`` with 404."""
    handshakes: list[dict[str, str]] = []

    def refuse(connection, request):
        if request.path == "/refuse":
            return connection.respond(http.HTTPStatus.NOT_FOUND, "no such socket\n")
        return None

    def handler(connection) -> None:
        handshakes.append({k.lower(): v for k, v in connection.request.headers.raw_items()})
        for message in connection:
            connection.send(message)

    with serve_websocket(
        handler, "127.0.0.1", 0, max_size=None, process_request=refuse
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(port=server.socket.getsockname()[1], handshakes=handshakes)
        server.shutdown()


def _wait_until(condition: Callable[[], bool], what: str, *, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"waited {timeout}s for {what}"
        time.sleep(0.1)


async def _next_message(ws, wanted: Callable[[dict], bool], *, timeout: float) -> dict:
    async def loop() -> dict:
        while True:
            raw = await ws.recv()
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(message, dict) and wanted(message):
                return message

    return await asyncio.wait_for(loop(), timeout)


def test_a_page_and_its_websocket_go_through_the_real_relay_and_agent(
    preview_stack, dev_server, echo_server
):
    """Real relay, real agent, a real loopback server: the request reaches
    the server with the preview's own traces removed, and the answer comes
    back with the relay's preview headers."""
    with _tab(preview_stack, dev_server.port) as tab, _tab(
        preview_stack, echo_server.port
    ) as ws_tab:
        assert tab.http.get("/hello").status_code == 403
        assert dev_server.seen == []

        page = tab.get(
            "/hello?x=1",
            {
                "Cookie": f"{tab.cookie}; app=1",
                "X-Forwarded-For": "203.0.113.9",
                "Forwarded": "for=203.0.113.9",
                "X-Real-IP": "203.0.113.9",
                "CF-Connecting-IP": "203.0.113.9",
            },
        )
        assert page.status_code == 200
        assert page.text == "hello from the dev server"
        assert page.headers["cache-control"] == "private, no-store"
        assert page.headers["referrer-policy"] == "same-origin"
        assert page.headers["x-robots-tag"] == "noindex"
        assert page.headers.get_list("set-cookie") == ["app=2; Path=/"]

        (request,) = dev_server.seen
        assert request["target"] == "/hello?x=1"
        assert request["headers"]["host"] == f"localhost:{dev_server.port}"
        assert request["headers"]["cookie"] == "app=1"
        for name in ("x-forwarded-for", "forwarded", "x-real-ip", "cf-connecting-ip"):
            assert name not in request["headers"]

        body = os.urandom(3 * 1024 * 1024)
        posted = tab.http.post("/upload", content=body, headers={"Cookie": tab.cookie})
        assert posted.status_code == 200
        assert posted.text == hashlib.sha256(body).hexdigest()

        async def talk() -> None:
            async with await ws_tab.websocket("/echo") as ws:
                await ws.send("hello")
                assert await ws.recv() == "hello"
                # More than one DATA frame (64 KiB) each way.
                payload = b"\x00\xff" * 70_000
                await ws.send(payload)
                assert await ws.recv() == payload
            # A strict client parses both refusals: the relay's own, and the
            # dev server's that the relay passes on.
            with pytest.raises(websockets.InvalidStatus) as refused:
                await ws_tab.websocket("/echo", origin=tab.origin)
            assert refused.value.response.status_code == 403
            with pytest.raises(websockets.InvalidStatus) as missing:
                await ws_tab.websocket("/refuse")
            assert missing.value.response.status_code == 404

        asyncio.run(talk())
        (handshake,) = echo_server.handshakes
        assert handshake["origin"] == f"http://localhost:{echo_server.port}"
        assert "cookie" not in handshake


def test_answers_without_a_body_arrive_complete(preview_stack, dev_server):
    """A 304 and the answer to a HEAD may name the length of a body that they
    do not carry; the relay's HTTP server must neither wait for that body nor
    drop the connection."""
    with _tab(preview_stack, dev_server.port) as tab:
        cached = tab.get("/cached")
        assert (cached.status_code, cached.content) == (304, b"")
        assert "content-length" not in cached.headers

        head = tab.http.head("/hello", headers={"Cookie": tab.cookie})
        assert (head.status_code, head.content) == (200, b"")
        assert head.headers["content-length"] == "25"

        assert tab.get("/hello").text == "hello from the dev server"


def test_a_new_install_without_a_consent_serves_previews_only_in_compatible_mode(
    new_install_preview_stack, dev_server
):
    """A person at the computer turns previews on with the mode. Strict mode
    ends an open page at once, also when no app asks the agent for anything."""
    stack = new_install_preview_stack
    open_preview = ("POST", "/api/previews", {"port": dev_server.port})

    def listed_strict() -> bool:
        (agent,) = [
            a for a in stack.client.list_agents() if a["agent_id"] == stack.app.agent_id
        ]
        return agent["strict_mode"]

    def set_mode(mode: str, *options: str) -> None:
        result = stack.agent_cli("mode", mode, "--yes", *options)
        assert result.returncode == 0, result.stderr
        _wait_until(lambda: listed_strict() is (mode == "strict"), f"the relay to see {mode} mode")

    at_first = stack.app.call(*open_preview)
    listed_at_first = listed_strict()
    set_mode("compatible")
    with _tab(stack, dev_server.port) as tab:
        page = tab.get("/hello")
        set_mode("strict", "--keep-browsers")
        ended = tab.get("/hello")
        again = stack.app.call(*open_preview)

    assert (at_first.status, at_first.body["detail"]["code"]) == (403, "strict_mode")
    assert listed_at_first is True
    assert page.text == "hello from the dev server"
    assert ended.status_code == 403
    assert (again.status, again.body["detail"]["code"]) == (403, "strict_mode")
    assert [request["target"] for request in dev_server.seen] == ["/hello"]


def test_refusing_browsers_at_the_computer_ends_an_open_page(preview_stack, dev_server):
    """A browser may hold the page, and the agent cannot know: it ends every
    page, and a phone can open the preview again."""
    def browsers(choice: str) -> None:
        result = preview_stack.agent_cli("devices", "browsers", choice)
        assert result.returncode == 0, result.stderr

    with _tab(preview_stack, dev_server.port) as tab:
        assert tab.get("/hello").status_code == 200
        browsers("refuse")
        try:
            _wait_until(lambda: tab.get("/hello").status_code == 403, "the open page to end")
            with _tab(preview_stack, dev_server.port) as again:
                # Longer than two rounds of the agent's check.
                time.sleep(5)
                assert again.get("/hello").status_code == 200
        finally:
            browsers("allow")


def test_a_strict_agent_serves_previews_only_with_the_consent_and_keeps_every_other_path_closed(
    preview_stack, tapped_preview_agent, dev_server
):
    """The relay of this test is hostile: it sends the agent the messages of
    the plaintext paths by itself, also the consent, and then again while the
    user's own consent lets a preview load."""
    tap = tapped_preview_agent.tap
    phone = _seen_by_the_phone(preview_stack, tapped_preview_agent)
    launch = {"cli": f"custom_{uuid.uuid4().hex[:12]}", "resolved_command": "echo from-the-relay"}

    def open_refusal() -> tuple[int, str]:
        answer = phone.app.call("POST", "/api/previews", {"port": dev_server.port})
        return answer.status, answer.body["detail"]["code"]

    assert phone.app.call("PUT", PREVIEW_SETTING, {"allowed": True}).status == 200
    session_id = phone.app.call("POST", "/api/sessions", {}).body["session_id"]
    with tapped_preview_agent.strict():
        without_consent = [open_refusal()]
        unasked = phone.app.call("PUT", PREVIEW_SETTING, {"allowed": True})
        by_relay = asyncio.run(proxy_refusal(tap, "PUT", PREVIEW_SETTING, CONSENT))
        without_consent.append(open_refusal())
        dialled_without_consent = PREVIEW_SOCKET_PATH in tap.dialled

        assert phone.app.call("PUT", PREVIEW_SETTING, CONSENT).status == 200
        with _tab(phone, dev_server.port) as tab:
            assert tab.get("/hello").text == "hello from the dev server"
            assert PREVIEW_SOCKET_PATH in tap.dialled
            since = tap.mark()
            refusals = asyncio.run(
                plaintext_refusals(tap, session_id, session_input=b"RELAY-INPUT", launch=launch)
            )
            refusals["preview"] = asyncio.run(
                proxy_refusal(tap, "POST", "/api/previews", {"port": dev_server.port})
            )
            leaked = leaked_frames(tap, since)
            assert tab.get("/hello").status_code == 200

            refused = tapped_preview_agent.cli("previews", "refuse")
            deadline = time.monotonic() + 5
            assert refused.returncode == 0, refused.stderr
            while tab.get("/hello").status_code == 200:
                assert time.monotonic() < deadline, "the preview outlived the consent"
                time.sleep(0.1)
        after = open_refusal()
    phone.app.call("DELETE", f"/api/sessions/{session_id}")

    assert without_consent == [(403, "strict_mode")] * 2
    assert (unasked.status, unasked.body["detail"]["code"]) == (409, "unencrypted_consent_required")
    assert by_relay == "secure_channel_required"
    assert not dialled_without_consent
    assert refusals == dict.fromkeys(refusals, "secure_channel_required")
    assert leaked == []
    assert after == (403, "strict_mode")


# Opt-in: real dev servers from npm --------------------------------------------


def _npm_or_skip() -> tuple[str, str]:
    if not OPT_IN:
        pytest.skip("opt-in: set MOBAIDE_E2E_PREVIEW=1")
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        pytest.skip("node and npm are needed")
    try:
        socket.create_connection(("registry.npmjs.org", 443), timeout=5).close()
    except OSError:
        pytest.skip("the npm registry is not reachable")
    return node, npm


@contextmanager
def _dev_server_process(args: list[str], cwd: Path, port: int, *, ready_within: float):
    log = cwd / "dev-server.log"
    with log.open("wb") as out:
        proc = subprocess.Popen(
            args,
            cwd=cwd,
            env={**os.environ, "NEXT_TELEMETRY_DISABLED": "1", "BROWSER": "none"},
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + ready_within
        while True:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/", timeout=120, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"dev server did not start: {log.read_text(errors='replace')[-2000:]}")
            time.sleep(0.5)
        yield
    finally:
        with_children = [proc.pid]
        try:
            with_children += [child.pid for child in psutil.Process(proc.pid).children(recursive=True)]
        except psutil.NoSuchProcess:
            pass
        for pid in reversed(with_children):
            try:
                psutil.Process(pid).kill()
            except psutil.NoSuchProcess:
                pass
        proc.wait(timeout=30)


def _vite_message(text: str) -> str:
    return f'export const message = "{text}";\nif (import.meta.hot) import.meta.hot.accept();\n'


def _next_page(text: str) -> str:
    return f'export default function Page() {{\n  return <p id="msg">{text}</p>;\n}}\n'


@pytest.fixture(scope="module")
def vite_app(tmp_path_factory) -> Iterator[SimpleNamespace]:
    node, npm = _npm_or_skip()
    root = tmp_path_factory.mktemp("vite-app")
    (root / "package.json").write_text(json.dumps({"name": "e2e-vite", "private": True, "type": "module"}))
    (root / "index.html").write_text(
        '<!doctype html><html><body><div id="app"></div>'
        '<script type="module" src="/main.js"></script></body></html>\n'
    )
    (root / "main.js").write_text(
        'import { message } from "./message.js";\n'
        'document.getElementById("app").textContent = message;\n'
    )
    (root / "message.js").write_text(_vite_message("first edit"))
    subprocess.run(
        [npm, "install", "--no-audit", "--no-fund", "--loglevel=error", "vite@6"],
        cwd=root, check=True, timeout=600,
    )
    port = _free_port()
    vite = ["node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    with _dev_server_process([node, *vite], root, port, ready_within=120):
        yield SimpleNamespace(root=root, port=port)


@pytest.fixture(scope="module")
def next_app(tmp_path_factory) -> Iterator[SimpleNamespace]:
    node, npm = _npm_or_skip()
    root = tmp_path_factory.mktemp("next-app")
    (root / "package.json").write_text(json.dumps({"name": "e2e-next", "private": True}))
    (root / "app").mkdir()
    (root / "app" / "layout.js").write_text(
        "export default function RootLayout({ children }) {\n"
        "  return <html><body>{children}</body></html>;\n}\n"
    )
    (root / "app" / "page.js").write_text(_next_page("first edit"))
    subprocess.run(
        [npm, "install", "--no-audit", "--no-fund", "--loglevel=error", "next@15", "react@19", "react-dom@19"],
        cwd=root, check=True, timeout=900,
    )
    port = _free_port()
    nextjs = ["node_modules/next/dist/bin/next", "dev", "-H", "127.0.0.1", "-p", str(port)]
    with _dev_server_process([node, *nextjs], root, port, ready_within=300):
        yield SimpleNamespace(root=root, port=port)


async def _vite_edit(tab: PreviewTab, app: SimpleNamespace, text: str, *, idle: float = 0) -> dict:
    """Open Vite's HMR socket through the relay as its client does, wait
    ``idle`` seconds, edit message.js and return the update that arrives."""
    client = tab.get("/@vite/client")
    assert client.status_code == 200
    token = re.search(r'wsToken\s*=\s*"([^"]+)"', client.text)
    assert token, "no HMR token in /@vite/client"
    async with await tab.websocket(f"/?token={token.group(1)}", subprotocols=["vite-hmr"]) as ws:
        await _next_message(ws, lambda m: m.get("type") == "connected", timeout=30)
        if idle:
            await asyncio.sleep(idle)
        (app.root / "message.js").write_text(_vite_message(text))
        update = await _next_message(ws, lambda m: m.get("type") == "update", timeout=60)
    (changed,) = [u for u in update["updates"] if u["path"] == "/message.js"]
    return changed


@pytest.mark.timeout(900)
def test_a_vite_page_loads_and_an_edit_reaches_it_through_hmr(computer, vite_app):
    edited = f"edit {uuid.uuid4().hex[:8]}"
    with _tab(computer, vite_app.port) as tab:
        page = tab.get("/")
        assert page.status_code == 200
        assert "/@vite/client" in page.text and 'id="app"' in page.text
        # The page's imports, as the browser loads them: Vite learns the
        # module graph that an HMR update needs.
        assert tab.get("/main.js").status_code == 200
        assert "export const message" in tab.get("/message.js").text

        changed = asyncio.run(_vite_edit(tab, vite_app, edited))

        assert edited in tab.get(f"/message.js?t={changed['timestamp']}").text


@pytest.mark.timeout(1200)
def test_a_next_page_loads_and_an_edit_reaches_it_through_hmr(computer, next_app):
    edited = f"edit {uuid.uuid4().hex[:8]}"
    with _tab(computer, next_app.port) as tab:
        page = tab.get("/")
        assert page.status_code == 200
        assert 'id="msg"' in page.text and edited not in page.text

        async def edit() -> dict:
            async with await tab.websocket("/_next/webpack-hmr") as ws:
                (next_app.root / "app" / "page.js").write_text(_next_page(edited))
                return await _next_message(
                    ws,
                    lambda m: m.get("action") in ("building", "built", "serverComponentChanges"),
                    timeout=120,
                )

        assert asyncio.run(edit())
        deadline = time.monotonic() + 120
        while edited not in tab.get("/").text:
            assert time.monotonic() < deadline, "the edit did not reach the page"
            time.sleep(1)


@pytest.mark.skipif(not SLOW, reason="slow: set MOBAIDE_E2E_PREVIEW_SLOW=1")
@pytest.mark.timeout(1800)
def test_an_hmr_socket_stays_open_through_ten_idle_minutes(preview_stack, vite_app):
    """Nothing crosses the socket for 10 minutes; the next edit still
    arrives on it."""
    with _tab(preview_stack, vite_app.port) as tab:
        assert tab.get("/main.js").status_code == 200
        assert tab.get("/message.js").status_code == 200
        changed = asyncio.run(_vite_edit(tab, vite_app, "after the idle wait", idle=600))
        assert "after the idle wait" in tab.get(f"/message.js?t={changed['timestamp']}").text


@pytest.mark.skipif(not OPT_IN, reason="opt-in: set MOBAIDE_E2E_PREVIEW=1")
def test_a_50_mb_preview_response_does_not_slow_terminal_echo(preview_stack, dev_server):
    """Preview bytes have a socket of their own with credit windows, so a
    big response does not queue terminal frames behind it."""
    app = preview_stack.app

    def download(tab: PreviewTab) -> tuple[int, str]:
        digest, size = hashlib.sha256(), 0
        with tab.http.stream("GET", "/big", headers={"Cookie": tab.cookie}) as response:
            assert response.status_code == 200
            for chunk in response.iter_bytes():
                digest.update(chunk)
                size += len(chunk)
        return size, digest.hexdigest()

    async def echo(connection) -> float:
        marker = f"E2E-PREVIEW-{uuid.uuid4().hex[:8]}".encode()
        started = time.monotonic()
        await connection.send(FRAME_INPUT + marker)
        await connection.collect_output(marker)
        return time.monotonic() - started

    async def run(tab: PreviewTab) -> tuple[list[float], list[float], tuple[int, str]]:
        async with await app.attach(await app.create_session()) as connection:
            await connection.read_replay()
            before = [await echo(connection) for _ in range(5)]
            transfer = asyncio.ensure_future(asyncio.to_thread(download, tab))
            during = []
            while not transfer.done():
                during.append(await echo(connection))
            return before, during, await transfer

    expected = hashlib.sha256(b"".join(_big_chunks())).hexdigest()
    with _tab(preview_stack, dev_server.port) as tab:
        before, during, (size, digest) = asyncio.run(run(tab))

    assert (size, digest) == (BIG_SIZE, expected)
    assert len(during) >= 5, f"the transfer ended before echo could be measured: {during}"
    assert max(during) < 1.0, f"echo before {before}, during the transfer {during}"
