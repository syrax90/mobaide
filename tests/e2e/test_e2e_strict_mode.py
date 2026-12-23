"""End-to-end tests of strict mode (PROTOCOL.md, proto-v8: "Secure channel
strict mode", and ``strict_mode`` in "Secure channel device management").

The agent of this module runs behind a ``TunnelTap``: its tunnel passes
through the tap to the real relay. The tap keeps what the agent sends, and
it can send the agent messages of its own, as a relay that an attacker
controls can. Sessions are SHELL sessions on the agent's fake PTY, which
echoes its input.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time
import uuid

import pytest
import websockets

from hostile_relay import INJECTED
from mobaide.relay.envelope import CH_EVENTS, CH_SESSION_IO, CH_SESSIONS_LIST
from mobaide.secure_channel.device_link import encode_approval_code
from mock_mobile_client import FRAME_INPUT, MockDevice, SecureOpenRefused

pytestmark = pytest.mark.timeout(180)

SECURE_CHANNEL_REQUIRED = "secure_channel_required"
REFUSED_AS_NOT_SECURE = 4026
DEVICE_NOT_ENROLLED = 4022
DEVICES = "/api/secure/devices"
SETTINGS = "/api/secure/settings"
_PLAINTEXT_STREAMS = (CH_SESSION_IO, CH_SESSIONS_LIST, CH_EVENTS)
_PLAINTEXT_ROUTES = (
    "session/{agent_id}/{session_id}",
    "sessions/{agent_id}",
    "events/{agent_id}",
    "autoscan/{agent_id}",
)


def _injected(kind: str) -> str:
    return f"{INJECTED}{kind}-{uuid.uuid4().hex[:12]}"


def _unique(prefix: str) -> bytes:
    return f"{prefix}-{uuid.uuid4().hex[:8]}".encode()


def _leaked(tap, since: int) -> list[tuple[int, str]]:
    """The plaintext session output, session list and event frames that the
    agent sent since ``since``."""
    return [
        (frame.channel, frame.session_id)
        for frame in tap.from_agent(since)
        if frame.channel in _PLAINTEXT_STREAMS
    ]


async def _tap_proxy(tap, method: str, path: str, body=None) -> dict:
    """A plaintext proxy request that the tap sends by itself; the agent's
    answer. Once it is back, the agent has read every earlier message of the
    tap: one reader takes the tunnel's messages in order."""
    request_id = _injected("proxy")
    message = {"type": "proxy_request", "request_id": request_id, "method": method, "path": path}
    if body is not None:
        message["body"] = body
    await tap.asend_control(message)
    return await tap.await_control(type="proxy_response", request_id=request_id)


def _plaintext_url(client, route: str, agent_id: str, session_id: str, token: str) -> str:
    path = route.format(agent_id=agent_id, session_id=session_id)
    return f"{client.ws_base}/relay/ws/{path}?token={token}"


async def _end_of(ws, timeout: float = 15.0) -> tuple[int, str]:
    """Read a plaintext connection until it closes; its close code and reason."""
    try:
        while True:
            await asyncio.wait_for(ws.recv(), timeout)
    except websockets.ConnectionClosed as closed:
        if closed.rcvd is None:
            return 1006, ""
        return closed.rcvd.code, closed.rcvd.reason


async def _plaintext_ends(client, agent_id: str, session_id: str, token: str) -> list:
    ends = []
    for route in _PLAINTEXT_ROUTES:
        url = _plaintext_url(client, route, agent_id, session_id, token)
        async with websockets.connect(url, open_timeout=15) as ws:
            ends.append(await _end_of(ws))
    return ends


async def _event(conn, event_type: str, timeout: float = 15.0, **payload) -> dict:
    """The next event of ``event_type`` on a secure events connection whose
    payload has the given values. The agent shares its device watch between
    connections, so a change from an earlier test can still arrive first."""

    async def _loop() -> dict:
        while True:
            event = json.loads(await conn.recv(timeout))
            if event.get("type") != event_type:
                continue
            body = event.get("payload") or {}
            if all(body.get(key) == value for key, value in payload.items()):
                return event

    return await asyncio.wait_for(_loop(), timeout)


def _create_session(client, device, agent_id: str, token: str) -> str:
    created = asyncio.run(
        client.secure_request(device, agent_id, token, "POST", "/api/sessions", {})
    )
    assert created.status == 201, created
    return created.body["session_id"]


def _delete_session(client, device, agent_id: str, token: str, session_id: str) -> None:
    asyncio.run(
        client.secure_request(device, agent_id, token, "DELETE", f"/api/sessions/{session_id}")
    )


def test_a_new_install_is_strict_and_the_first_scan_connects_the_device(e2e_stack):
    """No test sets a mode on the agent of the stack: it starts as an install
    leaves it, and one pairing code paired it."""
    client, agent_id = e2e_stack.client, e2e_stack.agent_id
    stored = json.loads(
        (e2e_stack.agent_prefix / "secure_channel" / "settings.json").read_text(encoding="utf-8")
    )
    device_token = client.mint_mobile_token(agent_id)

    version = e2e_stack.app.call("GET", "/api/version")
    listed = e2e_stack.app.call("GET", DEVICES).body
    plaintext = client.proxy_request(agent_id, device_token, "GET", "/api/version")

    assert stored["mode"] == "strict"
    assert version.status == 200
    assert listed["strict_mode"] is True
    assert e2e_stack.device.key.public_key.hex() in {d["device_key"] for d in listed["devices"]}
    assert (plaintext.status_code, plaintext.json()) == (403, {"detail": SECURE_CHANNEL_REQUIRED})


def test_a_strict_agent_refuses_what_a_relay_sends_by_itself(e2e_stack, tapped_agent):
    """The tap is the relay of this test: it sends the agent the messages of
    the plaintext paths and hosts the secure connections itself. No hint of
    the real relay helps the agent."""
    client, tap, device = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id, token = tapped_agent.agent_id, tapped_agent.token
    stranger = MockDevice(name="e2e-strict-stranger")
    # An agent public key is no secret.
    stranger.pinned[agent_id] = device.pinned[agent_id]
    custom_cli = f"custom_{secrets.token_hex(6)}"
    relay_launch = {"resolved_command": "echo from-the-relay", "resolved_name": "relay-type"}
    relay_input, device_input = _unique("RELAY-INPUT"), _unique("DEVICE-INPUT")

    async def compatible_baseline(session_id: str) -> int:
        # In compatible mode an attach brings the session's frames back to
        # the tap: the assertions in strict mode below can see a leak.
        since = tap.mark()
        await tap.asend_control({"type": "mobile_session_attach", "session_id": session_id})
        await asyncio.to_thread(
            tap.wait_for,
            lambda f: f.channel == CH_SESSION_IO and f.session_id == session_id,
            since=since,
        )
        return (await _tap_proxy(tap, "GET", "/api/version"))["status"]

    async def relay_messages(session_id: str) -> dict:
        answers = {
            "proxy": await _tap_proxy(tap, "POST", "/api/sessions", {}),
            "proxy_custom": await _tap_proxy(
                tap, "POST", "/api/sessions", {"cli": custom_cli, **relay_launch}
            ),
        }
        # Messages of agents before version 9. The agent knows them no more.
        await tap.asend_control(
            {"type": "create_session", "session_id": _injected("create"), "cli": custom_cli,
             **relay_launch}
        )
        await tap.asend_control({"type": "stop_session", "session_id": session_id})
        subscription_id = _injected("autoscan")
        await tap.asend_control({"type": "open_autoscan", "subscription_id": subscription_id})
        answers["autoscan"] = await tap.await_control(
            type="close_autoscan", subscription_id=subscription_id
        )
        # Ask for every plaintext stream, and feed the session.
        await tap.asend_control(
            {"type": "plaintext_streams", "events": 1, "sessions_list": 1, "sessions": {session_id: 1}}
        )
        await tap.asend_control({"type": "mobile_session_attach", "session_id": session_id})
        await tap.asend_control({"type": "request_events_snapshot"})
        await tap.asend(CH_SESSION_IO, session_id, FRAME_INPUT + relay_input)
        answers["after"] = await _tap_proxy(tap, "GET", "/api/version")
        return answers

    async def enrolled_device(session_id: str):
        # Activity that a plaintext listener would get a copy of.
        async with await tap.secure_connect(device, agent_id, "requests") as requests:
            made = await requests.request("POST", "/api/sessions", {})
            async with await tap.secure_connect(
                device, agent_id, "session_io", session_id=session_id
            ) as io:
                written = await io.read_replay()
                await io.send(FRAME_INPUT + device_input)
                written += await io.collect_output(device_input)
            listed = await requests.request("GET", "/api/sessions")
            await requests.request("DELETE", f"/api/sessions/{made.body['session_id']}")
        with pytest.raises(SecureOpenRefused) as refused:
            await tap.secure_connect(stranger, agent_id, "requests")
        return made, written, listed, refused.value

    session_id = _create_session(client, device, agent_id, token)
    try:
        before = asyncio.run(
            client.secure_request(device, agent_id, token, "GET", "/api/sessions")
        ).body
        baseline = asyncio.run(compatible_baseline(session_id))
        with tapped_agent.strict():
            since = tap.mark()
            answers = asyncio.run(relay_messages(session_id))
            made, written, listed, refused = asyncio.run(enrolled_device(session_id))
            leaked = _leaked(tap, since)
    finally:
        _delete_session(client, device, agent_id, token, session_id)

    assert baseline == 200
    for name in ("proxy", "proxy_custom", "after"):
        assert (answers[name]["status"], answers[name]["body"]) == (
            403,
            {"detail": SECURE_CHANNEL_REQUIRED},
        ), name
    assert answers["autoscan"]["reason"] == SECURE_CHANNEL_REQUIRED
    # The secure path still runs, and nothing else ran.
    assert made.status == 201
    sessions = {s["session_id"]: s for s in listed.body}
    assert set(sessions) - {made.body["session_id"]} == {s["session_id"] for s in before}
    assert sessions[session_id]["state"] == "running"
    assert device_input in written
    assert relay_input not in written
    assert (refused.error, refused.close_code) == ("device_not_enrolled", DEVICE_NOT_ENROLLED)
    assert leaked == []


def test_a_strict_agent_refuses_an_old_app_and_a_device_that_is_not_enrolled(
    e2e_stack, tapped_agent
):
    """The strict rows of the version matrix, through the real relay. The
    close code, the proxy answer and the open result are what a client reads
    to show its approval flow."""
    client, tap, device = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id = tapped_agent.agent_id
    # An app from before the secure channel has no device key.
    old_app_token = client.mint_mobile_token(agent_id)
    new_app = MockDevice(name="e2e-new-app-not-enrolled")
    new_app.pinned[agent_id] = device.pinned[agent_id]
    new_app_token = client.mint_mobile_token(agent_id, device=new_app)
    session_id = _create_session(client, device, agent_id, tapped_agent.token)
    try:
        with tapped_agent.strict():
            ends = {
                who: asyncio.run(_plaintext_ends(client, agent_id, session_id, token))
                for who, token in (("old app", old_app_token), ("new app", new_app_token))
            }
            since = tap.mark()
            proxied = [
                client.proxy_request(agent_id, token, "GET", "/api/sessions")
                for token in (old_app_token, new_app_token)
            ]
            forwarded = tap.controls(since, type="proxy_response")
            with pytest.raises(SecureOpenRefused) as refused:
                asyncio.run(client.secure_connect(new_app, agent_id, "requests", new_app_token))
    finally:
        _delete_session(client, device, agent_id, tapped_agent.token, session_id)

    for who, codes in ends.items():
        assert codes == [(REFUSED_AS_NOT_SECURE, SECURE_CHANNEL_REQUIRED)] * len(
            _PLAINTEXT_ROUTES
        ), who
    assert [(r.status_code, r.json()) for r in proxied] == [
        (403, {"detail": SECURE_CHANNEL_REQUIRED})
    ] * 2
    # The relay answered by itself: no request reached the agent.
    assert forwarded == []
    assert (refused.value.error, refused.value.close_code) == (
        "device_not_enrolled",
        DEVICE_NOT_ENROLLED,
    )


def test_an_enrolled_device_keeps_the_features_of_a_strict_agent(
    e2e_stack, tapped_agent, tmp_path
):
    client, tap, device = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id, token = tapped_agent.agent_id, tapped_agent.token
    workspace = f"strict-ws-{uuid.uuid4().hex[:8]}"
    type_name = f"strict-type-{uuid.uuid4().hex[:6]}"
    marker = _unique("STRICT-IO")

    async def scenario() -> dict:
        got: dict = {}
        async with await client.secure_connect(device, agent_id, "requests", token) as requests:
            got["version"] = await requests.request("GET", "/api/version")
            got["workspace"] = await requests.request(
                "POST", "/api/projects", {"name": workspace, "path": str(tmp_path)}
            )
            got["workspaces"] = await requests.request("GET", "/api/projects")
            got["type"] = await requests.request(
                "POST", "/api/custom-agent-types", {"name": type_name, "command": "echo strict-type"}
            )
            type_id = got["type"].body["id"]
            got["renamed"] = await requests.request(
                "PATCH", f"/api/custom-agent-types/{type_id}", {"name": f"{type_name}-2"}
            )
            got["custom"] = await requests.request(
                "POST", "/api/sessions", {"cli": f"custom_{type_id}", "project_name": workspace}
            )
            got["shell"] = await requests.request("POST", "/api/sessions", {})
            shell_id = got["shell"].body["session_id"]
            (got["sessions"],) = await client.secure_read_json(
                device, agent_id, "sessions_list", token
            )
            async with await client.secure_connect(device, agent_id, "events", token) as events:
                got["types_event"] = await _event(events, "custom_agent_types.changed")
            got["echo"] = await client.secure_drive_session(
                device, agent_id, shell_id, token, frame=FRAME_INPUT + marker, expect=marker
            )
            async with await client.secure_connect(device, agent_id, "autoscan", token) as autoscan:
                got["autoscan"] = json.loads(await autoscan.recv())
            for created in (got["custom"], got["shell"]):
                await requests.request("DELETE", f"/api/sessions/{created.body['session_id']}")
            got["type_deleted"] = await requests.request(
                "DELETE", f"/api/custom-agent-types/{type_id}"
            )
            got["workspace_deleted"] = await requests.request(
                "DELETE", f"/api/projects/{workspace}"
            )
        return got

    with tapped_agent.strict():
        since = tap.mark()
        got = asyncio.run(scenario())
        leaked = _leaked(tap, since)

    type_id = got["type"].body["id"]
    custom = got["custom"].body
    assert got["version"].status == 200
    assert got["version"].body["capabilities"]["custom_agent_types"] == {"local": True}
    assert got["workspace"].status == 201
    assert workspace in {w["name"] for w in got["workspaces"].body}
    assert (got["type"].status, got["renamed"].status) == (201, 200)
    assert got["custom"].status == 201
    assert (custom["kind"], custom["kind_label"], custom["project_name"]) == (
        f"custom_{type_id}",
        f"{type_name}-2",
        workspace,
    )
    assert custom["command"][-1] == "echo strict-type"
    assert {custom["session_id"], got["shell"].body["session_id"]} <= {
        s["session_id"] for s in got["sessions"]
    }
    assert type_id in {t["id"] for t in got["types_event"]["payload"]["types"]}
    assert marker in got["echo"]
    assert got["autoscan"]["type"] == "snapshot"
    assert (got["type_deleted"].status, got["workspace_deleted"].status) == (204, 204)
    assert leaked == []


def test_the_mode_command_at_the_computer_reaches_the_running_agent_and_the_relay(
    e2e_stack, tapped_agent
):
    client, tap, device = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id, token, prefix = tapped_agent.agent_id, tapped_agent.token, tapped_agent.agent.prefix
    old_app_url = _plaintext_url(
        client, "events/{agent_id}", agent_id, "", client.mint_mobile_token(agent_id)
    )

    async def mode(choice: str) -> tuple[dict, float]:
        since = tap.mark()
        extra = ["--keep-browsers"] if choice == "strict" else []
        result = await asyncio.to_thread(
            e2e_stack.agent_cli, prefix, "mode", choice, "--yes", *extra
        )
        assert result.returncode == 0, result.stderr
        done = time.monotonic()
        notice = await tap.await_control(
            since=since, type="secure_mode", strict=choice == "strict", timeout=10
        )
        return notice, time.monotonic() - done

    async def scenario() -> dict:
        got: dict = {}
        # A device keeps its connections; these are open before the change.
        async with (
            await client.secure_connect(device, agent_id, "events", token) as events,
            await client.secure_connect(device, agent_id, "requests", token) as requests,
        ):
            async with websockets.connect(old_app_url, open_timeout=15) as old_app:
                await asyncio.wait_for(old_app.recv(), 15)
                got["on"] = await mode("strict")
                got["old_app_end"] = await _end_of(old_app)
            got["on_event"] = await _event(events, "secure_devices.changed", strict_mode=True)
            got["on_listed"] = await requests.request("GET", DEVICES)
            got["off"] = await mode("compatible")
            got["off_event"] = await _event(events, "secure_devices.changed", strict_mode=False)
            async with websockets.connect(old_app_url, open_timeout=15) as old_app:
                got["old_app_again"] = await asyncio.wait_for(old_app.recv(), 15)
        return got

    try:
        got = asyncio.run(scenario())
    finally:
        tapped_agent.set_mode("compatible")

    assert got["on"][0] == {"type": "secure_mode", "strict": True}
    assert got["old_app_end"] == (REFUSED_AS_NOT_SECURE, SECURE_CHANNEL_REQUIRED)
    assert got["on_event"]["payload"]["strict_mode"] is True
    assert got["on_listed"].status == 200
    assert got["on_listed"].body["strict_mode"] is True
    assert got["off"][0] == {"type": "secure_mode", "strict": False}
    assert got["off_event"]["payload"]["strict_mode"] is False
    assert got["old_app_again"]
    # The agent reads the mode every 2 seconds while its tunnel is up.
    assert max(got["on"][1], got["off"][1]) < 5


def test_an_order_turns_strict_mode_on_at_once_and_no_order_turns_it_off(
    e2e_stack, tapped_agent
):
    client, tap, phone = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id, phone_token = tapped_agent.agent_id, tapped_agent.token
    browser = MockDevice(name="e2e-strict-browser", platform="web")
    browser_token = client.mint_mobile_token(agent_id, device=browser)
    asyncio.run(
        client.enrol(
            browser,
            e2e_stack.enrolment_code(tapped_agent.agent.prefix),
            mobile_token=browser_token,
        )
    )
    old_app_token = client.mint_mobile_token(agent_id)

    def old_app_request():
        return client.proxy_request(agent_id, old_app_token, "GET", "/api/sessions")

    async def scenario() -> dict:
        got: dict = {}
        async with (
            await client.secure_connect(phone, agent_id, "requests", phone_token) as phone_conn,
            await client.secure_connect(browser, agent_id, "requests", browser_token) as browser_conn,
        ):
            since = tap.mark()
            got["on"] = await phone_conn.request("PUT", SETTINGS, {"strict_mode": True})
            got["right_after"] = await asyncio.to_thread(old_app_request)
            got["on_notice"] = await tap.await_control(since=since, type="secure_mode", timeout=5)
            got["browser_off"] = await browser_conn.request("PUT", SETTINGS, {"strict_mode": False})
            got["phone_off"] = await phone_conn.request("PUT", SETTINGS, {"strict_mode": False})
            got["still"] = await phone_conn.request("GET", DEVICES)
            got["still_refused"] = await asyncio.to_thread(old_app_request)
            await asyncio.to_thread(tapped_agent.set_mode, "compatible")
            got["browser_on"] = await browser_conn.request("PUT", SETTINGS, {"strict_mode": True})
        return got

    try:
        got = asyncio.run(scenario())
        strict_after_browser = tapped_agent.is_strict()
    finally:
        tapped_agent.set_mode("compatible")

    assert (got["on"].status, got["on"].body) == (
        200,
        {"refuse_browsers": False, "strict_mode": True},
    )
    assert (got["right_after"].status_code, got["right_after"].json()) == (
        403,
        {"detail": SECURE_CHANNEL_REQUIRED},
    )
    assert got["on_notice"] == {"type": "secure_mode", "strict": True}
    assert (got["browser_off"].status, got["browser_off"].body) == (
        403,
        {"detail": "browsers_cannot_weaken"},
    )
    assert (got["phone_off"].status, got["phone_off"].body) == (
        403,
        {"detail": "strict_mode_off_only_at_computer"},
    )
    assert got["still"].body["strict_mode"] is True
    assert got["still_refused"].status_code == 403
    # A browser can make the mode stricter.
    assert (got["browser_on"].status, got["browser_on"].body["strict_mode"]) == (200, True)
    assert strict_after_browser is True


def test_a_strict_agent_takes_a_new_device_by_the_code_at_the_computer_and_by_an_approval(
    e2e_stack, tapped_agent
):
    """The two ways in that a device that is not enrolled shows. When one of
    them fails in strict mode, the user is locked out of the computer."""
    client, owner = e2e_stack.client, tapped_agent.device
    agent_id, owner_token = tapped_agent.agent_id, tapped_agent.token
    scanned = MockDevice(name="e2e-strict-scanned", platform="android")
    scanned_token = client.mint_mobile_token(agent_id, device=scanned)
    approved = MockDevice(name="e2e-strict-approved", platform="ios")
    approved_token = client.mint_mobile_token(agent_id, device=approved)

    async def scenario() -> dict:
        got: dict = {}
        await client.enrol(
            scanned,
            e2e_stack.enrolment_code(tapped_agent.agent.prefix),
            mobile_token=scanned_token,
        )
        got["scanned"] = await client.secure_request(
            scanned, agent_id, scanned_token, "GET", "/api/sessions"
        )
        code = client.request_approval(approved)
        code_text = encode_approval_code(code)
        got["order"] = await client.secure_request(
            owner, agent_id, owner_token, "POST", DEVICES, client.add_order(code_text)
        )
        sealed = client.seal_for(code_text, owner, {agent_id: "sent"})
        got["sealed"] = client.put_sealed(code.link_id, sealed).status_code
        client.receive_approval(approved, code)
        got["approved"] = await client.secure_request(
            approved, agent_id, approved_token, "GET", "/api/sessions"
        )
        return got

    with tapped_agent.strict():
        got = asyncio.run(scenario())

    assert got["scanned"].status == 200
    assert (got["order"].status, got["sealed"]) == (201, 204)
    assert approved.pinned[agent_id] == owner.pinned[agent_id]
    assert got["approved"].status == 200
