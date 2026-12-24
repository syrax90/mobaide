"""End-to-end test: drive the full mobile <-> server <-> agent path over real sockets.

Both servers run as real subprocesses on ephemeral loopback ports (see conftest's
``e2e_stack`` fixture). The headless client speaks the actual REST + WebSocket
protocol of an app that is enrolled with the agent, exercising the real relay
auth handshake, the secure channel and the binary framing that in-process ASGI
tests cannot reach.

Sessions are SHELL sessions backed by the agent's FakePtyBackend (pure byte echo),
so no real shell or claude/codex CLI is spawned and a sent marker comes straight back.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from mock_mobile_client import FRAME_INPUT, FRAME_SUBMIT, MockMobileClient

pytestmark = pytest.mark.timeout(120)


def _unique(prefix: str) -> bytes:
    return f"{prefix}-{uuid.uuid4().hex[:8]}".encode()


def test_health_reports_agent_online(e2e_stack):
    """Readiness gate contract: the agent's relay tunnel is up (no flaky 4012 closes)."""
    health = e2e_stack.client.health(token=e2e_stack.admin_token)
    assert health["status"] == "ok"
    assert health["agents_online"] >= 1
    assert health["agents_registered"] >= 1

    # A truly anonymous caller (fresh client, no token) gets the bare status only.
    with MockMobileClient(e2e_stack.server_base) as anonymous_client:
        anonymous_health = anonymous_client.health()
    assert anonymous_health == {"status": "ok"}


def test_session_echo_over_real_sockets(e2e_stack):
    """The core acceptance path: login -> agent -> session -> input -> echoed output."""
    app = e2e_stack.app
    marker = _unique("E2E-PING")

    async def scenario() -> bytes:
        session_id = await app.create_session()
        return await app.drive_session(session_id, frame=FRAME_INPUT + marker, expect=marker)

    assert marker in asyncio.run(scenario())


def test_submit_frame_appends_carriage_return(e2e_stack):
    """A second C->S frame type: submit echoes the payload followed by a carriage return."""
    app = e2e_stack.app
    marker = _unique("E2E-SUBMIT")

    async def scenario() -> bytes:
        session_id = await app.create_session()
        return await app.drive_session(
            session_id, frame=FRAME_SUBMIT + marker, expect=marker + b"\r"
        )

    assert marker + b"\r" in asyncio.run(scenario())


def test_sessions_list_channel_lists_session(e2e_stack):
    """The JSON stream works too: the new session appears in the live list."""
    app = e2e_stack.app

    async def scenario() -> tuple[str, list[dict]]:
        return await app.create_session(), await app.sessions_list()

    session_id, sessions = asyncio.run(scenario())

    assert any(s.get("session_id") == session_id for s in sessions)
