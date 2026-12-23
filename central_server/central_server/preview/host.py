"""Preview hosts: ``https://<label>.<preview domain>/``.

``PreviewHostMiddleware`` is the outermost middleware of the app. A request
whose ``Host`` is under the preview domain goes to this module and never
enters the other middlewares: the request log, the correlation ID and the
security headers of the product's pages do not apply to preview pages. Every
other request passes through unchanged.

On a preview host:

* ``/__mobaide/*`` belongs to the relay and is never forwarded. ``GET
  /__mobaide/launch?code=`` shows a page and does not spend the code (link
  scanners and prefetchers load GET URLs); its ``Open preview`` POST spends the code
  and sets the preview cookie.
* Every other request needs the cookie of this label, the owner's live access
  and a same-origin context, then goes to the agent as one stream of its
  preview socket.

Nothing about a preview request (path, query, headers, body) is logged.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import deque
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..config import normalize_origin
from ..logging_setup import PREVIEW_REQUEST
from . import pages
from .cookie import (
    PREVIEW_COOKIE_NAMES,
    PreviewPass,
    cookie_header,
    read_cookie,
    without_preview_cookies,
)
from .frames import (
    MAX_DATA,
    MAX_HEADER_BYTES,
    MAX_HEADERS,
    RESET_BAD_REQUEST,
    RESET_CONNECT_FAILED,
    RESET_GRANT_CLOSED,
    RESET_TOO_MANY_STREAMS,
    WS_LAST,
    WS_TEXT,
    header_bytes,
)
from .service import ACCESS_CACHE_SECONDS, LABEL_RE, AccessDenied
from .streams import (
    FAIL_ACCESS_REVOKED,
    FAIL_BUDGET,
    FAIL_BUFFER_FULL,
    FAIL_BUSY,
    FAIL_CLIENT_GONE,
    FAIL_SOCKET_CLOSED,
    FAIL_TOO_LARGE,
    RelayStream,
    StreamFailed,
)

if TYPE_CHECKING:
    from .service import Access, PreviewService
    from .socket import AgentPreviewSocket
    from .streams import Grant, Head

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY = 10 * 1024 * 1024
MAX_RESPONSE_BODY = 50 * 1024 * 1024
MAX_WS_MESSAGE = 16 * 1024 * 1024
MAX_TARGET = 16384
ACCESS_RECHECK_SECONDS = ACCESS_CACHE_SECONDS
_MAX_LAUNCH_FORM = 4096
# How long a stream stays open for the agent's ``END`` after its response is
# complete. A correct agent sends it at once.
END_WAIT_SECONDS = 10.0
# Bytes of unfinished WebSocket messages from the dev server that one agent's
# upgraded streams may hold in the relay together. Credit goes back as
# fragments arrive, so without this cap many open sockets could each hold a
# message of up to MAX_WS_MESSAGE.
MAX_WS_BUFFERED_PER_AGENT = 32 * 1024 * 1024

_HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "http2-settings",
})
# Headers of the browser's request that the dev server never gets: the
# client's address and the proxies' own, and the parts of the handshake that
# belong to this hop.
_REQUEST_DROP = frozenset({
    "host",
    "cookie",
    "forwarded",
    "x-real-ip",
    "cdn-loop",
    "true-client-ip",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
})
_REQUEST_DROP_PREFIXES = ("x-forwarded-", "cf-")
# Upstream headers the relay replaces with its own, that a CDN reads in place
# of the relay's Cache-Control, or that uvicorn sets.
_RESPONSE_DROP = frozenset({
    "cache-control",
    "cdn-cache-control",
    "cloudflare-cdn-cache-control",
    "surrogate-control",
    "referrer-policy",
    "x-robots-tag",
    "date",
    "server",
})
# HTTP/1.1 gives these no body, whatever Content-Length says.
_BODILESS_STATUSES = frozenset({101, 204, 304})
_WS_HANDSHAKE = frozenset({
    "sec-websocket-accept",
    "sec-websocket-protocol",
    "sec-websocket-extensions",
    "sec-websocket-key",
    "sec-websocket-version",
})
# Cloudflare caches JS and CSS by file extension; the cache rule of the
# preview zone and this header both keep a preview out of shared caches.
_PREVIEW_RESPONSE_HEADERS = (
    ("cache-control", "private, no-store"),
    ("referrer-policy", "no-referrer"),
    ("x-robots-tag", "noindex"),
)
_CROSS_SITE = frozenset({"cross-site", "same-site"})
_COOKIE_DOMAIN_RE = re.compile(r";\s*domain\s*=[^;]*", re.IGNORECASE)


class PreviewResponseAborted(Exception):
    """The response already started and cannot finish: the connection drops,
    so the browser sees a failed load instead of a short body."""


def preview_label(host: str, domain_host: str) -> str | None:
    """The label of a preview host; ``""`` for another host under the preview
    domain; None for a host outside it."""
    hostname = host.strip().lower()
    if hostname.startswith("["):
        return None
    hostname = hostname.rsplit(":", 1)[0] if ":" in hostname else hostname
    hostname = hostname.rstrip(".")
    if hostname == domain_host:
        return ""
    suffix = "." + domain_host
    if not hostname.endswith(suffix):
        return None
    label = hostname[: -len(suffix)]
    return label if LABEL_RE.fullmatch(label) else ""


class _Browser:
    """The ``receive`` of one request. It can also wait for the browser to leave
    before the request has its stream, and then keeps the messages it read."""

    def __init__(self, receive: Receive) -> None:
        self._receive = receive
        self._early: deque[Message] = deque()
        self._gone = False

    async def receive(self) -> Message:
        return self._early.popleft() if self._early else await self._receive()

    async def left(self) -> None:
        while not self._gone:
            message = await self._receive()
            self._early.append(message)
            if message["type"] in ("http.disconnect", "websocket.disconnect"):
                self._gone = True
            elif message["type"] != "http.request" or message.get("more_body", False):
                # Reading on would keep a body or messages of any size here.
                await asyncio.Event().wait()


class PreviewHostMiddleware:
    def __init__(self, app: ASGIApp, *, domain: str | None) -> None:
        self.app = app
        self._domain_host = domain.rsplit(":", 1)[0] if domain else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._domain_host is not None and scope["type"] in ("http", "websocket"):
            host = _header(scope, b"host")
            label = preview_label(host, self._domain_host) if host is not None else None
            if label is not None:
                # Set for the rest of this request's task: uvicorn's own lines
                # about it (the WebSocket handshake line carries the path) are
                # dropped.
                PREVIEW_REQUEST.set(True)
                await _serve(scope, receive, send, label)
                return
        await self.app(scope, receive, send)


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return None


def _headers(scope: Scope) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, value in scope.get("headers", ()):
        out.setdefault(key.decode("latin-1").lower(), []).append(value.decode("latin-1"))
    return out


def _first(headers: dict[str, list[str]], name: str) -> str | None:
    values = headers.get(name)
    return values[0] if values else None


async def _serve(scope: Scope, receive: Receive, send: Send, label: str) -> None:
    service: PreviewService | None = getattr(scope["app"].state, "preview_service", None)
    websocket = scope["type"] == "websocket"
    if service is None or not service.enabled or not label:
        await _refuse(scope, receive, send, 404, pages.NOT_FOUND)
        return
    path = scope.get("path", "")
    if path == "/__mobaide" or path.startswith("/__mobaide/"):
        if websocket or path != "/__mobaide/launch":
            await _refuse(scope, receive, send, 404, pages.NOT_FOUND)
        else:
            await _launch(scope, receive, send, service, label)
        return
    started = False

    async def tracked_send(message: Message) -> None:
        nonlocal started
        if message["type"] in (
            "http.response.start",
            "websocket.accept",
            "websocket.http.response.start",
            "websocket.close",
        ):
            started = True
        await send(message)

    try:
        if websocket:
            await _serve_websocket(scope, receive, tracked_send, service, label)
        else:
            await _serve_http(scope, receive, tracked_send, service, label)
    except PreviewResponseAborted:
        raise
    except OSError:
        # The browser left; its stream was already cancelled.
        return
    except Exception as exc:
        logger.error("preview.request_failed error=%s", type(exc).__name__)
        if started:
            raise PreviewResponseAborted() from None
        await _refuse(scope, receive, send, 502, pages.UPSTREAM_ERROR)


def _page_headers(content_type: str, *, referrer_policy: str = "no-referrer") -> list[tuple[bytes, bytes]]:
    return [
        (b"content-type", content_type.encode()),
        (b"cache-control", b"private, no-store"),
        (b"referrer-policy", referrer_policy.encode()),
        (b"x-robots-tag", b"noindex"),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"content-security-policy", pages.PAGE_CSP.encode()),
    ]


async def _send_body(
    send: Send,
    status: int,
    body: bytes,
    *,
    extra: list[tuple[bytes, bytes]] | None = None,
    referrer_policy: str = "no-referrer",
) -> None:
    headers = _page_headers("text/html; charset=utf-8", referrer_policy=referrer_policy)
    headers.append((b"content-length", str(len(body)).encode()))
    headers.extend(extra or [])
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _refuse(
    scope: Scope, receive: Receive, send: Send, status: int, page: tuple[str, tuple[str, ...]]
) -> None:
    """A relay page, or for a WebSocket handshake its HTTP refusal."""
    body = pages.render(page)
    if scope["type"] != "websocket":
        await _send_body(send, status, body)
        return
    await _deny_handshake(scope, send, status, [])


def _deny_headers(extra: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    # uvicorn's websockets-sansio answer sets Content-Type, Content-Length and
    # Connection itself and appends these, so none of the three may repeat.
    own = {b"content-type", b"content-length", b"connection"}
    headers = [(n, v) for n, v in extra if n not in own]
    headers.extend((n.encode(), v.encode()) for n, v in _PREVIEW_RESPONSE_HEADERS)
    return headers


async def _deny_handshake(
    scope: Scope, send: Send, status: int, extra: list[tuple[bytes, bytes]]
) -> None:
    """Refuse a WebSocket handshake with an HTTP status and no body: a browser
    shows a page script nothing about a refused handshake."""
    if "websocket.http.response" in scope.get("extensions", {}):
        await send({
            "type": "websocket.http.response.start",
            "status": status,
            "headers": _deny_headers(extra),
        })
        await send({"type": "websocket.http.response.body", "body": b""})
    else:
        await send({"type": "websocket.close", "code": 1008})


def _same_origin_ok(method: str, headers: dict[str, list[str]], origin: str) -> bool:
    """Preview labels are not on the Public Suffix List, so every label is
    same-site with every other one and ``SameSite=Lax`` does not keep the
    cookie off a request from another preview. Fetch metadata does: only a
    top-level navigation may come from another site."""
    fetch_site = (_first(headers, "sec-fetch-site") or "").lower()
    if fetch_site:
        if fetch_site not in _CROSS_SITE:
            return True
        return (
            method == "GET"
            and (_first(headers, "sec-fetch-mode") or "").lower() == "navigate"
            and (_first(headers, "sec-fetch-dest") or "").lower() == "document"
        )
    sent_origin = _first(headers, "origin")
    return sent_origin is None or normalize_origin(sent_origin) == origin


def _websocket_origin_ok(headers: dict[str, list[str]], origin: str) -> bool:
    """The agent rewrites ``Origin`` to the dev server's own, which removes
    the dev server's check against a cross-site WebSocket: this is the check."""
    sent_origin = _first(headers, "origin")
    return sent_origin is not None and normalize_origin(sent_origin) == origin


async def _launch(
    scope: Scope, receive: Receive, send: Send, service: "PreviewService", label: str
) -> None:
    method = scope["method"]
    headers = _headers(scope)
    if method in ("GET", "HEAD"):
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        code = (query.get("code") or [""])[0]
        launch = service.peek_code(code, label) if code else None
        if launch is None:
            await _send_body(send, 403, pages.render(pages.REOPEN))
            return
        # same-origin, not no-referrer: the form POST must carry its real
        # Origin. The page loads nothing from another origin.
        await _send_body(
            send,
            200,
            pages.render_launch(port=launch.port, computer_name=launch.computer_name, code=code),
            referrer_policy="same-origin",
        )
        return
    if method != "POST":
        await _send_body(send, 405, pages.render(pages.NOT_FOUND), extra=[(b"allow", b"GET, POST")])
        return
    fetch_site = (_first(headers, "sec-fetch-site") or "").lower()
    if fetch_site:
        allowed = fetch_site == "same-origin"
    else:
        sent_origin = _first(headers, "origin")
        allowed = sent_origin is not None and normalize_origin(sent_origin) == service.origin(label)
    if not allowed:
        await _send_body(send, 403, pages.render(pages.CROSS_SITE))
        return
    form = await _read_small_body(receive, _MAX_LAUNCH_FORM)
    code = ""
    if form is not None:
        values = parse_qs(form.decode("latin-1"))
        code = (values.get("code") or [""])[0]
    launch = service.take_code(code, label) if code else None
    if launch is None:
        await _send_body(send, 403, pages.render(pages.REOPEN))
        return
    cookie = cookie_header(service.cookie_name, service.mint_cookie(launch), secure=service.secure)
    location = launch.path or "/"
    await send({
        "type": "http.response.start",
        "status": 303,
        "headers": [
            *_page_headers("text/plain; charset=utf-8"),
            (b"location", location.encode("ascii")),
            (b"set-cookie", cookie.encode("latin-1")),
            (b"content-length", b"0"),
        ],
    })
    await send({"type": "http.response.body", "body": b""})


async def _read_small_body(receive: Receive, limit: int) -> bytes | None:
    body = b""
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body", False):
            return body


def _target(scope: Scope) -> str | None:
    """The request target in origin form, as the browser sent it."""
    raw = scope.get("raw_path")
    try:
        path = raw.decode("ascii") if raw else scope.get("path", "")
        query = scope.get("query_string", b"").decode("ascii")
    except UnicodeDecodeError:
        return None
    target = f"{path}?{query}" if query else path
    if (
        not target.startswith("/")
        or target.startswith("//")
        or len(target) > MAX_TARGET
        or not target.isprintable()
        or " " in target
        or "#" in target
    ):
        return None
    return target


def _forward_headers(headers: dict[str, list[str]]) -> list[list[str]]:
    listed = {
        token.strip().lower()
        for value in headers.get("connection", ())
        for token in value.split(",")
        if token.strip()
    }
    out: list[list[str]] = []
    for name, values in headers.items():
        if (
            name in _REQUEST_DROP
            or name in _HOP_BY_HOP
            or name in listed
            or name.startswith(_REQUEST_DROP_PREFIXES)
        ):
            continue
        out.extend([name, value] for value in values)
    cookies = without_preview_cookies(headers.get("cookie", []))
    if cookies is not None:
        out.append(["cookie", cookies])
    if "transfer-encoding" in headers and "content-length" not in headers:
        # A body without Content-Length (chunked, or HTTP/2 at the edge): the
        # agent reads a body only when one of the two is there.
        out.append(["transfer-encoding", "chunked"])
    return out


def _response_headers(head: Head, *, upgrade: bool = False) -> list[tuple[bytes, bytes]]:
    listed = {
        token.strip().lower()
        for name, value in head.headers
        if name.lower() == "connection"
        for token in value.split(",")
        if token.strip()
    }
    out: list[tuple[bytes, bytes]] = []
    for name, value in head.headers:
        lower = name.lower()
        if lower in _HOP_BY_HOP or lower in listed or lower in _RESPONSE_DROP:
            continue
        if lower == "content-length" and head.status in _BODILESS_STATUSES:
            continue
        if upgrade and lower in _WS_HANDSHAKE:
            continue
        if lower == "set-cookie":
            if value.split("=", 1)[0].strip() in PREVIEW_COOKIE_NAMES:
                continue
            # Host-only: every label of the preview domain is one site, so a
            # Domain cookie would reach the user's other previews.
            value = _COOKIE_DOMAIN_RE.sub("", value)
        try:
            out.append((lower.encode("latin-1"), value.encode("latin-1")))
        except UnicodeEncodeError:
            continue
    if not upgrade:
        out.extend((n.encode(), v.encode()) for n, v in _PREVIEW_RESPONSE_HEADERS)
    return out


def _response_length(
    method: str, status: int, headers: list[tuple[bytes, bytes]]
) -> int | None:
    """Body bytes after which HTTP ends this response; None when only the
    agent's ``END`` ends it."""
    if method == "HEAD" or status in _BODILESS_STATUSES:
        return 0
    return next((int(value) for name, value in headers if name == b"content-length"), None)


def _has_body(headers: dict[str, list[str]]) -> bool:
    if "transfer-encoding" in headers:
        return True
    length = _first(headers, "content-length")
    return length is not None and length.strip() != "0"


def _failure_page(code: str, grant: "Grant") -> tuple[int, tuple[str, tuple[str, ...]]]:
    if code in (RESET_GRANT_CLOSED, FAIL_ACCESS_REVOKED):
        return 403, pages.REOPEN
    if code == RESET_CONNECT_FAILED:
        return 502, pages.not_answering(grant.port)
    if code in (RESET_TOO_MANY_STREAMS, FAIL_BUFFER_FULL, FAIL_BUSY):
        return 503, pages.BUSY
    if code == FAIL_TOO_LARGE:
        return 413, pages.TOO_LARGE
    if code == FAIL_BUDGET:
        return 429, pages.BUDGET
    if code == FAIL_SOCKET_CLOSED:
        return 503, pages.OFFLINE
    return 502, pages.UPSTREAM_ERROR


async def _admit(
    scope: Scope,
    receive: Receive,
    send: Send,
    service: "PreviewService",
    label: str,
    headers: dict[str, list[str]],
) -> tuple[Access, PreviewPass] | None:
    """Cookie, origin, access and budget checks. Returns the access and the
    preview pass, or None after a refusal was sent."""
    preview_pass = service.read_cookie(read_cookie(headers.get("cookie", []), service.cookie_name))
    if preview_pass is None or preview_pass.label != label:
        await _refuse(scope, receive, send, 403, pages.REOPEN)
        return None
    origin = service.origin(label)
    if scope["type"] == "websocket":
        allowed = _websocket_origin_ok(headers, origin)
    else:
        allowed = _same_origin_ok(scope["method"], headers, origin)
    if not allowed:
        await _refuse(scope, receive, send, 403, pages.CROSS_SITE)
        return None
    try:
        access = await service.check_access(preview_pass, label)
    except AccessDenied as denied:
        if denied.kind == "offline":
            await _refuse(scope, receive, send, 503, pages.OFFLINE)
        else:
            await _refuse(scope, receive, send, 403, pages.REOPEN)
        return None
    if await service.usage.check(preview_pass.user_id):
        service.note_budget_refusal()
        await _refuse(scope, receive, send, 429, pages.BUDGET)
        return None
    return access, preview_pass


async def _open_stream(
    scope: Scope,
    browser: _Browser,
    send: Send,
    service: "PreviewService",
    access: "Access",
    user_id: str,
    headers: dict[str, list[str]],
) -> RelayStream | None:
    """The stream of this request; the caller gives its slot back. Returns None
    after a refusal was sent, or when the browser left before the stream was open."""
    target = _target(scope)
    if target is None:
        await _refuse(scope, browser.receive, send, 400, pages.BAD_TARGET)
        return None
    forwarded = _forward_headers(headers)
    if len(forwarded) > MAX_HEADERS or header_bytes(forwarded) > MAX_HEADER_BYTES:
        service.note_header_refusal()
        await _refuse(scope, browser.receive, send, 431, pages.HEADERS_TOO_LARGE)
        return None
    leaving = asyncio.create_task(browser.left())
    # One turn for a browser that left during the checks: no ``OPEN`` then.
    await asyncio.sleep(0)
    if leaving.done():
        return None
    websocket = scope["type"] == "websocket"
    opening = asyncio.create_task(service.open_stream(
        access,
        user_id,
        {
            "grant_id": access.grant.grant_id,
            "method": "GET" if websocket else scope["method"],
            "target": target,
            "headers": forwarded,
            "upgrade": websocket,
        },
    ))
    try:
        await asyncio.wait({opening, leaving}, return_when=asyncio.FIRST_COMPLETED)
        return opening.result() if opening.done() else None
    except StreamFailed as exc:
        status, page = _failure_page(exc.code, access.grant)
    finally:
        opening.cancel()
        leaving.cancel()
        await asyncio.gather(opening, leaving, return_exceptions=True)
    await _refuse(scope, browser.receive, send, status, page)
    return None


async def _serve_http(
    scope: Scope, receive: Receive, send: Send, service: "PreviewService", label: str
) -> None:
    headers = _headers(scope)
    admitted = await _admit(scope, receive, send, service, label, headers)
    if admitted is None:
        return
    access, preview_pass = admitted
    user_id = preview_pass.user_id
    length = _first(headers, "content-length")
    if length is not None and length.strip().isdigit() and int(length) > MAX_REQUEST_BODY:
        await _send_body(send, 413, pages.render(pages.TOO_LARGE))
        return
    browser = _Browser(receive)
    stream = await _open_stream(scope, browser, send, service, access, user_id, headers)
    if stream is None:
        return
    try:
        watch = asyncio.create_task(_watch_access(service, preview_pass, label, stream))
        try:
            await _relay_http(
                send, browser.receive, stream, service, user_id, scope["method"], _has_body(headers)
            )
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
    finally:
        service.release_slot(access.grant)


async def _relay_http(
    send: Send,
    receive: Receive,
    stream: RelayStream,
    service: "PreviewService",
    user_id: str,
    method: str,
    has_body: bool,
) -> None:
    """Relay the request and its response.

    The response is complete at the length HTTP gives it, not at the agent's
    ``END``. Caddy puts the connection back into the pool that all previews
    share at that point: a byte sent after it would be read as another user's
    response, and until the response is complete here, uvicorn holds back the
    next request on that connection.
    """
    if not has_body:
        # Not in the pump: a fast response cancels it before its first step.
        stream.send_end()
    pump = asyncio.create_task(_pump_request(stream, receive, service, user_id, has_body))
    started = False
    try:
        try:
            _, head = await stream.next_event()
        except StreamFailed as exc:
            if exc.code != FAIL_CLIENT_GONE:
                status, page = _failure_page(exc.code, stream.grant)
                await _send_body(send, status, pages.render(page))
            return
        response_headers = _response_headers(head)
        length = _response_length(method, head.status, response_headers)
        await send({
            "type": "http.response.start",
            "status": head.status,
            "headers": response_headers,
        })
        started = True
        sent = 0
        ended = False
        while sent != length:
            try:
                kind, value = await stream.next_event()
            except StreamFailed as exc:
                if exc.code == FAIL_CLIENT_GONE:
                    return
                raise PreviewResponseAborted() from None
            if kind == "end":
                ended = True
                break
            sent += len(value)
            if length is not None and sent > length:
                stream.fail(RESET_BAD_REQUEST)
                raise PreviewResponseAborted()
            if sent > MAX_RESPONSE_BODY:
                stream.fail(FAIL_TOO_LARGE)
                raise PreviewResponseAborted()
            await send({"type": "http.response.body", "body": value, "more_body": True})
            service.note_bytes(user_id, outbound=len(value))
            stream.returned(len(value))
            # A complete response is never aborted: that would close a connection
            # another user's request may already use.
            if sent != length and await service.usage.check(user_id):
                service.note_budget_refusal()
                stream.fail(FAIL_BUDGET)
                raise PreviewResponseAborted()
        # The browser may go once it has the response: that is no reset.
        pump.cancel()
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        if not ended:
            # The agent's END; anything else is dropped and the stream closes.
            with contextlib.suppress(StreamFailed, TimeoutError):
                await asyncio.wait_for(stream.next_event(), END_WAIT_SECONDS)
    finally:
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        if stream.failed is not None:
            service.note_reset()
            if stream.failed not in (FAIL_CLIENT_GONE, FAIL_BUDGET):
                logger.info(
                    "preview.stream_reset agent_id=%s grant_id=%s code=%s started=%s",
                    stream.grant.agent_id,
                    stream.grant.grant_id,
                    stream.failed,
                    started,
                )
        else:
            # Tells the agent to stop, unless both sides already ended.
            stream.fail(FAIL_CLIENT_GONE)
        stream.close()


async def _watch_access(
    service: "PreviewService", preview_pass: PreviewPass, label: str, stream: RelayStream
) -> None:
    """Repeat the access check, without the cache, while a long stream
    (server-sent events, an HMR socket) stays open: a removed device, a
    blocked account or a changed owner ends it within one interval."""
    while True:
        await asyncio.sleep(ACCESS_RECHECK_SECONDS)
        try:
            await service.check_access(preview_pass, label, fresh=True)
        except AccessDenied:
            stream.fail(FAIL_ACCESS_REVOKED)
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Try again next interval; a failed check grants nothing new.
            logger.warning("preview.access_recheck_failed error=%s", type(exc).__name__)


async def _pump_request(
    stream: RelayStream,
    receive: Receive,
    service: "PreviewService",
    user_id: str,
    has_body: bool,
) -> None:
    """Send the request body with the credit rules, then watch for the
    browser leaving, which cancels the stream (a server-sent event stream
    would otherwise stay open on the agent)."""
    try:
        if has_body:
            total = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    stream.fail(FAIL_CLIENT_GONE)
                    return
                body = message.get("body", b"")
                total += len(body)
                if total > MAX_REQUEST_BODY:
                    stream.fail(FAIL_TOO_LARGE)
                    return
                for offset in range(0, len(body), MAX_DATA):
                    piece = body[offset:offset + MAX_DATA]
                    await stream.send_data(piece)
                    service.note_bytes(user_id, inbound=len(piece))
                if await service.usage.check(user_id):
                    service.note_budget_refusal()
                    stream.fail(FAIL_BUDGET)
                    return
                if not message.get("more_body", False):
                    break
            stream.send_end()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                stream.fail(FAIL_CLIENT_GONE)
                return
    except StreamFailed:
        return


async def _serve_websocket(
    scope: Scope, receive: Receive, send: Send, service: "PreviewService", label: str
) -> None:
    message = await receive()
    if message["type"] != "websocket.connect":
        return
    headers = _headers(scope)
    admitted = await _admit(scope, receive, send, service, label, headers)
    if admitted is None:
        return
    access, preview_pass = admitted
    user_id = preview_pass.user_id
    browser = _Browser(receive)
    stream = await _open_stream(scope, browser, send, service, access, user_id, headers)
    if stream is None:
        return
    try:
        watch = asyncio.create_task(_watch_access(service, preview_pass, label, stream))
        try:
            await _relay_websocket(scope, browser, send, stream, access.socket, service, user_id)
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
            if stream.failed is not None:
                service.note_reset()
            else:
                stream.fail(FAIL_CLIENT_GONE)
            stream.close()
    finally:
        service.release_slot(access.grant)


async def _fail_when_left(browser: _Browser, stream: RelayStream) -> None:
    await browser.left()
    stream.fail(FAIL_CLIENT_GONE)


async def _relay_websocket(
    scope: Scope,
    browser: _Browser,
    send: Send,
    stream: RelayStream,
    socket: "AgentPreviewSocket",
    service: "PreviewService",
    user_id: str,
) -> None:
    leaving = asyncio.create_task(_fail_when_left(browser, stream))
    try:
        _, head = await stream.next_event()
    except StreamFailed as exc:
        if exc.code != FAIL_CLIENT_GONE:
            status, page = _failure_page(exc.code, stream.grant)
            await _refuse(scope, browser.receive, send, status, page)
        return
    finally:
        leaving.cancel()
        await asyncio.gather(leaving, return_exceptions=True)
    if head.status != 101:
        await _refused_upgrade(scope, send, head)
        return
    await send({
        "type": "websocket.accept",
        "subprotocol": head.subprotocol,
        "headers": _response_headers(head, upgrade=True),
    })
    tasks = {
        asyncio.create_task(_browser_to_agent(browser.receive, stream, service, user_id)),
        asyncio.create_task(_agent_to_browser(send, stream, socket, service, user_id)),
    }
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _refused_upgrade(scope: Scope, send: Send, head: Head) -> None:
    """The dev server refused the upgrade: pass its status and headers on.
    Its body is dropped; the stream ends when the caller closes it."""
    filtered = [
        (name, value)
        for name, value in _response_headers(head)
        if name not in {n.encode() for n, _ in _PREVIEW_RESPONSE_HEADERS}
    ]
    await _deny_handshake(scope, send, head.status, filtered)


async def _browser_to_agent(
    receive: Receive, stream: RelayStream, service: "PreviewService", user_id: str
) -> None:
    step = MAX_DATA - 1
    try:
        while True:
            message = await receive()
            if message["type"] == "websocket.disconnect":
                # END closes the dev server's socket.
                stream.send_end()
                return
            if message["type"] != "websocket.receive":
                continue
            text = message.get("text")
            if text is not None:
                data, flags = text.encode("utf-8"), WS_TEXT
            else:
                data, flags = message.get("bytes") or b"", 0
            offset = 0
            while True:
                piece = data[offset:offset + step]
                offset += step
                last = offset >= len(data)
                await stream.send_data(bytes([flags | (WS_LAST if last else 0)]) + piece)
                service.note_bytes(user_id, inbound=len(piece))
                if last:
                    break
            if await service.usage.check(user_id):
                service.note_budget_refusal()
                stream.fail(FAIL_BUDGET)
                return
    except StreamFailed:
        return


async def _agent_to_browser(
    send: Send,
    stream: RelayStream,
    socket: "AgentPreviewSocket",
    service: "PreviewService",
    user_id: str,
) -> None:
    parts: list[bytes] = []
    # Bytes of the unfinished message, also counted in socket.ws_buffered.
    held = 0
    close_code = 1000
    try:
        while True:
            kind, value = await stream.next_event()
            if kind == "end":
                break
            if not value:
                stream.fail(RESET_BAD_REQUEST)
                close_code = 1011
                break
            flags, piece = value[0], value[1:]
            if held + len(piece) > MAX_WS_MESSAGE:
                stream.fail(RESET_BAD_REQUEST)
                close_code = 1009
                break
            if flags & WS_LAST:
                data = b"".join((*parts, piece))
                parts = []
                # Counted until send returns: a slow browser keeps it here.
                # No cap check, so a message can always finish.
                held += len(piece)
                socket.ws_buffered += len(piece)
                if flags & WS_TEXT:
                    try:
                        text = data.decode("utf-8")
                    except UnicodeDecodeError:
                        stream.fail(RESET_BAD_REQUEST)
                        close_code = 1007
                        break
                    await send({"type": "websocket.send", "text": text})
                else:
                    await send({"type": "websocket.send", "bytes": data})
                socket.ws_buffered -= held
                held = 0
            elif piece:
                if socket.ws_buffered + len(piece) > MAX_WS_BUFFERED_PER_AGENT:
                    stream.fail(FAIL_BUFFER_FULL)
                    close_code = 1009
                    break
                parts.append(piece)
                held += len(piece)
                socket.ws_buffered += len(piece)
            service.note_bytes(user_id, outbound=len(piece))
            # Credit goes back once the bytes went on, or into the buffer of a
            # message that is still coming: a message larger than the window
            # must not stall its own stream.
            stream.returned(len(value))
            if await service.usage.check(user_id):
                service.note_budget_refusal()
                stream.fail(FAIL_BUDGET)
                close_code = 1008
                break
    except StreamFailed as exc:
        close_code = 1008 if exc.code in (FAIL_BUDGET, FAIL_ACCESS_REVOKED) else 1011
    except OSError:
        # The browser left while a message was on its way.
        stream.fail(FAIL_CLIENT_GONE)
        return
    finally:
        socket.ws_buffered -= held
    try:
        await send({"type": "websocket.close", "code": close_code})
    except (OSError, RuntimeError):
        pass
