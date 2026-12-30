"""Header rewrites between a preview page and the dev server on this computer.

Dev servers check the ``Host`` and ``Origin`` of a request (Vite against
``server.allowedHosts``, Next.js on ``/_next/*``), so a request leaves the agent
as if the browser were at ``http://localhost:<port>``. No ``X-Forwarded-*`` header
is added: Next.js Server Actions compare ``Origin`` with ``X-Forwarded-Host``
before ``Host``, so that header would break them. Bodies pass unchanged.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TypeGuard
from urllib.parse import urlsplit, urlunsplit

HOP_BY_HOP = frozenset({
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
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})

MAX_TARGET_CHARS = 16384
MAX_HEADERS = 256
MAX_HEADER_BYTES = 256 * 1024
_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_BAD_VALUE_CHARS = re.compile(r"[\r\n\x00]")

Headers = list[tuple[str, str]]


def valid_target(target: object) -> TypeGuard[str]:
    """An origin-form request target: one leading slash, printable ASCII, no
    fragment. With the host and port fixed by the grant, no target can reach
    another server."""
    return (
        isinstance(target, str)
        and 0 < len(target) <= MAX_TARGET_CHARS
        and target.startswith("/")
        and not target.startswith("//")
        and target.isascii()
        and target.isprintable()
        and " " not in target
        and "#" not in target
    )


def valid_method(method: object) -> TypeGuard[str]:
    return isinstance(method, str) and 0 < len(method) <= 32 and bool(_TOKEN.match(method))


def parse_headers(raw: object) -> Headers | None:
    """The ``[[name, value], ...]`` list of an ``OPEN`` frame, or None when it is
    malformed or too large."""
    if not isinstance(raw, list) or len(raw) > MAX_HEADERS:
        return None
    headers: Headers = []
    size = 0
    for item in raw:
        if not isinstance(item, list) or len(item) != 2:
            return None
        name, value = item
        if not isinstance(name, str) or not isinstance(value, str):
            return None
        if not _TOKEN.match(name) or _BAD_VALUE_CHARS.search(value):
            return None
        size += len(name) + len(value)
        if size > MAX_HEADER_BYTES:
            return None
        headers.append((name, value))
    return headers


def _listed_by_connection(headers: Iterable[tuple[str, str]]) -> set[str]:
    listed: set[str] = set()
    for name, value in headers:
        if name.lower() == "connection":
            listed.update(token.strip().lower() for token in value.split(",") if token.strip())
    return listed


def local_origin(value: str, port: int) -> str:
    """``Origin`` or ``Referer`` with scheme, host and port of the dev server; the
    path and query stay. ``null`` and values without a host stay as they are."""
    try:
        parts = urlsplit(value)
    except ValueError:
        return value
    if not parts.scheme or not parts.netloc:
        return value
    return urlunsplit(("http", f"localhost:{port}", parts.path, parts.query, ""))


def rewrite_request_headers(headers: Iterable[tuple[str, str]], port: int) -> Headers:
    headers = list(headers)
    listed = _listed_by_connection(headers)
    out: Headers = [("Host", f"localhost:{port}")]
    for name, value in headers:
        lower = name.lower()
        if (
            lower == "host"
            or lower in HOP_BY_HOP
            or lower in listed
            or lower == "forwarded"
            or lower.startswith("x-forwarded-")
        ):
            continue
        if lower in ("origin", "referer"):
            value = local_origin(value, port)
        out.append((name, value))
    return out


def local_location(value: str, port: int) -> str:
    """A ``Location`` that points at this dev server (loopback host, grant
    port) becomes a path, so the browser stays on the preview origin. Any
    other value stays."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
        location_port = parts.port
    except ValueError:
        return value
    if (
        parts.scheme.lower() not in ("", "http", "https")
        or not parts.netloc
        or host not in LOOPBACK_HOSTS
        or location_port != port
        or parts.username is not None
    ):
        return value
    path = parts.path or "/"
    if path.startswith("//") or path.startswith("/\\"):
        # A browser reads this as another host: an open redirect.
        return value
    return urlunsplit(("", "", path, parts.query, parts.fragment))


def strip_cookie_domain(value: str) -> str:
    """``Set-Cookie`` without its ``Domain`` attribute: the cookie then belongs to
    the preview host alone."""
    first, *attributes = value.split(";")
    kept = [a for a in attributes if a.split("=", 1)[0].strip().lower() != "domain"]
    return ";".join([first, *kept])


def rewrite_response_headers(headers: Iterable[tuple[str, str]], port: int) -> Headers:
    headers = list(headers)
    listed = _listed_by_connection(headers)
    out: Headers = []
    for name, value in headers:
        lower = name.lower()
        if lower in HOP_BY_HOP or lower in listed:
            continue
        if lower == "location":
            value = local_location(value, port)
        elif lower == "set-cookie":
            value = strip_cookie_domain(value)
        out.append((name, value))
    return out
