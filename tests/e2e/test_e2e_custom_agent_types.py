"""End-to-end tests of the custom agent types that the agent keeps
(PROTOCOL.md, proto-v8: "Custom agent types on the agent").

The agent finds the launch command of a ``custom_<id>`` session in its own
list, so a type starts on the request channel and the relay cannot change
the command of a type that the computer has. The agent of this module runs
behind a ``TunnelTap``, which stands for a relay that sends its own requests.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import uuid

import pytest

from hostile_relay import INJECTED

pytestmark = pytest.mark.timeout(180)

TYPES = "/api/custom-agent-types"
NOT_FOUND = {"detail": "Custom agent type not found"}
CHANGED = "custom_agent_types.changed"


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6]}"


async def _event(conn, event_type: str, match=lambda _event: True, timeout: float = 15.0) -> dict:
    """The next event of ``event_type`` on a secure events connection that matches."""

    async def _loop() -> dict:
        while True:
            event = json.loads(await conn.recv(timeout))
            if event.get("type") == event_type and match(event):
                return event

    return await asyncio.wait_for(_loop(), timeout)


def _type_ids(event: dict) -> set[str]:
    return {t["id"] for t in event["payload"]["types"]}


async def _tap_proxy(tap, method: str, path: str, body=None) -> dict:
    """A plaintext proxy request that the tap sends by itself; the agent's answer."""
    request_id = f"{INJECTED}proxy-{uuid.uuid4().hex[:12]}"
    message = {"type": "proxy_request", "request_id": request_id, "method": method, "path": path}
    if body is not None:
        message["body"] = body
    await tap.asend_control(message)
    return await tap.await_control(type="proxy_response", request_id=request_id)


def test_a_type_of_the_agent_starts_on_the_request_channel_with_its_own_command(
    e2e_stack, tapped_agent
):
    client, device = e2e_stack.client, tapped_agent.device
    agent_id, token = tapped_agent.agent_id, tapped_agent.token
    name = _name("agent-type")

    async def scenario() -> dict:
        got: dict = {}
        async with (
            await client.secure_connect(device, agent_id, "events", token) as events,
            await client.secure_connect(device, agent_id, "requests", token) as requests,
        ):
            got["created"] = await requests.request(
                "POST", TYPES, {"name": name, "command": "echo agent-command"}
            )
            cli = f"custom_{got['created'].body['id']}"
            got["changed"] = await _event(
                events, CHANGED, lambda e: got["created"].body["id"] in _type_ids(e)
            )
            # A device cannot name a launch command: the request channel
            # removes these fields, and the agent's list decides.
            got["session"] = await requests.request(
                "POST",
                "/api/sessions",
                {"cli": cli, "resolved_command": "echo from-the-device", "resolved_name": "from-the-device"},
            )
            got["patched"] = await requests.request(
                "PATCH", f"{TYPES}/{cli.removeprefix('custom_')}", {"command": "echo agent-command-2"}
            )
            got["after_patch"] = await requests.request("POST", "/api/sessions", {"cli": cli})
            got["listed"] = await requests.request("GET", TYPES)
            got["deleted"] = await requests.request("DELETE", f"{TYPES}/{cli.removeprefix('custom_')}")
            got["gone"] = await requests.request("POST", "/api/sessions", {"cli": cli})
            for made in (got["session"], got["after_patch"]):
                await requests.request("DELETE", f"/api/sessions/{made.body['session_id']}")
        return got

    got = asyncio.run(scenario())

    created, session = got["created"].body, got["session"].body
    assert got["created"].status == 201
    assert re.fullmatch(r"[0-9a-f]{12}", created["id"])
    assert (created["name"], created["command"]) == (name, "echo agent-command")
    assert {"created_at", "updated_at"} <= set(created)
    assert {t["id"]: t for t in got["changed"]["payload"]["types"]}[created["id"]] == created
    assert got["changed"]["payload"]["import_done"] == got["listed"].body["import_done"]
    assert got["session"].status == 201
    assert (session["kind"], session["kind_label"]) == (f"custom_{created['id']}", name)
    assert session["command"][-1] == "echo agent-command"
    assert "from-the-device" not in json.dumps(session)
    assert got["patched"].status == 200
    assert got["after_patch"].body["command"][-1] == "echo agent-command-2"
    assert got["deleted"].status == 204
    assert (got["gone"].status, got["gone"].body) == (404, NOT_FOUND)
    assert tapped_agent.tap.auth_capabilities()["custom_agent_types"] is True


def test_a_relay_command_cannot_replace_the_command_of_a_type_that_the_agent_has(
    e2e_stack, tapped_agent
):
    """Compatible mode, on the plaintext proxy path: the tap adds a
    ``resolved_command`` of its own, as the relay does for its account list."""
    client, tap, device = e2e_stack.client, tapped_agent.tap, tapped_agent.device
    agent_id, token = tapped_agent.agent_id, tapped_agent.token
    name = _name("kept-type")
    relay_launch = {"resolved_command": "echo from-the-relay", "resolved_name": "relay-name"}
    unknown_cli = f"custom_{secrets.token_hex(6)}"
    old_app_token = client.mint_mobile_token(agent_id)

    async def scenario() -> dict:
        got: dict = {}
        async with await client.secure_connect(device, agent_id, "requests", token) as requests:
            created = await requests.request("POST", TYPES, {"name": name, "command": "echo kept-command"})
            cli = f"custom_{created.body['id']}"
            got["hostile"] = await _tap_proxy(tap, "POST", "/api/sessions", {"cli": cli, **relay_launch})
            # The real relay has no such type in the account list, so it
            # forwards the create without a command and the agent answers.
            got["relay"] = await asyncio.to_thread(
                client.proxy_request, agent_id, old_app_token, "POST", "/api/sessions", {"cli": cli}
            )
            # A type that the agent does not have still starts with the
            # relay's command on a plaintext path in compatible mode, for apps
            # from before this step.
            got["not_on_agent"] = await _tap_proxy(
                tap, "POST", "/api/sessions", {"cli": unknown_cli, **relay_launch}
            )
            got["no_command"] = await _tap_proxy(tap, "POST", "/api/sessions", {"cli": unknown_cli})
            for key in ("hostile", "not_on_agent"):
                await requests.request("DELETE", f"/api/sessions/{got[key]['body']['session_id']}")
            await requests.request("DELETE", f"/api/sessions/{got['relay'].json()['session_id']}")
            await requests.request("DELETE", f"{TYPES}/{created.body['id']}")
        with tapped_agent.strict():
            got["not_on_agent_strict"] = await _tap_proxy(
                tap, "POST", "/api/sessions", {"cli": unknown_cli, **relay_launch}
            )
        return got

    got = asyncio.run(scenario())

    hostile, relay = got["hostile"], got["relay"]
    assert hostile["status"] == 201
    assert (hostile["body"]["command"][-1], hostile["body"]["kind_label"]) == ("echo kept-command", name)
    assert relay.status_code == 201
    assert (relay.json()["command"][-1], relay.json()["kind_label"]) == ("echo kept-command", name)
    assert got["not_on_agent"]["status"] == 201
    assert got["not_on_agent"]["body"]["command"][-1] == "echo from-the-relay"
    assert (got["no_command"]["status"], got["no_command"]["body"]) == (404, NOT_FOUND)
    assert (got["not_on_agent_strict"]["status"], got["not_on_agent_strict"]["body"]) == (
        403,
        {"detail": "secure_channel_required"},
    )


def test_the_import_keeps_ids_reports_skips_and_sets_import_done(e2e_stack, tapped_agent):
    client, device = e2e_stack.client, tapped_agent.device
    agent_id, token = tapped_agent.agent_id, tapped_agent.token
    first = client.create_account_type(_name("account-one"), "echo account-one")
    second = client.create_account_type(_name("account-two"), "echo account-two")
    old_app_token = client.mint_mobile_token(agent_id)
    batch = [
        first,
        second,
        {"id": "not-an-id", "name": _name("bad-id"), "command": "echo bad"},
        {**first, "name": _name("same-id")},
    ]

    async def scenario() -> dict:
        got: dict = {}
        async with (
            await client.secure_connect(device, agent_id, "events", token) as events,
            await client.secure_connect(device, agent_id, "requests", token) as requests,
        ):
            got["before"] = await requests.request("GET", TYPES)
            # The computer has a type with the name of the second one already.
            local = await requests.request("POST", TYPES, {"name": second["name"], "command": "echo local"})
            got["imported"] = await requests.request(
                "POST",
                f"{TYPES}/import",
                {"types": [{k: t[k] for k in ("id", "name", "command")} for t in batch]},
            )
            got["changed"] = await _event(
                events, CHANGED, lambda e: e["payload"]["import_done"] is True
            )
            # The relay changes the command that it stored, after the import.
            client.update_account_type(first["id"], command="echo account-changed")
            got["launched"] = await asyncio.to_thread(
                client.proxy_request,
                agent_id,
                old_app_token,
                "POST",
                "/api/sessions",
                {"cli": f"custom_{first['id']}"},
            )
            await requests.request("DELETE", f"/api/sessions/{got['launched'].json()['session_id']}")
            for type_id in (first["id"], local.body["id"]):
                await requests.request("DELETE", f"{TYPES}/{type_id}")
        return got

    try:
        got = asyncio.run(scenario())
    finally:
        for row in (first, second):
            client.delete_account_type(row["id"])

    imported = got["imported"].body
    assert got["before"].body["import_done"] is False
    assert got["imported"].status == 200
    assert imported["imported"] == [first["id"]]
    assert imported["skipped"] == [
        {"id": second["id"], "reason": "name_taken"},
        {"id": "not-an-id", "reason": "invalid"},
        {"id": first["id"], "reason": "exists"},
    ]
    assert imported["import_done"] is True
    kept = {t["id"]: t for t in imported["types"]}[first["id"]]
    assert (kept["name"], kept["command"]) == (first["name"], "echo account-one")
    assert first["id"] in _type_ids(got["changed"])
    launched = got["launched"].json()
    assert got["launched"].status_code == 201
    assert (launched["kind"], launched["kind_label"]) == (f"custom_{first['id']}", first["name"])
    assert launched["command"][-1] == "echo account-one"
