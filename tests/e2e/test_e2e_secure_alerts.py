"""End-to-end tests of alerts (PROTOCOL.md, proto-v8: "Secure channel alerts").

The full alert (the ``session.attention`` event with the session row) reaches
a device only inside its secure events connection. The agent also sends the
relay a wake notice. In strict mode that notice holds no content; in
compatible mode it still holds the plaintext copy for older apps. The relay
builds the push text from the reason only, and it logs none of the content.

The agent of this module runs behind a ``TunnelTap``, so the test reads the
wake notice exactly as the agent sent it. A SHELL session on the fake PTY
echoes its input: a program-status report sent as input comes back as the
session's output, where a CLI would write it.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
import websockets

from central_server.push.content import wake_notice_content
from mock_mobile_client import FRAME_INPUT, MockMobileClient

pytestmark = pytest.mark.timeout(180)

BLOCKED = b"\x1b]7501;state=blocked:kind=permission:app=codex\x07"
WAKE_NOTICE_FIELDS = {"session_id", "reason"}
PLAINTEXT_COPY_FIELDS = {"title", "project_name", "exit_reason", "kind", "kind_label"}


async def _event(conn, match, timeout: float = 15.0) -> dict:
    """The next event on a secure events connection that matches."""

    async def _loop() -> dict:
        while True:
            event = json.loads(await conn.recv(timeout))
            if match(event):
                return event

    return await asyncio.wait_for(_loop(), timeout)


def _is_wake_notice(session_id: str):
    def match(frame) -> bool:
        ctrl = frame.control() or {}
        return (
            ctrl.get("type") == "user_event"
            and ctrl.get("kind") == "session.attention"
            and (ctrl.get("payload") or {}).get("session_id") == session_id
        )

    return match


@pytest.mark.parametrize("mode", ["compatible", "strict"])
def test_an_alert_carries_its_content_only_inside_the_secure_channel(
    e2e_stack, tapped_agent, tmp_path, mode
):
    client, tap, device = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id, token = tapped_agent.agent_id, tapped_agent.token
    title = f"AlertTitle{uuid.uuid4().hex[:10]}"
    workspace = f"alertws{uuid.uuid4().hex[:10]}"
    log_start = e2e_stack.server_log.stat().st_size

    async def scenario() -> dict:
        got: dict = {}
        async with await client.secure_connect(device, agent_id, "requests", token) as requests:
            await requests.request("POST", "/api/projects", {"name": workspace, "path": str(tmp_path)})
            created = await requests.request("POST", "/api/sessions", {"project_name": workspace})
            session_id = created.body["session_id"]
            got["session_id"] = session_id
            try:
                async with (
                    await client.secure_connect(device, agent_id, "events", token) as events,
                    await client.secure_connect(
                        device, agent_id, "session_io", token, session_id=session_id
                    ) as io,
                    websockets.connect(client.user_events_url(), open_timeout=15) as account,
                ):
                    await io.read_replay()
                    await io.send(FRAME_INPUT + b"\x1b]0;" + title.encode() + b"\x07")
                    await _event(events, lambda e: title in json.dumps(e))
                    if mode == "strict":
                        await asyncio.to_thread(tapped_agent.set_mode, "strict")
                    since = tap.mark()
                    # The last input: any input clears the attention.
                    await io.send(FRAME_INPUT + BLOCKED)
                    got["account"] = (
                        await MockMobileClient.attention_until(account, session_id)
                    )[-1]
                    got["full"] = await _event(
                        events,
                        lambda e: e.get("type") == "session.attention"
                        and e["payload"]["session"]["session_id"] == session_id,
                    )
                    notice = await asyncio.to_thread(
                        tap.wait_for, _is_wake_notice(session_id), since=since
                    )
                    got["notice"] = notice.control()["payload"]
            finally:
                await requests.request("DELETE", f"/api/sessions/{session_id}")
                await requests.request("DELETE", f"/api/projects/{workspace}")
        return got

    try:
        got = asyncio.run(scenario())
    finally:
        tapped_agent.set_mode("compatible")
    relay_log = e2e_stack.server_log.read_bytes()[log_start:].decode("utf-8", "replace")

    notice, account, full = got["notice"], got["account"], got["full"]["payload"]["session"]
    # The device reads the whole alert inside its secure events connection.
    assert (full["title"], full["project_name"], full["attention"]) == (
        title,
        workspace,
        "awaiting_permission",
    )
    assert notice["reason"] == "awaiting_permission"
    if mode == "strict":
        # A shell alert has no request that a notification can answer.
        assert set(notice) == WAKE_NOTICE_FIELDS
        assert set(account) == WAKE_NOTICE_FIELDS | {"agent_id"}
    else:
        assert (notice["title"], notice["project_name"], notice["kind"]) == (
            title,
            workspace,
            "shell",
        )
        assert (account["title"], account["project_name"]) == (title, workspace)
    # The relay builds the push from the reason alone, whatever the payload holds.
    push = wake_notice_content(
        account["reason"],
        account.get("request_tool_kind") if account.get("request_id") else None,
    )
    assert push == ("Permission needed", "A session is waiting for your approval")
    # The window holds this test's lines: the relay logs each secure
    # connection's route, with its session ID.
    assert got["session_id"] in relay_log
    for secret in (title, workspace):
        assert secret not in relay_log
