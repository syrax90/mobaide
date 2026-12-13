"""The push text of a wake notice (PROTOCOL.md "Secure channel alerts").

The relay builds it from the reason and the kind of the chat request only.
Title, workspace and kind stay with the agent; an older agent still sends them,
and they never reach Apple. The strings mirror the clients' reason-only table.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from central_server.push.content import wake_notice_content
from central_server.push.dispatcher import PushDispatcher
from central_server.push.sender import PushResult


class TestWakeNoticeContent:
    @pytest.mark.parametrize(
        ("reason", "tool_kind", "expected"),
        [
            ("awaiting_permission", None, ("Permission needed", "A session is waiting for your approval")),
            ("awaiting_permission", "execute", ("Permission needed", "A session wants to run a command")),
            (
                "awaiting_os_permission",
                None,
                (
                    "Action needed on your Mac",
                    "A session is paused — your Mac is asking to allow file access. "
                    "Approve it on the Mac to continue.",
                ),
            ),
            ("turn_finished", None, ("Your move", "A session finished its turn — tap to continue")),
            ("turn_failed", None, ("Turn failed", "A session hit an error — tap to see what happened")),
            ("ended", None, ("Session ended", "A session ended")),
        ],
    )
    def test_the_text_comes_from_the_reason_only(self, reason, tool_kind, expected):
        assert wake_notice_content(reason, tool_kind) == expected

    @pytest.mark.parametrize("reason", [None, "", "something_new"])
    def test_an_unknown_reason_sends_no_push(self, reason):
        assert wake_notice_content(reason) is None


@dataclass
class _Sender:
    sent: list[tuple[str, str]] = field(default_factory=list)

    async def send(self, *, token, title, body, session_id, agent_id,
                   environment, request_id=None, reason=None,
                   request_tool_kind=None) -> PushResult:
        self.sent.append((title, body))
        return PushResult(ok=True, should_unregister=False, status="200")

    def close(self) -> None:
        pass


async def test_the_push_of_an_older_agent_never_carries_its_plaintext_copy(db):
    user_id = await db.create_user(email="push-user@test.local", password_hash="hash")
    await db.upsert_mobile_device(
        device_id="dev-1", user_id=user_id, name="iPhone", platform="ios"
    )
    assert await db.set_push_token("dev-1", user_id, "ios", "tok-1", "sandbox")
    sender = _Sender()

    await PushDispatcher(db, sender)._send_attention(
        user_id,
        {
            "session_id": "s1",
            "agent_id": "agent-1",
            "reason": "ended",
            "title": "Fix billing.py",
            "project_name": "payments",
            "exit_reason": "exit code 1",
            "kind": "custom_0123456789ab",
            "kind_label": "My Linter",
        },
        frozenset(),
    )

    assert sender.sent == [("Session ended", "A session ended")]
