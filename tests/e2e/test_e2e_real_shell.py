"""A message from the input bar runs in a real shell session.

The shared stack agent runs the fake echo PTY. This test boots its own agent
with a real PTY, so the session runs the computer's default shell: cmd.exe on
Windows, the login shell elsewhere. The apps put Ctrl+A, Ctrl+K in front of
every message to clear the input line first; cmd.exe has no such keys and ran
each message as the command ``^A``, until the agent learned to send each
shell the clear it understands.
"""
from __future__ import annotations

import asyncio
import sys
import uuid

import pytest

from mock_mobile_client import FRAME_INPUT, FRAME_SUBMIT

pytestmark = pytest.mark.timeout(180)

# What Android and iOS put in front of every message from the input bar.
APP_LINE_CLEAR = b"\x01\x0b"


def _echo_joined(left: str, right: str) -> bytes:
    """A command that prints ``left + right``: the shell removes what stands
    between them, so the joined text shows up only in the command's output,
    never in the echo of the typed line."""
    if sys.platform == "win32":
        return f"echo {left}^{right}".encode()
    return f"echo {left}''{right}".encode()


def test_input_bar_message_runs_in_the_default_shell(e2e_stack, spawn_agent):
    agent = spawn_agent("e2e-real-shell", extra_env={"MOBAIDE_ENV": "production"})
    client = e2e_stack.client
    client.wait_agent_online(agent.agent_id)
    token = client.mint_mobile_token(agent.agent_id)
    session_id = client.create_shell_session(agent.agent_id, token)

    left, right = f"E2E{uuid.uuid4().hex[:6]}", uuid.uuid4().hex[:6]
    output = asyncio.run(
        client.drive_session(
            agent.agent_id,
            session_id,
            token,
            # Text typed on the terminal first: the message replaces it.
            frame=[
                FRAME_INPUT + b"stale",
                FRAME_SUBMIT + APP_LINE_CLEAR + _echo_joined(left, right),
            ],
            expect=(left + right).encode(),
            io_timeout=30.0,
        )
    )

    assert (left + right).encode() in output
    assert b"is not recognized" not in output
