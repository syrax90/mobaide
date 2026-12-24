"""End-to-end ``ended`` alert when a managed CLI's terminal process exits.

Codex and Antigravity terminal sessions have no hook that says the CLI
ended. When their process exits on its own (the user quits the CLI, or it
crashes), the agent raises the ``ended`` attention with ``exit_reason``
``process_exited``. The server relays the bare alert to the owner's user-events
socket; an enrolled device reads all of it in its secure events connection. A
plain shell that exits and a session the user stops stay silent.

The agent runs with a real PTY (ConPTY on Windows), so the exit is found the
way it is in the field: by the PTY reader at EOF or by the liveness poller.
The CLI binaries point at a small Python program that prints a marker, reads
one line and exits.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import stat
import sys
import time
from pathlib import Path

import pytest
import websockets

from mock_mobile_client import FRAME_INPUT, EnrolledApp, MockMobileClient, SecureConnection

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


@pytest.fixture
def cli_app(spawn_agent, tmp_path):
    """The app of a real-PTY agent whose Codex and Antigravity binaries are the fake CLI."""
    launcher = _fake_cli(tmp_path)
    return spawn_agent(
        "e2e-ended-agent",
        extra_env={
            "MOBAIDE_ENV": "production",
            "MOBAIDE_CODEX_BIN": launcher,
            "MOBAIDE_AGY_BIN": launcher,
            # A Codex launch checks for a login first.
            "OPENAI_API_KEY": "e2e-not-a-real-key",
        },
    ).app


async def _create_cli(app: EnrolledApp, cli: str, cwd: Path) -> str:
    options = "codex_options" if cli == "codex" else "antigravity_options"
    return await app.create_session({"cli": cli, "cwd": str(cwd), options: {}})


async def _wait_shell_gone(app: EnrolledApp, session_id: str, timeout: float = 30.0) -> None:
    """Wait until the agent noticed that the shell exited."""

    async def _loop() -> None:
        while True:
            listed = await app.request("GET", "/api/sessions")
            state = {s["session_id"]: s["state"] for s in listed.body}.get(session_id)
            if state in (None, "crashed", "stopped"):
                return
            await asyncio.sleep(0.25)

    await asyncio.wait_for(_loop(), timeout)


async def _await_ready(io: SecureConnection) -> None:
    """Read until the CLI's marker has arrived and the replay has ended. The
    marker counts in the replay too: the CLI can print it before the attach."""
    if READY not in await io.read_replay(30.0):
        await io.collect_output(READY, 30.0)


async def _wait_ready(app: EnrolledApp, session_id: str) -> None:
    async with await app.attach(session_id) as io:
        await _await_ready(io)


async def _type_line(app: EnrolledApp, session_id: str, line: bytes) -> None:
    """Wait for the CLI's marker, then type ``line`` and Enter."""
    async with await app.attach(session_id) as io:
        await _await_ready(io)
        await io.send(FRAME_INPUT + line + b"\r")
        # Keep the socket open until the process is gone, as an app does.
        with contextlib.suppress(TimeoutError):
            await io.wait_closed(5.0)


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
def test_cli_exit_raises_one_ended_alert(cli_app, tmp_path, cli, line, label):
    client = cli_app.client

    async def scenario() -> tuple[dict, dict, list[dict], list[dict]]:
        async with (
            websockets.connect(client.user_events_url(), open_timeout=15) as account,
            await cli_app.events() as events,
        ):
            session_id = await _create_cli(cli_app, cli, tmp_path)
            await _type_line(cli_app, session_id, line)
            notice, before = await _ended(account, session_id)
            alert = await cli_app.full_alert(events, session_id, "ended")
            later = await _attention_after(account, _DUPLICATE_WINDOW_SECONDS)
            return notice, alert, before, [a for a in later if a.get("session_id") == session_id]

    notice, alert, before, later = asyncio.run(scenario())

    assert notice == {
        "session_id": alert["session_id"], "reason": "ended", "agent_id": cli_app.agent_id,
    }, label
    assert alert["exit_reason"] == "process_exited"
    assert alert["kind"] == cli
    assert [a for a in before if a.get("reason") == "ended"] == []
    # The reader and the liveness poller both see the exit: one alert only.
    assert [a for a in later if a.get("reason") == "ended"] == []


def test_shell_exit_and_user_stop_stay_silent(cli_app, tmp_path):
    client = cli_app.client

    async def scenario() -> list[dict]:
        async with websockets.connect(client.user_events_url(), open_timeout=15) as events:
            shell_id = await cli_app.create_session({"cwd": str(tmp_path)})

            # The user stops a running Codex session.
            stopped_id = await _create_cli(cli_app, "codex", tmp_path)
            await _wait_ready(cli_app, stopped_id)
            stop = await cli_app.request("DELETE", f"/api/sessions/{stopped_id}")
            assert stop.status == 204, stop

            # The shell exits on its own and the agent notices.
            async with await cli_app.attach(shell_id) as io:
                await io.read_replay()
                await io.send(FRAME_INPUT + b"exit\r")
                await _wait_shell_gone(cli_app, shell_id)

            # Then a CLI exits: its alert comes after any the others raised.
            last_id = await _create_cli(cli_app, "antigravity", tmp_path)
            await _type_line(cli_app, last_id, b"quit")
            _alert, before = await _ended(events, last_id)
            return before

    before = asyncio.run(scenario())

    assert [a for a in before if a.get("reason") == "ended"] == []
