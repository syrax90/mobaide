"""End-to-end test of compatible mode: a device without the agent's key.

Apps from before the secure channel, and devices that are not enrolled, send
plaintext through the relay, and an agent in compatible mode serves it
(PROTOCOL.md, "Secure channel in compatible mode").
"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from mock_mobile_client import FRAME_INPUT

pytestmark = pytest.mark.timeout(120)


def test_a_device_without_the_agent_key_works_in_plaintext(e2e_stack, compatible_agent):
    client, agent_id = e2e_stack.client, compatible_agent.agent_id
    token = client.mint_mobile_token(agent_id)
    marker = f"COMPAT-PING-{uuid.uuid4().hex[:8]}".encode()
    first, second = (f"e2e-proj-{uuid.uuid4().hex[:8]}" for _ in range(2))

    def proxy(method: str, path: str, body: dict | None = None):
        response = client.proxy_request(agent_id, token, method, path, body)
        response.raise_for_status()
        return response

    session_id = proxy("POST", "/api/sessions", {}).json()["session_id"]
    listed = asyncio.run(client.read_sessions_list(agent_id, token))
    echoed = asyncio.run(
        client.drive_session(
            agent_id, session_id, token, frame=FRAME_INPUT + marker, expect=marker
        )
    )
    for name in (first, second):
        proxy("POST", "/api/projects", {"name": name, "path": f"/tmp/{name}"})
    # The proxy route once allowed no PATCH, and the reorder call of the apps
    # died with 405 at the relay.
    reordered = proxy("PATCH", "/api/projects/order", {"names": [second, first]}).json()
    deleted = proxy("DELETE", f"/api/sessions/{session_id}")

    assert session_id in {session["session_id"] for session in listed}
    assert marker in echoed
    assert [workspace["name"] for workspace in reordered] == [second, first]
    assert deleted.status_code == 204
