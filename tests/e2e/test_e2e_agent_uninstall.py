"""End-to-end tests of the ways an agent leaves: its removal from the account,
which only unlinks it, and the uninstall order of an enrolled phone.

Each live test uses a real agent subprocess of its own (``spawn_agent``), never
the shared ``e2e_stack`` agent. It runs with ``MOBAIDE_ENV=test`` from a scratch
prefix and is not an installed release, so an uninstall order that it accepts
deletes nothing.

On the offline path the agent is stopped before its removal, and a raw tunnel
client presents its old credentials, exactly as a real agent does when it
comes back online.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path

import pytest
import websockets

from agent_pairing import paired_agent_id
from mobaide.agent._env_writer import env_path_for_prefix
from mock_mobile_client import PROTOCOL_VERSION, MockDevice

pytestmark = pytest.mark.timeout(180)

# Short reconnect backoff, so an agent that wrongly kept reconnecting would do
# so many times inside the observation window.
_FAST_RECONNECT_ENV = {"RELAY_RECONNECT_BASE": "0.1", "RELAY_RECONNECT_MAX": "0.3"}
_IDLE_WINDOW_S = 2.0
_IDLE_NOTICE = "This computer was removed from its Mobaide account"
_UNINSTALL = "/api/secure/uninstall"


def _wait_until(predicate, *, timeout: float = 30.0, interval: float = 0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    raise TimeoutError(f"condition not met within {timeout}s")


def _agent_summary(client, agent_id: str) -> dict | None:
    return next((a for a in client.list_agents() if a["agent_id"] == agent_id), None)


def _files(prefix: Path) -> set[str]:
    return {p.relative_to(prefix).as_posix() for p in prefix.rglob("*") if p.is_file()}


def _log_of_an_idle_agent(agent) -> str:
    """The log from the idle notice on, after a time in which an agent that
    wrongly went on would have shown it."""
    _wait_until(lambda: _IDLE_NOTICE in agent.log_text())
    time.sleep(_IDLE_WINDOW_S)
    return agent.log_text().split(_IDLE_NOTICE, 1)[1]


def _link_in(output: str) -> str | None:
    links = [line for line in output.splitlines() if "/pair#" in line]
    return links[0].strip() if links else None


def _code_of(link: str) -> str:
    """What the app reads from a pairing link that the user opened or pasted."""
    fragment = link.partition("#")[2]
    return base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4)).decode("utf-8")


async def _authenticate(ws_base: str, agent_id: str, token: str, protocol_version: int):
    """Run the agent side of the tunnel handshake; return every text frame the
    relay sent before closing, plus the close code and reason."""
    frames: list[dict] = []
    async with websockets.connect(f"{ws_base}/ws/agent-tunnel") as ws:
        await ws.send(json.dumps({
            "type": "auth",
            "agent_id": agent_id,
            "token": token,
            "protocol_version": protocol_version,
            "agent_version": "0.0.0-e2e",
            "capabilities": {"uninstall_order": True},
        }))
        try:
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
                frames.append(json.loads(raw))
        except websockets.ConnectionClosed:
            pass
        return frames, ws.close_code, ws.close_reason


def test_the_agent_list_says_that_a_phone_can_order_the_removal(e2e_stack):
    """Current apps offer their old uninstall option by ``supports_uninstall``,
    and hide it when the flag is false."""
    summary = _agent_summary(e2e_stack.client, e2e_stack.agent_id)

    assert summary["supports_uninstall_order"] is True
    assert summary["supports_uninstall"] is False


def test_a_removed_agent_keeps_its_files_and_waits_until_a_person_pairs_it_again(
    e2e_stack, spawn_agent
):
    client = e2e_stack.client
    agent = spawn_agent("e2e-unlink", extra_env=_FAST_RECONNECT_ENV)
    env_file = env_path_for_prefix(agent.prefix)
    device_list = agent.prefix / "secure_channel" / "devices.json"
    files, devices = _files(agent.prefix), device_list.read_bytes()

    client.delete_agent(agent.agent_id, uninstall=True)
    after_removal = _log_of_an_idle_agent(agent)
    agent.relaunch()
    after_restart = _log_of_an_idle_agent(agent)
    restarted_log = agent.log_text()
    files_while_idle, devices_while_idle = _files(agent.prefix), device_list.read_bytes()
    identity_while_idle = paired_agent_id(env_file.read_text(encoding="utf-8"))

    # `mobaide-agent show-qr` ends the wait; the agent then publishes its code.
    shown = _wait_until(
        lambda: _link_in(
            e2e_stack.agent_cli(agent.prefix, "show-qr", "--require-pending").stdout
        )
    )
    device = MockDevice(name="e2e-no-camera")
    app = client.pair(device, _code_of(shown), "e2e-unlink-again")
    version = app.call("GET", "/api/version")

    assert "relay.reconnecting" not in after_removal
    assert "A pairing code is ready" not in after_removal + after_restart
    assert "relay.authenticated" not in restarted_log
    assert files <= files_while_idle
    assert devices_while_idle == devices
    assert identity_while_idle is None
    assert _agent_summary(client, agent.agent_id) is None
    # Paired again through the link alone, as at a computer that no camera sees.
    assert version.status == 200
    assert device.key.public_key.hex() in device_list.read_text(encoding="utf-8")


_UNLINKED = ([{"type": "agent_uninstall"}], 4001, "Agent removed")
_NOT_TOLD = ([], 4001, "Invalid agent credentials")


@pytest.mark.parametrize(
    ("protocol_version", "uninstall", "expected"),
    [
        (PROTOCOL_VERSION, False, _UNLINKED),
        (PROTOCOL_VERSION, True, _UNLINKED),
        # Version 8 deletes itself on the message, and nobody asked for that.
        (8, False, _NOT_TOLD),
    ],
    ids=["plain-removal", "uninstall-option", "plain-removal-then-rolled-back"],
)
def test_an_agent_removed_while_offline_is_told_when_it_comes_back(
    e2e_stack, spawn_agent, protocol_version, uninstall, expected
):
    client = e2e_stack.client
    agent = spawn_agent("e2e-unlink-offline")
    agent.stop()

    client.delete_agent(agent.agent_id, uninstall=uninstall)
    answer = asyncio.run(
        _authenticate(client.ws_base, agent.agent_id, agent.relay_token(), protocol_version)
    )

    assert answer == expected


def test_an_enrolled_phone_orders_the_removal_and_a_browser_cannot(e2e_stack, spawn_agent):
    client = e2e_stack.client
    agent = spawn_agent("e2e-uninstall-order", extra_env=_FAST_RECONNECT_ENV)
    browser = MockDevice(name="e2e-uninstall-browser", platform="web")
    browser_token = client.mint_mobile_token(agent.agent_id, device=browser)
    asyncio.run(
        client.enrol(
            browser, e2e_stack.enrolment_code(agent.prefix), mobile_token=browser_token
        )
    )

    refused = asyncio.run(
        client.secure_request(browser, agent.agent_id, browser_token, "POST", _UNINSTALL)
    )
    still_there = agent.app.call("GET", "/api/version")
    ordered = agent.app.call("POST", _UNINSTALL)
    client.wait_agent_offline(agent.agent_id)
    time.sleep(_IDLE_WINDOW_S)
    after_order = agent.log_text().split("secure.uninstall_ordered", 1)[1]
    # The app removes the agent from the account after the answer.
    client.delete_agent(agent.agent_id)

    assert (refused.status, refused.body) == (403, {"detail": "browsers_cannot_uninstall"})
    assert still_there.status == 200
    assert (ordered.status, ordered.body) == (200, {"uninstalling": True})
    assert "agent.uninstall.skipped_not_installed" in after_order
    assert "relay.reconnecting" not in after_order
    assert "relay.authenticated" not in after_order
    assert _agent_summary(client, agent.agent_id) is None
