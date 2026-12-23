"""Headless mock-mobile client for the cross-process E2E harness.

Speaks the same REST + WebSocket protocol the Android app uses, against the
**central server only** — never the agent directly. The server validates the
mobile JWT and relays over the already-authenticated agent tunnel, so this
client authenticates exclusively to the server (see the relay-path analysis in
the issue: proxied requests and CH_SESSION_IO frames bypass agent-local auth).

Frame constants are imported from the live agent module rather than hardcoded,
so the harness can never drift from the wire contract pinned by
``tests/test_protocol_integrity.py``.

A device that is enrolled with an agent talks to it on the secure channel
(PROTOCOL.md, proto-v8): ``MockDevice`` holds the device key and the pinned
agent keys, and the ``secure_*`` helpers open secure connections. The
handshake and the records come from ``mobaide.secure_channel``, which
implements the device side too. ``EnrolledApp`` binds an enrolled device to one
agent: a test that is not about the channel itself uses it.

The plaintext helpers (``proxy_request``, ``drive_session``,
``read_sessions_list``) stand for an app from before the secure channel or a
device that is not enrolled. Only an agent in compatible mode serves them.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import websockets

from mobaide.agent.pairing_qr import parse_qr_payload_v2
from mobaide.agent.ws.session_io import (
    FRAME_EXECUTE,
    FRAME_INPUT,
    FRAME_OUTPUT,
    FRAME_REPLAY,
    FRAME_REPLAY_END,
    FRAME_SUBMIT,
)
from mobaide.relay.envelope import PROTOCOL_VERSION
from mobaide.secure_channel.approval_ticket import make_ticket
from mobaide.secure_channel.channel import (
    DeviceHandshake,
    DeviceHello,
    SecureChannel,
    build_prologue,
)
from mobaide.secure_channel.connections import (
    CLOSE_HANDSHAKE_FAILED,
    CLOSE_RECORD_INVALID,
    PURPOSE_NAMES,
    Timings,
)
from mobaide.secure_channel.device_link import (
    CAP_TICKET,
    ORDER_TICKET,
    ApprovalCode,
    LinkedAgent,
    LinkedAgents,
    new_link_secret,
    open_linked_agents,
    parse_approval_code,
    seal_linked_agents,
)
from mobaide.secure_channel.noise import KeyPair, NoiseError

__all__ = [
    "EnrolledApp",
    "MockDevice",
    "MockMobileClient",
    "SecureChannelClosed",
    "SecureConnection",
    "SecureOpenRefused",
    "SecureResponse",
    "FRAME_INPUT",
    "FRAME_SUBMIT",
    "FRAME_EXECUTE",
    "FRAME_OUTPUT",
    "PROTOCOL_VERSION",
]

_PURPOSES = PURPOSE_NAMES
_CLOSE_HANDSHAKE_FAILED = CLOSE_HANDSHAKE_FAILED
_CLOSE_RECORD_INVALID = CLOSE_RECORD_INVALID
_TIMINGS = Timings()
_PING_INTERVAL_S = _TIMINGS.ping_interval


@dataclass
class MockDevice:
    """One install of a client: its device key and the agent keys it pinned.

    The key is made at run time. ``pinned`` maps an agent ID to the agent
    public key that the device took from a pairing code, never from the relay.
    ``tickets`` maps an agent ID to the approval ticket that the device holds
    for it (PROTOCOL.md, "Secure channel approval ticket").
    """

    name: str = "e2e-mock-device"
    platform: str = "android"
    key: KeyPair = field(default_factory=KeyPair.generate, repr=False)
    device_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    pinned: dict[str, bytes] = field(default_factory=dict)
    tickets: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SecureResponse:
    """One response of the request channel."""

    status: int
    body: Any = None


class SecureChannelClosed(Exception):
    """The relay closed a secure connection. ``code`` is its close code."""

    def __init__(self, code: int) -> None:
        super().__init__(f"secure connection closed with {code}")
        self.code = code


class SecureOpenRefused(Exception):
    """The agent refused the open request, inside the channel. ``reason``
    comes with the error ``approval_refused``."""

    def __init__(self, error: str, close_code: int, reason: str | None = None) -> None:
        super().__init__(f"open refused: {error} (close {close_code})")
        self.error = error
        self.close_code = close_code
        self.reason = reason


def _close_code(exc: websockets.ConnectionClosed) -> int:
    return exc.rcvd.code if exc.rcvd is not None else 1006


class SecureConnection:
    """The device side of one open secure connection.

    Records and pings go on the wire through one lock, in the order the
    channel made them: the receiver counts records.
    """

    def __init__(self, ws, channel: SecureChannel) -> None:
        self._ws = ws
        self._channel = channel
        self._send_lock = asyncio.Lock()
        self._responses: dict[str, SecureResponse] = {}
        self._pinger: asyncio.Task | None = None
        self._received_since_ping = 0

    @classmethod
    async def open(
        cls,
        url: str,
        *,
        device: MockDevice,
        agent_key: bytes,
        prologue: bytes,
        pairing_secret: str | None = None,
        approval_ticket: str | None = None,
        early_messages: tuple[bytes, ...] = (),
        timeout: float = 15.0,
    ) -> "SecureConnection":
        """Run the five steps of a connection; return it once the agent accepted.

        ``early_messages`` go out directly after the open request, before
        the open result arrived, as the contract allows.
        """
        ws = await websockets.connect(url, open_timeout=timeout)
        return await cls.open_on(
            ws,
            device=device,
            agent_key=agent_key,
            prologue=prologue,
            pairing_secret=pairing_secret,
            approval_ticket=approval_ticket,
            early_messages=early_messages,
            timeout=timeout,
        )

    @classmethod
    async def open_on(
        cls,
        ws,
        *,
        device: MockDevice,
        agent_key: bytes,
        prologue: bytes,
        pairing_secret: str | None = None,
        approval_ticket: str | None = None,
        early_messages: tuple[bytes, ...] = (),
        timeout: float = 15.0,
    ) -> "SecureConnection":
        """``open`` on a socket that is open already: one with the ``send``,
        ``recv`` and ``close`` of a websocket, such as a connection that a
        test relay hosts itself."""
        try:
            handshake = DeviceHandshake(
                device_key=device.key, agent_public_key=agent_key, prologue=prologue
            )
            await ws.send(
                handshake.start(DeviceHello(name=device.name, platform=device.platform))
            )
            message_2 = await asyncio.wait_for(cls._next_binary(ws), timeout)
            try:
                channel = handshake.finish(message_2)
            except NoiseError:
                await ws.close(_CLOSE_HANDSHAKE_FAILED)
                raise
            conn = cls(ws, channel)
            request = {"device_id": device.device_id}
            if pairing_secret is not None:
                request["pairing_secret"] = pairing_secret
            if approval_ticket is not None:
                request["approval_ticket"] = approval_ticket
            await conn.send(json.dumps(request).encode("utf-8"))
            for message in early_messages:
                await conn.send(message)
            result = json.loads(await conn.recv(timeout))
            if result.get("ok") is not True:
                raise SecureOpenRefused(
                    str(result.get("error")),
                    await conn.wait_closed(timeout),
                    result.get("reason"),
                )
        except websockets.ConnectionClosed as exc:
            # The relay can accept and close (agent offline) before the
            # hello goes out: then the send fails, not the receive.
            raise SecureChannelClosed(_close_code(exc)) from exc
        except BaseException:
            await ws.close()
            raise
        conn._pinger = asyncio.create_task(conn._ping_loop())
        return conn

    @staticmethod
    async def _next_binary(ws) -> bytes:
        while True:
            try:
                frame = await ws.recv()
            except websockets.ConnectionClosed as exc:
                raise SecureChannelClosed(_close_code(exc)) from exc
            # A text message on a secure connection is never agent data.
            if isinstance(frame, bytes):
                return frame

    async def _ping_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(_PING_INTERVAL_S)
                await self._send_ping()
        except (websockets.ConnectionClosed, NoiseError):
            pass

    async def _send_ping(self) -> None:
        async with self._send_lock:
            self._received_since_ping = 0
            await self._ws.send(self._channel.ping())

    async def __aenter__(self) -> "SecureConnection":
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.close()

    async def close(self) -> None:
        if self._pinger is not None:
            self._pinger.cancel()
        await self._ws.close()

    async def send(self, message: bytes) -> None:
        """Send one message as its records."""
        async with self._send_lock:
            try:
                for record in self._channel.seal(message):
                    await self._ws.send(record)
            except websockets.ConnectionClosed as exc:
                raise SecureChannelClosed(_close_code(exc)) from exc

    async def recv(self, timeout: float = 15.0) -> bytes:
        """The next complete message. A record that fails its check raises
        ``NoiseError`` and closes the connection with 4021."""

        async def _loop() -> bytes:
            while True:
                record = await self._next_binary(self._ws)
                try:
                    message = self._channel.open(record)
                except NoiseError:
                    await self._ws.close(_CLOSE_RECORD_INVALID)
                    raise
                # Flow control: confirm early while a lot arrives, or the
                # agent holds the rest of a long message back.
                self._received_since_ping += len(record)
                if self._received_since_ping >= _TIMINGS.ack_step_bytes:
                    try:
                        await self._send_ping()
                    except websockets.ConnectionClosed as exc:
                        raise SecureChannelClosed(_close_code(exc)) from exc
                if message is not None:
                    return message

        return await asyncio.wait_for(_loop(), timeout)

    async def wait_closed(self, timeout: float = 15.0) -> int:
        """Wait until the relay closes the connection; return the close code."""

        async def _drain() -> int:
            while True:
                try:
                    await self._ws.recv()
                except websockets.ConnectionClosed as exc:
                    return _close_code(exc)

        return await asyncio.wait_for(_drain(), timeout)

    async def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        query: dict[str, str] | None = None,
        request_id: str | None = None,
        timeout: float = 30.0,
    ) -> SecureResponse:
        """One call on a ``requests`` connection; the request-channel twin of
        ``MockMobileClient.proxy_request``."""
        request_id = request_id or secrets.token_hex(16)
        request: dict[str, Any] = {
            "request_id": request_id,
            "method": method,
            "path": path,
        }
        if query:
            request["query"] = query
        if body is not None:
            request["body"] = body
        await self.send(json.dumps(request).encode("utf-8"))

        async def _await_response() -> SecureResponse:
            while request_id not in self._responses:
                response = json.loads(await self.recv(timeout))
                self._responses[response["request_id"]] = SecureResponse(
                    response["status"], response.get("body")
                )
            return self._responses.pop(request_id)

        return await asyncio.wait_for(_await_response(), timeout)

    async def read_replay(self, timeout: float = 15.0) -> bytes:
        """Consume the attach frames of a session (``s``, ``b``, ``o*``, ``e``);
        return the replayed output."""
        replayed = bytearray()
        in_replay = False
        while True:
            frame = await self.recv(timeout)
            kind = frame[:1]
            if kind == FRAME_REPLAY:
                in_replay = True
            elif kind == FRAME_REPLAY_END:
                return bytes(replayed)
            elif kind == FRAME_OUTPUT and in_replay:
                replayed.extend(frame[1:])

    async def collect_output(self, expect: bytes, timeout: float = 15.0) -> bytes:
        """Accumulate ``FRAME_OUTPUT`` payloads until they contain ``expect``."""
        buf = bytearray()

        async def _loop() -> bytes:
            while True:
                frame = await self.recv(timeout)
                if frame[:1] == FRAME_OUTPUT:
                    buf.extend(frame[1:])
                    if expect in buf:
                        return bytes(buf)

        return await asyncio.wait_for(_loop(), timeout)


class MockMobileClient:
    """Drives one disposable mobile identity against a running central server."""

    def __init__(self, server_base: str, *, http_timeout: float = 30.0) -> None:
        self.server_base = server_base.rstrip("/")
        # http://host:port -> ws://host:port ; https -> wss
        self.ws_base = "ws" + self.server_base[len("http"):]
        self._http = httpx.Client(base_url=self.server_base, timeout=http_timeout)
        self.access_token: str | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "MockMobileClient":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def health(self, *, token: str | None = None) -> dict:
        """GET /api/health. Attaches a Bearer token (explicit or the logged-in
        owner's) when available, since the agent counts are admin-gated."""
        token = token if token is not None else self.access_token
        headers = self._bearer(token) if token else {}
        resp = self._http.get("/api/health", headers=headers)
        resp.raise_for_status()
        return resp.json()

    def login(self, email: str, password: str) -> str:
        """Log in and return the access token without touching ``self.access_token``.

        Used to mint a token for an identity distinct from the logged-in
        owner (e.g. an admin, for the health-count-gated readiness poll) —
        agent-ownership endpoints reject admin tokens, so the owner identity
        driven by ``register_and_login``/``access_token`` must stay untouched.
        """
        resp = self._http.post(
            "/api/auth/login", json={"email": email, "password": password}
        )
        resp.raise_for_status()
        token = resp.json().get("access_token")
        if not token:
            raise RuntimeError(f"no access_token from login: {resp.json()!r}")
        return token

    def register_and_login(self, email: str, password: str) -> str:
        """Create the owner user (verification disabled in test mode) and keep its dashboard JWT."""
        resp = self._http.post(
            "/api/auth/register", json={"email": email, "password": password}
        )
        token = resp.json().get("access_token") if resp.status_code == 200 else None
        if not token:
            # Already registered (re-run) or verification-gated: fall back to login.
            resp = self._http.post(
                "/api/auth/login", json={"email": email, "password": password}
            )
            resp.raise_for_status()
            token = resp.json().get("access_token")
        if not token:
            raise RuntimeError(f"no access_token from register/login: {resp.json()!r}")
        self.access_token = token
        return token

    def _bearer(self, token: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token or self.access_token}"}

    def list_agents(self) -> list[dict]:
        resp = self._http.get("/api/agents", headers=self._bearer())
        resp.raise_for_status()
        return resp.json()

    def delete_agent(self, agent_id: str, *, uninstall: bool = False) -> None:
        """DELETE /api/agents/{id}; ``uninstall`` also orders the agent to remove itself."""
        resp = self._http.delete(
            f"/api/agents/{agent_id}",
            params={"uninstall": "true" if uninstall else "false"},
            headers=self._bearer(),
        )
        resp.raise_for_status()

    def wait_agents_online(
        self,
        minimum: int = 1,
        *,
        timeout: float = 30.0,
        interval: float = 0.25,
        token: str | None = None,
    ) -> dict:
        """Poll /api/health until ``agents_online >= minimum`` (the correct cross-process gate).

        ``token`` must be an admin token — the counts are admin-gated, so an
        anonymous or non-admin poll would never see ``agents_online`` rise
        and would time out even once the agent tunnel is actually up.
        """
        deadline = time.monotonic() + timeout
        last: dict | None = None
        while time.monotonic() < deadline:
            try:
                last = self.health(token=token)
                if last.get("agents_online", 0) >= minimum:
                    return last
            except httpx.HTTPError:
                pass
            time.sleep(interval)
        raise TimeoutError(
            f"agents_online < {minimum} after {timeout}s (last health={last!r})"
        )

    def mint_mobile_token(
        self,
        agent_id: str,
        *,
        device_name: str = "e2e-mock-device",
        device: MockDevice | None = None,
    ) -> str:
        """Mint a mobile access JWT for ``agent_id``.

        For ``device`` the token carries its relay device ID; else the
        device ID is a fresh UUID.
        """
        device_id = device.device_id if device is not None else str(uuid.uuid4())
        if device is not None:
            device_name = device.name
        resp = self._http.post(
            f"/api/agents/{agent_id}/token",
            json={"mobile_device_id": device_id, "mobile_device_name": device_name},
            headers=self._bearer(),
        )
        resp.raise_for_status()
        return resp.json()["access_token"]

    def wait_agent_online(
        self, agent_id: str, *, timeout: float = 45.0, interval: float = 0.25
    ) -> dict:
        """Poll the owner's agent list until ``agent_id`` has a live tunnel."""
        return self._wait_agent(agent_id, True, timeout, interval)

    def wait_agent_offline(
        self, agent_id: str, *, timeout: float = 45.0, interval: float = 0.25
    ) -> dict:
        """Poll the owner's agent list until the tunnel of ``agent_id`` is gone."""
        return self._wait_agent(agent_id, False, timeout, interval)

    def _wait_agent(
        self, agent_id: str, online: bool, timeout: float, interval: float
    ) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                for agent in self.list_agents():
                    if agent.get("agent_id") == agent_id and bool(agent.get("online")) is online:
                        return agent
            except httpx.HTTPError:
                pass
            time.sleep(interval)
        raise TimeoutError(
            f"agent {agent_id} not {'online' if online else 'offline'} after {timeout}s"
        )

    def claim_pairing_code(
        self, code: str, device: MockDevice, *, friendly_name: str | None = None
    ) -> str:
        """Claim the relay nonce of a scanned pairing code; return the agent ID.

        The agent key and the pairing secret of the code never go to the
        relay: ``enrol`` uses them.
        """
        parsed = parse_qr_payload_v2(code)
        if parsed is None or not parsed.nonce:
            raise ValueError("not a pairing code with a relay nonce")
        body = {
            "nonce": parsed.nonce,
            "trust_key_fp": parsed.trust_key_fp,
            "mobile_device_id": device.device_id,
            "mobile_device_name": device.name,
            "platform": device.platform,
        }
        if friendly_name:
            body["friendly_name"] = friendly_name
        resp = self._http.post("/api/pairing/claim", json=body, headers=self._bearer())
        resp.raise_for_status()
        return resp.json()["agent_id"]

    def pair(self, device: MockDevice, code: str, name: str) -> "EnrolledApp":
        """Pair an unpaired agent as a user does, with one scan of its code.

        The device claims the nonce at the relay, then enrols with the agent
        key and the one-time pairing secret that only the code carries.
        """
        agent_id = self.claim_pairing_code(code, device, friendly_name=name)
        self.wait_agent_online(agent_id)
        app = EnrolledApp(self, device, agent_id, self.mint_mobile_token(agent_id, device=device))
        asyncio.run(self.enrol(device, code, agent_id=agent_id, mobile_token=app.token))
        return app

    # The account list of custom agent types at the relay ("Custom-type REST
    # registry"); agents from before "Custom agent types on the agent" use it.

    def create_account_type(self, name: str, command: str) -> dict:
        resp = self._http.post(
            "/api/custom-agent-types",
            json={"name": name, "command": command},
            headers=self._bearer(),
        )
        resp.raise_for_status()
        return resp.json()

    def update_account_type(self, type_id: str, **fields: str) -> dict:
        resp = self._http.patch(
            f"/api/custom-agent-types/{type_id}", json=fields, headers=self._bearer()
        )
        resp.raise_for_status()
        return resp.json()

    def delete_account_type(self, type_id: str) -> None:
        self._http.delete(
            f"/api/custom-agent-types/{type_id}", headers=self._bearer()
        ).raise_for_status()

    def proxy_request(
        self,
        agent_id: str,
        mobile_token: str,
        method: str,
        path: str,
        body: dict | None = None,
    ) -> httpx.Response:
        """Call ``/<path>`` on the agent over the server proxy and return the
        raw response, refusals included (no ``raise_for_status``)."""
        return self._http.request(
            method,
            f"/proxy/{agent_id}/{path.lstrip('/')}",
            json=body,
            headers=self._bearer(mobile_token),
        )

    async def secure_connect(
        self,
        device: MockDevice,
        agent_id: str,
        purpose: str,
        mobile_token: str,
        *,
        session_id: str = "",
        agent_key: bytes | None = None,
        pairing_secret: str | None = None,
        early_messages: tuple[bytes, ...] = (),
        ws_base: str | None = None,
        timeout: float = 15.0,
    ) -> SecureConnection:
        """Open a secure connection for ``purpose`` on the relay route.

        The agent key is the device's pin unless ``agent_key`` gives the key
        of a pairing code. ``ws_base`` sends the connection through something
        other than the relay itself (a man-in-the-middle in a test).

        A ``requests`` connection brings the approval ticket that the device
        holds for the agent. The device deletes the ticket after the open
        result ``ok`` and after ``approval_refused``, and keeps it otherwise.
        """
        key = agent_key if agent_key is not None else device.pinned[agent_id]
        ticket = (
            device.tickets.get(agent_id)
            if purpose == "requests" and pairing_secret is None
            else None
        )
        query = {"token": mobile_token}
        if session_id:
            query["session_id"] = session_id
        url = (
            f"{ws_base or self.ws_base}/relay/ws/secure/{agent_id}/{purpose}"
            f"?{urlencode(query)}"
        )
        try:
            conn = await SecureConnection.open(
                url,
                device=device,
                agent_key=key,
                prologue=build_prologue(_PURPOSES[purpose], agent_id, session_id),
                pairing_secret=pairing_secret,
                approval_ticket=ticket,
                early_messages=early_messages,
                timeout=timeout,
            )
        except SecureOpenRefused as refused:
            if refused.error == "approval_refused":
                device.tickets.pop(agent_id, None)
            raise
        if ticket is not None:
            del device.tickets[agent_id]
        return conn

    async def enrol(
        self,
        device: MockDevice,
        code: str,
        *,
        agent_id: str | None = None,
        mobile_token: str | None = None,
    ) -> str:
        """Enrol ``device`` with the agent of a ``MOBA2`` code; return the agent ID.

        ``agent_id`` is the claim response for a pairing code; an enrolment
        code carries it. The device pins the agent key only after the open
        result of the ``requests`` connection with the pairing secret is ok.
        """
        parsed = parse_qr_payload_v2(code)
        if parsed is None:
            raise ValueError("not a MOBA2 code")
        agent_id = parsed.agent_id or agent_id
        if not agent_id:
            raise ValueError("a pairing code needs the agent ID of its claim")
        agent_key = bytes.fromhex(parsed.agent_key)
        token = mobile_token or self.mint_mobile_token(agent_id, device=device)
        conn = await self.secure_connect(
            device,
            agent_id,
            "requests",
            token,
            agent_key=agent_key,
            pairing_secret=parsed.pairing_secret,
        )
        await conn.close()
        device.pinned[agent_id] = agent_key
        return agent_id

    async def secure_request(
        self,
        device: MockDevice,
        agent_id: str,
        mobile_token: str,
        method: str,
        path: str,
        body: Any = None,
        *,
        query: dict[str, str] | None = None,
        request_id: str | None = None,
    ) -> SecureResponse:
        """One agent API call on a request-channel connection of its own."""
        async with await self.secure_connect(
            device, agent_id, "requests", mobile_token
        ) as conn:
            return await conn.request(
                method, path, body, query=query, request_id=request_id
            )

    async def secure_drive_session(
        self,
        device: MockDevice,
        agent_id: str,
        session_id: str,
        mobile_token: str,
        *,
        frame: bytes | list[bytes],
        expect: bytes,
        io_timeout: float = 15.0,
    ) -> bytes:
        """``drive_session`` over a secure ``session_io`` connection."""
        frames = [frame] if isinstance(frame, bytes) else frame
        async with await self.secure_connect(
            device, agent_id, "session_io", mobile_token, session_id=session_id
        ) as conn:
            await conn.read_replay(io_timeout)
            for each in frames:
                await conn.send(each)
            return await conn.collect_output(expect, io_timeout)

    async def secure_read_json(
        self,
        device: MockDevice,
        agent_id: str,
        purpose: str,
        mobile_token: str,
        *,
        count: int = 1,
        timeout: float = 15.0,
    ) -> list[Any]:
        """The first ``count`` JSON messages of a ``sessions_list`` or ``events``
        connection."""
        async with await self.secure_connect(
            device, agent_id, purpose, mobile_token
        ) as conn:
            return [json.loads(await conn.recv(timeout)) for _ in range(count)]

    # Device approval (PROTOCOL.md, "Secure channel device approval"). The
    # link routes take the account token; the sealed value is made and opened
    # on the devices only, with ``mobaide.secure_channel.device_link``.

    def request_approval(
        self, device: MockDevice, *, caps: tuple[str, ...] = (CAP_TICKET,)
    ) -> ApprovalCode:
        """The new device starts a link and makes the approval code it shows.

        Empty ``caps`` give the ``MOBAD`` code of a client from before
        approval tickets."""
        resp = self._http.post("/api/device-links", headers=self._bearer())
        resp.raise_for_status()
        created = resp.json()
        return ApprovalCode(
            link_id=created["link_id"],
            exp_unix=created["expires_at"],
            device_key=device.key.public_key.hex(),
            link_secret=new_link_secret().hex(),
            device_id=device.device_id,
            platform=device.platform,
            name=device.name,
            caps=caps,
        )

    @staticmethod
    def add_order(code_text: str) -> dict:
        """The body of the add order for a scanned approval code."""
        code = parse_approval_code(code_text)
        if code is None:
            raise ValueError("not an approval code")
        return {
            "device_key": code.device_key,
            "name": code.name,
            "platform": code.platform,
            "device_id": code.device_id,
            "ordered_at": int(time.time()),
        }

    @staticmethod
    def seal_for(code_text: str, approver: MockDevice, orders: dict[str, str]) -> str:
        """The approving device seals its pinned key of each agent in ``orders``
        (agent ID to ``ticket``, ``sent`` or ``queued``) for the device of the
        code. For the order ``ticket`` it makes the approval ticket of that
        agent, and the code must say that its device reads tickets."""
        code = parse_approval_code(code_text)
        if code is None:
            raise ValueError("not an approval code")
        ordered_at = int(time.time())

        def linked_agent(agent_id: str, order: str) -> LinkedAgent:
            agent_key = approver.pinned[agent_id]
            if order != ORDER_TICKET:
                return LinkedAgent(agent_id, agent_key.hex(), order)
            if not code.reads_tickets:
                raise ValueError("the device of this code reads no tickets")
            ticket = make_ticket(
                approver_key=approver.key,
                agent_public_key=agent_key,
                agent_id=agent_id,
                device_key=bytes.fromhex(code.device_key),
                platform=code.platform,
                device_id=code.device_id,
                ordered_at=ordered_at,
            )
            return LinkedAgent(agent_id, agent_key.hex(), order, ticket)

        linked = LinkedAgents(
            approved_by_name=approver.name,
            approved_by_platform=approver.platform,
            agents=tuple(
                linked_agent(agent_id, order) for agent_id, order in orders.items()
            ),
        )
        return seal_linked_agents(
            linked,
            link_secret=bytes.fromhex(code.link_secret),
            link_id=code.link_id,
            device_key=bytes.fromhex(code.device_key),
        )

    def put_sealed(self, link_id: str, sealed: str) -> httpx.Response:
        return self._http.put(
            f"/api/device-links/{link_id}", json={"sealed": sealed}, headers=self._bearer()
        )

    def receive_approval(self, device: MockDevice, code: ApprovalCode) -> LinkedAgents:
        """The new device opens the sealed value, pins each agent key in it and
        stores each approval ticket next to the pin.

        A value that does not open raises ``DeviceLinkError``, and the device
        pins nothing.
        """
        resp = self._http.get(f"/api/device-links/{code.link_id}", headers=self._bearer())
        resp.raise_for_status()
        state = resp.json()
        if state["status"] != "ready":
            raise RuntimeError("the link holds no sealed value yet")
        linked = open_linked_agents(
            state["sealed"],
            link_secret=bytes.fromhex(code.link_secret),
            link_id=code.link_id,
            device_key=device.key.public_key,
        )
        for agent in linked.agents:
            device.pinned[agent.agent_id] = bytes.fromhex(agent.agent_key)
            if agent.ticket is not None:
                device.tickets[agent.agent_id] = agent.ticket
        self._http.delete(f"/api/device-links/{code.link_id}", headers=self._bearer())
        return linked

    def _session_ws_url(self, agent_id: str, session_id: str, mobile_token: str) -> str:
        return (
            f"{self.ws_base}/relay/ws/session/{agent_id}/{session_id}?token={mobile_token}"
        )

    async def drive_session(
        self,
        agent_id: str,
        session_id: str,
        mobile_token: str,
        *,
        frame: bytes | list[bytes],
        expect: bytes,
        attach_timeout: float = 15.0,
        io_timeout: float = 15.0,
    ) -> bytes:
        """Attach to a relayed PTY session, send frames, return output until ``expect`` appears.

        Consumes the binary attach handshake (``s`` -> ``b`` -> ``o*`` -> ``e``), sends
        ``frame`` (e.g. ``FRAME_INPUT + b"hi"``, or a list of frames in order), then
        accumulates ``FRAME_OUTPUT`` payloads until they contain ``expect``. Raises
        ``TimeoutError`` if the handshake or echo does not arrive in time.
        """
        frames = [frame] if isinstance(frame, bytes) else frame
        url = self._session_ws_url(agent_id, session_id, mobile_token)
        async with websockets.connect(
            url, open_timeout=attach_timeout, max_size=8 * 1024 * 1024
        ) as ws:
            await self._await_replay_end(ws, attach_timeout)
            for each in frames:
                await ws.send(each)
            return await self._collect_output(ws, expect, io_timeout)

    async def read_sessions_list(
        self, agent_id: str, mobile_token: str, *, timeout: float = 15.0
    ) -> list[dict]:
        """Open the JSON sessions-list relay channel and return the first snapshot array."""
        url = f"{self.ws_base}/relay/ws/sessions/{agent_id}?token={mobile_token}"
        async with websockets.connect(url, open_timeout=timeout) as ws:

            async def _loop() -> list[dict]:
                while True:
                    msg = await ws.recv()
                    if isinstance(msg, (bytes, bytearray)):
                        msg = msg.decode("utf-8")
                    data = json.loads(msg)
                    if isinstance(data, list):
                        return data

            return await asyncio.wait_for(_loop(), timeout=timeout)

    def user_events_url(self) -> str:
        """The logged-in owner's user-scoped event socket (``/ws/user-events``)."""
        return f"{self.ws_base}/ws/user-events?token={self.access_token}"

    @staticmethod
    async def attention_until(
        ws, session_id: str, *, timeout: float = 15.0
    ) -> list[dict]:
        """Read ``session.attention`` payloads off a user-events socket up to
        and including the first one for ``session_id``; return them all.

        Other event types are skipped. The payloads for other sessions are
        returned too, so a test can assert that a session stayed quiet.
        """
        seen: list[dict] = []

        async def _loop() -> list[dict]:
            while True:
                msg = await ws.recv()
                if isinstance(msg, (bytes, bytearray)):
                    msg = msg.decode("utf-8")
                envelope = json.loads(msg)
                if envelope.get("type") != "session.attention":
                    continue
                payload = envelope.get("payload") or {}
                seen.append(payload)
                if payload.get("session_id") == session_id:
                    return seen

        return await asyncio.wait_for(_loop(), timeout=timeout)

    @staticmethod
    async def _await_replay_end(ws, timeout: float) -> None:
        async def _loop() -> None:
            while True:
                msg = await ws.recv()
                if isinstance(msg, str) or not msg:
                    continue
                if msg[:1] == FRAME_REPLAY_END:
                    return

        await asyncio.wait_for(_loop(), timeout=timeout)

    @staticmethod
    async def _collect_output(ws, expect: bytes, timeout: float) -> bytes:
        buf = bytearray()

        async def _loop() -> bytes:
            while True:
                msg = await ws.recv()
                if isinstance(msg, str) or not msg:
                    continue
                if msg[:1] == FRAME_OUTPUT:
                    buf.extend(msg[1:])
                    if expect in buf:
                        return bytes(buf)

        try:
            return await asyncio.wait_for(_loop(), timeout=timeout)
        except TimeoutError:
            raise TimeoutError(
                f"{expect!r} not in the output after {timeout}s; it ends with "
                f"{bytes(buf[-800:])!r}"
            ) from None


@dataclass
class EnrolledApp:
    """The app on a device that is enrolled with one agent.

    Every call goes over the secure channel, as in a current app that pinned
    the key of the computer. Each call opens a connection of its own.
    """

    client: MockMobileClient
    device: MockDevice
    agent_id: str
    token: str

    async def request(self, method: str, path: str, body: Any = None) -> SecureResponse:
        """One agent API call. ``path`` starts with ``/api/`` and may hold a query."""
        target = urlsplit(path)
        return await self.client.secure_request(
            self.device,
            self.agent_id,
            self.token,
            method,
            target.path,
            body,
            query=dict(parse_qsl(target.query)) or None,
        )

    def call(self, method: str, path: str, body: Any = None) -> SecureResponse:
        """``request`` for a test that runs no event loop."""
        return asyncio.run(self.request(method, path, body))

    async def create_session(self, body: dict | None = None) -> str:
        """Create a session; return its ID. Without a body it is a SHELL
        session, which resolves no CLI binary."""
        created = await self.request("POST", "/api/sessions", body or {})
        assert created.status == 201, created
        return created.body["session_id"]

    async def attach(self, session_id: str) -> SecureConnection:
        """Open the I/O of a session; the replay is not read yet."""
        return await self.client.secure_connect(
            self.device, self.agent_id, "session_io", self.token, session_id=session_id
        )

    async def drive_session(
        self,
        session_id: str,
        *,
        frame: bytes | list[bytes],
        expect: bytes,
        io_timeout: float = 15.0,
    ) -> bytes:
        """Attach, send, and return the output up to and including ``expect``."""
        return await self.client.secure_drive_session(
            self.device,
            self.agent_id,
            session_id,
            self.token,
            frame=frame,
            expect=expect,
            io_timeout=io_timeout,
        )

    async def events(self) -> SecureConnection:
        """Open the event stream of the agent. Only it carries an alert in
        full: the account socket of the relay gets the session ID and the
        reason (PROTOCOL.md, "Secure channel alerts")."""
        return await self.client.secure_connect(
            self.device, self.agent_id, "events", self.token
        )

    async def full_alert(
        self, events: SecureConnection, session_id: str, reason: str, *, timeout: float = 15.0
    ) -> dict:
        """The session row of the next ``reason`` alert of ``session_id``."""

        async def _loop() -> dict:
            while True:
                event = json.loads(await events.recv(timeout))
                if event.get("type") != "session.attention":
                    continue
                session = event["payload"]["session"]
                if (session["session_id"], session["attention"]) == (session_id, reason):
                    return session

        return await asyncio.wait_for(_loop(), timeout)

    async def sessions_list(self) -> list[dict]:
        """The first snapshot of the live session list."""
        (sessions,) = await self.client.secure_read_json(
            self.device, self.agent_id, "sessions_list", self.token
        )
        return sessions
