"""Hostile relays for the end-to-end tests.

``HostileRelay`` is a WebSocket man-in-the-middle between a device and the
relay. It stands for a relay that tampers with a secure connection: the
device connects here, and this proxy opens the same route on the real relay.
A test gives a ``tamper`` hook that changes, repeats or drops binary frames,
or a ``reroute`` hook that sends the connection to a different relay route.

``TunnelTap`` sits between an agent and the relay instead. It stands for a
relay that sends the agent messages of its own.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import websockets
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.frames import Close

from mobaide.relay.envelope import (
    CH_CONTROL,
    CH_EVENTS,
    CH_SECURE,
    CH_SESSION_IO,
    CH_SESSIONS_LIST,
    decode,
    encode,
)
from mobaide.secure_channel.channel import build_prologue
from mobaide.secure_channel.connections import PURPOSE_NAMES
from mock_mobile_client import FRAME_INPUT, MockDevice, SecureConnection

TO_AGENT = "to_agent"
TO_DEVICE = "to_device"

# (direction, index of the binary frame in that direction, frame) -> the
# frames to forward in its place. Frame 0 is the handshake message and
# frame 1 the open request or the open result; records follow.
Tamper = Callable[[str, int, bytes], list[bytes]]

# Codes that a close frame may not carry (RFC 6455, 7.4.1).
_UNSENDABLE_CLOSE_CODES = frozenset({1005, 1006, 1015})


def _forward_unchanged(_direction: str, _index: int, frame: bytes) -> list[bytes]:
    return [frame]


class HostileRelay:
    """Serve ``ws_base`` on loopback and pipe each connection to ``upstream_ws_base``."""

    def __init__(
        self,
        upstream_ws_base: str,
        tamper: Tamper | None = None,
        *,
        reroute: Callable[[str], str] | None = None,
    ) -> None:
        self._upstream = upstream_ws_base.rstrip("/")
        self._tamper = tamper or _forward_unchanged
        # Maps the path and query that the device asked for to the one that
        # this proxy opens on the relay.
        self._reroute = reroute or (lambda path: path)
        self._server = None
        self.ws_base = ""

    async def __aenter__(self) -> "HostileRelay":
        self._server = await serve(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.ws_base = f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *_exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, device) -> None:
        try:
            agent_side = await connect(
                self._upstream + self._reroute(device.request.path)
            )
        except websockets.WebSocketException:
            await device.close(1011)
            return
        await asyncio.gather(
            self._pump(device, agent_side, TO_AGENT),
            self._pump(agent_side, device, TO_DEVICE),
        )

    async def _pump(self, source, sink, direction: str) -> None:
        index = 0
        try:
            async for frame in source:
                if isinstance(frame, str):
                    await sink.send(frame)
                    continue
                for forwarded in self._tamper(direction, index, frame):
                    await sink.send(forwarded)
                index += 1
        except websockets.ConnectionClosed:
            pass
        # Pass the close on with its code, as an honest relay does.
        code = source.close_code or 1000
        if code in _UNSENDABLE_CLOSE_CODES:
            code = 1011
        await sink.close(code, source.close_reason or "")


# The ID prefix of each message that a ``TunnelTap`` makes itself. A reply of
# the agent that names such an ID stays at the tap: the relay never sent the
# message.
INJECTED = "tap-"

TUNNEL_PATH = "/ws/agent-tunnel"
_PLAINTEXT_STREAMS = (CH_SESSION_IO, CH_SESSIONS_LIST, CH_EVENTS)


@dataclass(frozen=True)
class TunnelFrame:
    """One message that the agent sent on its tunnel. A text message (the
    auth message) has no channel."""

    channel: int | None
    session_id: str
    payload: bytes

    def control(self) -> dict | None:
        """The JSON object of a ``CH_CONTROL`` message, else None."""
        if self.channel != CH_CONTROL:
            return None
        try:
            value = json.loads(self.payload)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None


def _tunnel_frame(message: str | bytes) -> TunnelFrame:
    if isinstance(message, str):
        return TunnelFrame(None, "", message.encode("utf-8"))
    try:
        channel, session_id, payload = decode(message)
    except ValueError:
        return TunnelFrame(-1, "", message)
    return TunnelFrame(channel, session_id, payload)


def _injected_id(frame: TunnelFrame) -> str | None:
    if frame.channel == CH_SECURE:
        return frame.session_id if frame.session_id.startswith(INJECTED) else None
    ctrl = frame.control()
    for key in ("request_id", "subscription_id", "session_id", "connection_id"):
        value = ctrl.get(key) if ctrl is not None else None
        if isinstance(value, str) and value.startswith(INJECTED):
            return value
    return None


def _matches(frame: TunnelFrame, fields: dict[str, Any]) -> bool:
    ctrl = frame.control()
    return ctrl is not None and all(ctrl.get(k) == v for k, v in fields.items())


class TunnelTap:
    """A relay in front of the relay, on the agent's side of the tunnel.

    The agent's tunnel goes through the tap to the real relay, which still
    authenticates the agent and serves the devices. The tap keeps each
    message that the agent sends. A test puts messages of its own on the
    tunnel, as a relay that an attacker controls can do, and can host a
    secure connection itself. The tap runs an event loop on a thread of its
    own, so it outlives the ``asyncio.run`` calls of a test and the restarts
    of its agent. Any other socket that the agent opens on the relay passes
    through unchanged; ``dialled`` has the path of each connection.
    """

    def __init__(self, upstream_ws_base: str) -> None:
        self._upstream = upstream_ws_base.rstrip("/")
        self._seen = threading.Condition()
        self._from_agent: list[TunnelFrame] = []
        self._agent_side = None
        self._hosted: dict[str, _HostedSocket] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server = None
        self.ws_base = ""
        self.dialled: list[str] = []

    def start(self) -> "TunnelTap":
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="tunnel-tap", daemon=True
        )
        self._thread.start()
        self._call(self._serve())
        return self

    def stop(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            self._call(self._shutdown())
        finally:
            loop.call_soon_threadsafe(loop.stop)
            self._thread.join(timeout=10)
            self._loop = None

    def _call(self, coro, timeout: float = 15.0):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    async def _serve(self) -> None:
        self._server = await serve(
            self._handle, "127.0.0.1", 0, max_size=None, ping_interval=None
        )
        port = self._server.sockets[0].getsockname()[1]
        self.ws_base = f"ws://127.0.0.1:{port}"

    async def _shutdown(self) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, agent_side) -> None:
        path = agent_side.request.path
        self.dialled.append(path)
        try:
            relay_side = await connect(
                self._upstream + path,
                max_size=None,
                ping_interval=None,
                open_timeout=10,
            )
        except (OSError, websockets.WebSocketException):
            await agent_side.close(1011)
            return
        if path != TUNNEL_PATH:
            await asyncio.gather(
                _pump(agent_side, relay_side, lambda _message: True),
                _pump(relay_side, agent_side, lambda _message: True),
            )
            return
        self._agent_side = agent_side
        try:
            await asyncio.gather(
                _pump(agent_side, relay_side, self._route, self._record),
                _pump(relay_side, agent_side, lambda _message: True),
            )
        finally:
            if self._agent_side is agent_side:
                self._agent_side = None

    def _route(self, message: str | bytes) -> bool:
        """True to pass a message of the agent on to the relay. A reply to a
        message of the tap stays here."""
        frame = _tunnel_frame(message)
        injected = _injected_id(frame)
        if injected is None:
            return True
        hosted = self._hosted.get(injected)
        if hosted is not None:
            if frame.channel == CH_SECURE:
                hosted.deliver(frame.payload)
            elif (frame.control() or {}).get("type") == "secure_close":
                code = frame.control().get("code")
                hosted.deliver(Close(code if isinstance(code, int) else 1000, ""))
        return False

    def _record(self, message: str | bytes) -> None:
        # After the relay got the message: a test that sees it here knows
        # that the relay has it too.
        with self._seen:
            self._from_agent.append(_tunnel_frame(message))
            self._seen.notify_all()

    def mark(self) -> int:
        """The number of messages that the agent sent so far."""
        with self._seen:
            return len(self._from_agent)

    def from_agent(self, since: int = 0) -> list[TunnelFrame]:
        with self._seen:
            return list(self._from_agent[since:])

    def controls(self, since: int = 0, **fields: Any) -> list[dict]:
        """The control messages of the agent since ``since`` with these field values."""
        return [f.control() for f in self.from_agent(since) if _matches(f, fields)]

    def wait_for(
        self,
        match: Callable[[TunnelFrame], bool],
        *,
        since: int = 0,
        timeout: float = 15.0,
    ) -> TunnelFrame:
        """The first message of the agent from index ``since`` on that matches."""
        deadline = time.monotonic() + timeout
        index = since
        with self._seen:
            while True:
                while index < len(self._from_agent):
                    frame = self._from_agent[index]
                    index += 1
                    if match(frame):
                        return frame
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"no matching agent message after {timeout}s")
                self._seen.wait(remaining)

    def wait_control(self, *, since: int = 0, timeout: float = 15.0, **fields: Any) -> dict:
        frame = self.wait_for(
            lambda f: _matches(f, fields), since=since, timeout=timeout
        )
        return frame.control()

    async def await_control(
        self, *, since: int = 0, timeout: float = 15.0, **fields: Any
    ) -> dict:
        return await asyncio.to_thread(
            self.wait_control, since=since, timeout=timeout, **fields
        )

    def auth_capabilities(self) -> dict:
        """The capabilities in the agent's latest auth message."""
        for frame in reversed(self.from_agent()):
            if frame.channel is None:
                message = json.loads(frame.payload)
                if message.get("type") == "auth":
                    return message.get("capabilities") or {}
        raise LookupError("the agent sent no auth message through the tap")

    async def _send(self, frame: bytes) -> None:
        agent_side = self._agent_side
        if agent_side is None:
            raise ConnectionError("no agent tunnel at the tap")
        await agent_side.send(frame)

    def send(self, channel: int, session_id: str, payload: bytes) -> None:
        """Put one message of the tap on the tunnel, toward the agent."""
        self._call(self._send(encode(channel, session_id, payload)))

    def send_control(self, message: dict) -> None:
        self.send(CH_CONTROL, "", json.dumps(message).encode("utf-8"))

    async def asend(self, channel: int, session_id: str, payload: bytes) -> None:
        """``send`` for a coroutine of another event loop."""
        await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(
                self._send(encode(channel, session_id, payload)), self._loop
            )
        )

    async def asend_control(self, message: dict) -> None:
        await self.asend(CH_CONTROL, "", json.dumps(message).encode("utf-8"))

    async def secure_connect(
        self,
        device: MockDevice,
        agent_id: str,
        purpose: str,
        *,
        session_id: str = "",
        timeout: float = 15.0,
    ) -> SecureConnection:
        """A secure connection that the tap hosts itself: the agent gets the
        open notice and the records from the tap, and the relay sees none
        of them."""
        connection_id = f"{INJECTED}{uuid.uuid4().hex}"
        hosted = _HostedSocket(self, connection_id)
        self._hosted[connection_id] = hosted
        notice = {"type": "secure_open", "connection_id": connection_id, "purpose": purpose}
        if session_id:
            notice["session_id"] = session_id
        await self.asend_control(notice)
        return await SecureConnection.open_on(
            hosted,
            device=device,
            agent_key=device.pinned[agent_id],
            prologue=build_prologue(PURPOSE_NAMES[purpose], agent_id, session_id),
            timeout=timeout,
        )


def injected_id(kind: str) -> str:
    return f"{INJECTED}{kind}-{uuid.uuid4().hex[:12]}"


async def tap_proxy(tap: TunnelTap, method: str, path: str, body: Any = None) -> dict:
    """A plaintext proxy request that the tap sends by itself; the agent's
    answer. Once it is back, the agent has read every earlier message of the
    tap: one reader takes the tunnel's messages in order."""
    request_id = injected_id("proxy")
    message = {"type": "proxy_request", "request_id": request_id, "method": method, "path": path}
    if body is not None:
        message["body"] = body
    await tap.asend_control(message)
    return await tap.await_control(type="proxy_response", request_id=request_id)


async def proxy_refusal(tap: TunnelTap, method: str, path: str, body: Any = None) -> Any:
    """The ``detail`` of the 403 that refuses such a request; the whole
    answer when the agent did not refuse it."""
    answer = await tap_proxy(tap, method, path, body)
    return answer["body"]["detail"] if answer["status"] == 403 else answer


async def plaintext_refusals(
    tap: TunnelTap, session_id: str, *, session_input: bytes, launch: dict[str, str]
) -> dict[str, Any]:
    """Send the agent a message of each plaintext path by itself: requests,
    session starts with ``launch``, a stop of ``session_id``, an attach to it,
    ``session_input`` for it and every stream. Return what the agent answered,
    by path; ``leaked_frames`` shows what the paths without an answer gave."""
    refusals = {
        "proxy": await proxy_refusal(tap, "POST", "/api/sessions", {}),
        "proxy_custom": await proxy_refusal(tap, "POST", "/api/sessions", launch),
    }
    create_id = injected_id("create")
    await tap.asend_control({"type": "create_session", "session_id": create_id, **launch})
    created = await tap.await_control(type="session_create_failed", session_id=create_id)
    refusals["create"] = created["error"]
    since = tap.mark()
    await tap.asend_control({"type": "stop_session", "session_id": session_id})
    stopped = await tap.await_control(
        since=since, type="session_stop_failed", session_id=session_id
    )
    refusals["stop"] = stopped["error"]
    subscription_id = injected_id("autoscan")
    await tap.asend_control({"type": "open_autoscan", "subscription_id": subscription_id})
    autoscan = await tap.await_control(type="close_autoscan", subscription_id=subscription_id)
    refusals["autoscan"] = autoscan["reason"]
    await tap.asend_control(
        {"type": "plaintext_streams", "events": 1, "sessions_list": 1, "sessions": {session_id: 1}}
    )
    await tap.asend_control({"type": "mobile_session_attach", "session_id": session_id})
    await tap.asend_control({"type": "request_events_snapshot"})
    await tap.asend(CH_SESSION_IO, session_id, FRAME_INPUT + session_input)
    refusals["after"] = await proxy_refusal(tap, "GET", "/api/version")
    return refusals


def leaked_frames(tap: TunnelTap, since: int) -> list[tuple[int, str]]:
    """The plaintext session output, session list and event frames that the
    agent sent since ``since``."""
    return [
        (frame.channel, frame.session_id)
        for frame in tap.from_agent(since)
        if frame.channel in _PLAINTEXT_STREAMS
    ]


class _HostedSocket:
    """The device end of a secure connection that a ``TunnelTap`` hosts, with
    the ``send``, ``recv`` and ``close`` that ``SecureConnection`` uses."""

    def __init__(self, tap: TunnelTap, connection_id: str) -> None:
        self._tap = tap
        self._connection_id = connection_id
        self._loop = asyncio.get_running_loop()
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._closed: Close | None = None

    def deliver(self, item: bytes | Close) -> None:
        """Called on the tap's thread."""
        try:
            self._loop.call_soon_threadsafe(self._inbox.put_nowait, item)
        except RuntimeError:
            pass  # The test's event loop has ended.

    async def recv(self) -> bytes:
        if self._closed is not None:
            raise websockets.ConnectionClosed(self._closed, None)
        item = await self._inbox.get()
        if isinstance(item, Close):
            self._closed = item
            raise websockets.ConnectionClosed(item, None)
        return item

    async def send(self, data: bytes) -> None:
        if self._closed is not None:
            raise websockets.ConnectionClosed(self._closed, None)
        await self._tap.asend(CH_SECURE, self._connection_id, data)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed is not None:
            return
        self._closed = Close(code, reason)
        # What the relay tells the agent when a device leaves.
        try:
            await self._tap.asend_control(
                {"type": "secure_close", "connection_id": self._connection_id}
            )
        except ConnectionError:
            pass


async def _pump(
    source,
    sink,
    forward: Callable[[str | bytes], bool],
    after: Callable[[str | bytes], None] = lambda _message: None,
) -> None:
    try:
        async for message in source:
            if forward(message):
                await sink.send(message)
            after(message)
    except websockets.ConnectionClosed:
        pass
    code = source.close_code or 1000
    if code in _UNSENDABLE_CLOSE_CODES:
        code = 1011
    await sink.close(code, source.close_reason or "")
