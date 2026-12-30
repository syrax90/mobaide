"""The loopback half of a preview stream: one request to the dev server.

The request goes to ``http://<grant address>:<grant port>`` and the target of
the ``OPEN`` frame, never to another host or port: no header, path or query
selects the destination, and neither redirects nor system proxies are
followed.
"""
from __future__ import annotations

import asyncio
import codecs
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus, InvalidURI

from .frames import (
    MAX_DATA,
    RESET_BAD_REQUEST,
    RESET_CONNECT_FAILED,
    RESET_UPSTREAM_ERROR,
    WS_LAST,
    WS_TEXT,
)
from .rewrites import Headers, rewrite_request_headers, rewrite_response_headers
from .streams import PreviewStream, StreamReset

CONNECT_TIMEOUT = 5.0
MAX_WS_MESSAGE = 16 * 1024 * 1024
# How long a dev server gets to read its last messages and answer the close. Less
# than the 10 s without progress after which the relay resets the stream.
CLOSE_TIMEOUT = 8.0
_WS_HANDSHAKE_HEADERS = frozenset({
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-protocol",
    "sec-websocket-accept",
})
# httpx adds these to each request; a header the browser did not send must
# not reach the dev server.
_HTTPX_DEFAULT_HEADERS = ("accept", "accept-encoding", "user-agent", "connection")


@dataclass(frozen=True)
class OpenRequest:
    method: str
    target: str
    headers: Headers
    upgrade: bool


class _NoRedirectConnect(connect):
    """A redirect answer goes back to the browser; the agent never follows it."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def _has_body(headers: Headers) -> bool:
    for name, value in headers:
        lower = name.lower()
        if lower == "transfer-encoding":
            return True
        if lower == "content-length":
            return value.strip() != "0"
    return False


async def _request_body(stream: PreviewStream) -> AsyncIterator[bytes]:
    while True:
        chunk = await stream.receive()
        if chunk is None:
            return
        yield chunk
        await stream.consumed(len(chunk))


class LoopbackProxy:
    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            # No total timeout: server-sent events stay open. The jar refuses
            # every cookie: only the browser's own Cookie header may reach the
            # dev server, never one that another grant or request set.
            self._client = httpx.AsyncClient(
                cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(None, connect=CONNECT_TIMEOUT),
                limits=httpx.Limits(max_connections=None, max_keepalive_connections=32),
            )
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def http(
        self, stream: PreviewStream, address: str, port: int, request: OpenRequest
    ) -> None:
        headers = rewrite_request_headers(request.headers, port)
        try:
            # latin-1 both ways keeps each header byte as the browser sent it.
            raw_headers = [(n.encode("latin-1"), v.encode("latin-1")) for n, v in headers]
        except UnicodeEncodeError as exc:
            raise StreamReset(RESET_BAD_REQUEST) from exc
        client = self._http()
        url = httpx.URL(
            scheme="http", host=address, port=port, raw_path=request.target.encode("ascii")
        )
        try:
            outgoing = client.build_request(
                request.method,
                url,
                headers=raw_headers,
                content=_request_body(stream) if _has_body(request.headers) else None,
            )
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise StreamReset(RESET_BAD_REQUEST) from exc
        sent = {name.lower() for name, _ in headers}
        for name in _HTTPX_DEFAULT_HEADERS:
            if name not in sent and name in outgoing.headers:
                del outgoing.headers[name]
        try:
            response = await client.send(outgoing, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise StreamReset(RESET_CONNECT_FAILED) from exc
        except httpx.HTTPError as exc:
            raise StreamReset(RESET_UPSTREAM_ERROR) from exc
        try:
            response_headers = [
                (name.decode("latin-1"), value.decode("latin-1"))
                for name, value in response.headers.raw
            ]
            await stream.send_head(
                response.status_code, rewrite_response_headers(response_headers, port)
            )
            # aiter_raw: the body and its Content-Encoding pass unchanged, and
            # each piece goes on as it arrives (a chunk size would hold back
            # server-sent events until the chunk fills).
            async for chunk in response.aiter_raw():
                await stream.send_data(chunk)
            await stream.send_end()
        except httpx.HTTPError as exc:
            raise StreamReset(RESET_UPSTREAM_ERROR) from exc
        finally:
            await response.aclose()

    async def websocket(
        self, stream: PreviewStream, address: str, port: int, request: OpenRequest
    ) -> None:
        origin: str | None = None
        subprotocols: list[str] = []
        extra: Headers = []
        for name, value in rewrite_request_headers(request.headers, port):
            lower = name.lower()
            if lower == "sec-websocket-protocol":
                subprotocols.extend(p.strip() for p in value.split(",") if p.strip())
            elif lower == "origin":
                origin = value
            elif lower != "host" and lower not in _WS_HANDSHAKE_HEADERS:
                extra.append((name, value))
        try:
            # The URI names the host the dev server checks; host= and port=
            # pin the socket to the grant's address.
            upstream = await _NoRedirectConnect(
                f"ws://localhost:{port}{request.target}",
                host=address,
                port=port,
                origin=origin,  # type: ignore[arg-type]
                subprotocols=subprotocols or None,  # type: ignore[arg-type]
                additional_headers=extra,
                user_agent_header=None,
                proxy=None,
                compression=None,
                open_timeout=CONNECT_TIMEOUT,
                ping_interval=None,
                close_timeout=CLOSE_TIMEOUT,
                max_size=MAX_WS_MESSAGE,
            )
        except InvalidStatus as exc:
            await self._refused_upgrade(stream, exc, port)
            return
        except (OSError, asyncio.TimeoutError, InvalidHandshake, InvalidURI) as exc:
            raise StreamReset(RESET_CONNECT_FAILED) from exc
        try:
            response_headers = [
                (name, value)
                for name, value in upstream.response.headers.raw_items()
                if name.lower() not in _WS_HANDSHAKE_HEADERS
            ] if upstream.response is not None else []
            await stream.send_head(
                101,
                rewrite_response_headers(response_headers, port),
                subprotocol=upstream.subprotocol,
            )
            await self._pump(stream, upstream)
        finally:
            await _close(upstream)
        # Last: the relay gives the slot of this stream to another one then.
        await stream.send_end()

    async def _refused_upgrade(self, stream: PreviewStream, exc: InvalidStatus, port: int) -> None:
        response = exc.response
        await stream.send_head(
            response.status_code, rewrite_response_headers(response.headers.raw_items(), port)
        )
        if response.body:
            await stream.send_data(response.body)
        await stream.send_end()

    async def _pump(self, stream: PreviewStream, upstream: ClientConnection) -> None:
        """Pass messages both ways until one side ends."""
        tasks = {
            asyncio.create_task(_upstream_to_relay(stream, upstream)),
            asyncio.create_task(_relay_to_upstream(stream, upstream)),
        }
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None:
                raise exc


async def _upstream_to_relay(stream: PreviewStream, upstream: ClientConnection) -> None:
    step = MAX_DATA - 1
    try:
        async for message in upstream:
            if isinstance(message, str):
                data, flags = message.encode("utf-8"), WS_TEXT
            else:
                data, flags = bytes(message), 0
            offset = 0
            while True:
                piece = data[offset:offset + step]
                offset += step
                last = offset >= len(data)
                await stream.send_data(bytes([flags | (WS_LAST if last else 0)]) + piece)
                if last:
                    break
    except ConnectionClosed:
        pass


async def _relay_to_upstream(stream: PreviewStream, upstream: ClientConnection) -> None:
    try:
        while True:
            payload = await stream.receive()
            if payload is None:
                # Here, while the other direction still reads: a dev server that
                # sends a lot would not get its answer to the close through.
                await _close(upstream)
                return
            if not payload:
                raise StreamReset(RESET_BAD_REQUEST)
            text = bool(payload[0] & WS_TEXT)
            if payload[0] & WS_LAST:
                await upstream.send(_utf8(payload[1:]) if text else payload[1:])
                await stream.consumed(len(payload))
            else:
                await upstream.send(_fragments(stream, payload, text))
    except ConnectionClosed:
        pass


async def _close(upstream: ClientConnection) -> None:
    """Close the dev server's socket. The timeout of websockets does not run while
    the close waits behind data that the dev server does not read."""
    try:
        async with asyncio.timeout(CLOSE_TIMEOUT):
            await upstream.close()
    except TimeoutError:
        upstream.transport.abort()


def _utf8(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise StreamReset(RESET_BAD_REQUEST) from exc


async def _fragments(
    stream: PreviewStream, payload: bytes, text: bool
) -> AsyncIterator[str | bytes]:
    """The fragments of one message, each passed on as it arrives.

    Credit for a fragment goes back after the dev server's socket took it, so
    a stream never holds more than its window, however long the message.
    """
    decoder = codecs.getincrementaldecoder("utf-8")() if text else None
    size = 0
    while True:
        last = bool(payload[0] & WS_LAST)
        data = payload[1:]
        size += len(data)
        if size > MAX_WS_MESSAGE:
            raise StreamReset(RESET_BAD_REQUEST)
        if decoder is None:
            yield data
        else:
            try:
                chunk = decoder.decode(data, final=last)
            except UnicodeDecodeError as exc:
                raise StreamReset(RESET_BAD_REQUEST) from exc
            yield chunk
        await stream.consumed(len(payload))
        if last:
            return
        following = await stream.receive()
        if not following:
            # END or an empty frame inside a message.
            raise StreamReset(RESET_BAD_REQUEST)
        payload = following
