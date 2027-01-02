"""End-to-end attention from OSC 7501 program-status reports.

A terminal session without Claude Code hooks raises attention from the status
reports its CLI writes; the agent sends it as a ``user_event`` and the server
relays it to the owner's user-events socket. Claude sessions keep their hooks
as the only source and never act on a report.

The agent runs with ``MOBAIDE_ENV=test``, so a terminal session is the
``FakePtyBackend`` echo: a report sent as input comes back as the session's
output, where a CLI would write it. Any input clears attention and cancels a
pending quiet window, so each report is the last write before the test waits.
"""
from __future__ import annotations

import asyncio
import sys
import time

import pytest
import websockets

from mobaide.core.program_status import (
    PROGRAM_STATUS_MIN_ALERT_SPACING_SECONDS,
    PROGRAM_STATUS_QUIET_SECONDS,
)
from mock_mobile_client import FRAME_INPUT, EnrolledApp

pytestmark = pytest.mark.timeout(120)

BLOCKED = b"\x1b]7501;state=blocked:kind=permission:app=codex\x07"
DONE = b"\x1b]7501;state=done:app=codex\x07"
ERROR = b"\x1b]7501;state=error:app=codex\x1b\\"

# A Claude terminal launch resolves the CLI binary; the fake PTY never runs it.
_CLAUDE_AGENT_ENV = {"MOBAIDE_CLAUDE_BIN": sys.executable}


async def _report(app: EnrolledApp, session_id: str, report: bytes) -> None:
    """Write ``report`` to the session and wait for its echo: by then the
    agent's reader has handed it to the session's status gate."""
    await app.drive_session(session_id, frame=FRAME_INPUT + report, expect=report)


async def _drive_shell(app: EnrolledApp) -> None:
    client = app.client
    async with websockets.connect(client.user_events_url(), open_timeout=15) as events:
        session_id = await app.create_session()

        await _report(app, session_id, BLOCKED)
        alert = (await client.attention_until(events, session_id))[-1]
        first_alert = time.monotonic()
        # Nothing else: the content of an alert stays in the secure channel.
        assert alert == {
            "session_id": session_id,
            "reason": "awaiting_permission",
            "agent_id": app.agent_id,
        }

        sent = time.monotonic()
        await _report(app, session_id, DONE)
        alert = (await client.attention_until(events, session_id))[-1]
        assert alert["reason"] == "turn_finished"
        # The window that lets a queued next turn cancel the alert is live.
        assert time.monotonic() - sent >= PROGRAM_STATUS_QUIET_SECONDS - 0.1
        # A session's alerts are spaced: this one waited out the gap after
        # the prompt's alert instead of being dropped.
        assert time.monotonic() - first_alert >= PROGRAM_STATUS_MIN_ALERT_SPACING_SECONDS - 0.25

        await _report(app, session_id, ERROR)
        alert = (await client.attention_until(events, session_id))[-1]
        assert alert["reason"] == "turn_failed"


def test_shell_status_reports_reach_the_owner(e2e_stack):
    asyncio.run(_drive_shell(e2e_stack.app))


async def _claude_stays_quiet(
    app: EnrolledApp, claude_id: str, shell_id: str
) -> list[dict]:
    client = app.client
    async with websockets.connect(client.user_events_url(), open_timeout=15) as events:
        await _report(app, claude_id, BLOCKED + DONE + ERROR)
        # The shell's report is written after, and its window opens later, so
        # any alert the Claude session raised would arrive first.
        await _report(app, shell_id, DONE)
        return await client.attention_until(events, shell_id)


def test_claude_terminal_ignores_status_reports(spawn_agent, tmp_path):
    app = spawn_agent("e2e-attention-agent", extra_env=_CLAUDE_AGENT_ENV).app
    claude_body = {"cli": "claude", "cwd": str(tmp_path), "claude_options": {"skip_permissions": False}}

    async def scenario() -> tuple[dict, str, list[dict]]:
        created = await app.request("POST", "/api/sessions", claude_body)
        assert created.status == 201, created
        shell_id = await app.create_session()
        seen = await _claude_stays_quiet(app, created.body["session_id"], shell_id)
        return created.body, shell_id, seen

    claude, shell_id, seen = asyncio.run(scenario())

    assert claude["kind"] == "claude"
    assert [(a["session_id"], a["reason"]) for a in seen] == [(shell_id, "turn_finished")]
