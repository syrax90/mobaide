"""End-to-end ``ended`` alert when a managed CLI's terminal process exits.

Codex and Antigravity terminal sessions have no hook that says the CLI
ended. When their process exits on its own (the user quits the CLI, or it
crashes), the agent raises the ``ended`` attention with ``exit_reason``
``process_exited``, and the server relays it to the owner's user-events
socket. A plain shell that exits and a session the user stops stay silent.

The agent runs with a real PTY (ConPTY on Windows), so the exit is found the
way it is in the field: by the PTY reader at EOF or by the liveness poller.
The CLI binaries point at a small Python program that prints a marker, reads
one line and exits.
"""
from __future__ import annotations

import asyncio
import json
import stat
import sys
import time
from pathlib import Path

import pytest
import websockets

from mock_mobile_client import FRAME_INPUT, FRAME_OUTPUT, FRAME_REPLAY_END, MockMobileClient

pytestmark = pytest.mark.timeout(240)

READY = b"FAKE-CLI-READY"

# Subcommands the agent runs on its own (model lists, login and version
# probes). They must return at once and never wait for input.
_FAKE_CLI = '''
import sys

if len(sys.argv) > 1 and not sys.argv[1].startswith("-") or "--version" in sys.argv:
    sys.exit(0)
print("FAKE-CLI-READY", flush=True)
line = sys.stdin.readline()
sys.exit(3 if "crash" in line else 0)
'''

# Longer than one pass of the agent's liveness poller (5 s): a second
# ``ended`` for the same exit would arrive within it.
_DUPLICATE_WINDOW_SECONDS = 7.0


def _fake_cli(directory: Path) -> str:
    """Write the fake CLI and an executable launcher for it; return the
    launcher path. On Windows a ``.cmd``, as npm installs the real CLIs."""
    script = directory / "fake_cli.py"
    script.write_text(_FAKE_CLI, encoding="utf-8")
    if sys.platform == "win32":
        launcher = directory / "fake_cli.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        launcher = directory / "fake_cli"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    return str(launcher)


def _wait_until(predicate, *, timeout: float = 30.0, interval: float = 0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise TimeoutError(f"condition not met within {timeout}s")


@pytest.fixture
def cli_agent(e2e_stack, spawn_agent, tmp_path):
    """A real-PTY agent whose Codex and Antigravity binaries are the fake CLI."""
    launcher = _fake_cli(tmp_path)
    agent = spawn_agent(
        "e2e-ended-agent",
        extra_env={
            "MOBAIDE_ENV": "production",
            "MOBAIDE_CODEX_BIN": launcher,
            "MOBAIDE_AGY_BIN": launcher,
            # A Codex launch checks for a login first.
            "OPENAI_API_KEY": "e2e-not-a-real-key",
        },
    )
    client = e2e_stack.client
    client.wait_agent_online(agent.agent_id)
    return agent.agent_id, client.mint_mobile_token(agent.agent_id)


def _create(client: MockMobileClient, agent_id: str, token: str, body: dict) -> str:
    created = client.proxy_request(agent_id, token, "POST", "api/sessions", body)
    assert created.status_code == 201, created.text
    return created.json()["session_id"]


def _create_cli(client, agent_id, token, cli: str, cwd: Path) -> str:
    options = "codex_options" if cli == "codex" else "antigravity_options"
    return _create(client, agent_id, token, {"cli": cli, "cwd": str(cwd), options: {}})


def _session_state(client, agent_id, token, session_id) -> str | None:
    listed = client.proxy_request(agent_id, token, "GET", "api/sessions")
    listed.raise_for_status()
    for session in listed.json():
        if session["session_id"] == session_id:
            return session["state"]
    return None


async def _await_ready(ws, timeout: float = 30.0) -> None:
    """Read until the CLI's marker has arrived and the replay has ended. The
    marker counts in the replay too: the CLI can print it before the attach."""
    buf = bytearray()
    replay_ended = False

    async def _loop() -> None:
        nonlocal replay_ended
        while READY not in buf or not replay_ended:
            msg = await ws.recv()
            if isinstance(msg, str) or not msg:
                continue
            if msg[:1] == FRAME_OUTPUT:
                buf.extend(msg[1:])
            elif msg[:1] == FRAME_REPLAY_END:
                replay_ended = True

    try:
        await asyncio.wait_for(_loop(), timeout=timeout)
    except TimeoutError:
        raise TimeoutError(
            f"{READY!r} not in the output after {timeout}s; it ends with "
            f"{bytes(buf[-800:])!r}"
        ) from None


async def _wait_ready(client, agent_id, session_id, token) -> None:
    url = client._session_ws_url(agent_id, session_id, token)
    async with websockets.connect(url, open_timeout=15) as ws:
        await _await_ready(ws)


async def _type_line(client, agent_id, session_id, token, line: bytes) -> None:
    """Wait for the CLI's marker, then type ``line`` and Enter."""
    url = client._session_ws_url(agent_id, session_id, token)
    async with websockets.connect(url, open_timeout=15) as ws:
        await _await_ready(ws)
        await ws.send(FRAME_INPUT + line + b"\r")
        # Keep the socket open until the process is gone, as an app does.
        try:
            await asyncio.wait_for(ws.wait_closed(), timeout=5.0)
        except TimeoutError:
            pass


async def _attention_after(events, timeout: float) -> list[dict]:
    """Every ``session.attention`` payload that arrives within ``timeout``."""
    seen: list[dict] = []
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        try:
            msg = await asyncio.wait_for(events.recv(), timeout=left)
        except TimeoutError:
            break
        envelope = json.loads(msg)
        if envelope.get("type") == "session.attention":
            seen.append(envelope.get("payload") or {})
    return seen


async def _ended(events, session_id: str, *, timeout: float = 30.0) -> tuple[dict, list[dict]]:
    """Read attention until the ``ended`` one of ``session_id``; return it
    and everything read before it."""
    before: list[dict] = []
    deadline = time.monotonic() + timeout
    while True:
        seen = await MockMobileClient.attention_until(
            events, session_id, timeout=max(0.1, deadline - time.monotonic())
        )
        if seen[-1].get("reason") == "ended":
            return seen[-1], before + seen[:-1]
        before += seen


@pytest.mark.parametrize(
    ("cli", "line", "label"),
    [("codex", b"quit", "user quits"), ("antigravity", b"crash", "CLI crashes")],
)
def test_cli_exit_raises_one_ended_alert(cli_agent, e2e_stack, tmp_path, cli, line, label):
    agent_id, token = cli_agent
    client = e2e_stack.client

    async def scenario() -> tuple[dict, list[dict], list[dict]]:
        async with websockets.connect(client.user_events_url(), open_timeout=15) as events:
            session_id = _create_cli(client, agent_id, token, cli, tmp_path)
            await _type_line(client, agent_id, session_id, token, line)
            alert, before = await _ended(events, session_id)
            later = await _attention_after(events, _DUPLICATE_WINDOW_SECONDS)
            return alert, before, [a for a in later if a.get("session_id") == session_id]

    alert, before, later = asyncio.run(scenario())

    assert alert["reason"] == "ended", label
    assert alert["exit_reason"] == "process_exited"
    assert alert["kind"] == cli
    assert alert["agent_id"] == agent_id
    assert [a for a in before if a.get("reason") == "ended"] == []
    # The reader and the liveness poller both see the exit: one alert only.
    assert [a for a in later if a.get("reason") == "ended"] == []


def test_shell_exit_and_user_stop_stay_silent(cli_agent, e2e_stack, tmp_path):
    agent_id, token = cli_agent
    client = e2e_stack.client

    async def scenario() -> list[dict]:
        async with websockets.connect(client.user_events_url(), open_timeout=15) as events:
            shell_id = _create(client, agent_id, token, {"cwd": str(tmp_path)})

            # The user stops a running Codex session.
            stopped_id = _create_cli(client, agent_id, token, "codex", tmp_path)
            await _wait_ready(client, agent_id, stopped_id, token)
            stop = client.proxy_request(agent_id, token, "DELETE", f"api/sessions/{stopped_id}")
            assert stop.status_code == 204, stop.text

            # The shell exits on its own and the agent notices.
            url = client._session_ws_url(agent_id, shell_id, token)
            async with websockets.connect(url, open_timeout=15) as ws:
                await client._await_replay_end(ws, 15.0)
                await ws.send(FRAME_INPUT + b"exit\r")
                await asyncio.to_thread(
                    _wait_until,
                    lambda: _session_state(client, agent_id, token, shell_id)
                    in (None, "crashed", "stopped"),
                )

            # Then a CLI exits: its alert comes after any the others raised.
            last_id = _create_cli(client, agent_id, token, "antigravity", tmp_path)
            await _type_line(client, agent_id, last_id, token, b"quit")
            alert, before = await _ended(events, last_id)
            assert alert["exit_reason"] == "process_exited"
            return before

    before = asyncio.run(scenario())

    assert [a for a in before if a.get("reason") == "ended"] == []
