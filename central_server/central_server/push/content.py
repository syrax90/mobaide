"""Attention reason → push alert text.

The relay builds the text from the reason and the kind of the chat request
only (PROTOCOL.md, "Secure channel alerts"). Title, workspace and request stay
with the agent and reach a device inside the secure channel; the push names
"A session". The clients show the same table when they have no session row,
so the strings below mirror theirs byte for byte.
"""
from __future__ import annotations

WAKE_LABEL = "A session"

# What a chat request a notification can answer asks for, by its ACP tool
# kind. The alert names only the kind of action, never the request's title:
# that can hold the command itself, and this text goes to Apple.
_PERMISSION_PHRASES = {
    "execute": "wants to run a command",
    "edit": "wants to edit files",
    "delete": "wants to delete files",
    "move": "wants to move files",
    "read": "wants to read files",
    "search": "wants to search files",
    "fetch": "wants to fetch from the web",
}
_PERMISSION_DEFAULT = "is waiting for your approval"


def known_tool_kind(request_tool_kind: str | None) -> str | None:
    """The tool kind when it is one of the known categories, else ``None``:
    only a category may go into the push payload."""
    return request_tool_kind if request_tool_kind in _PERMISSION_PHRASES else None


def wake_notice_content(
    reason: str | None, request_tool_kind: str | None = None
) -> tuple[str, str] | None:
    """Return ``(title, body)`` for an attention reason, or ``None`` for an
    absent or unknown reason, which sends no push. ``request_tool_kind``: the
    kind of the chat request the alert can answer, if any."""
    if reason == "awaiting_permission":
        phrase = _PERMISSION_PHRASES.get(request_tool_kind or "", _PERMISSION_DEFAULT)
        return ("Permission needed", f"{WAKE_LABEL} {phrase}")
    if reason == "awaiting_os_permission":
        return (
            "Action needed on your Mac",
            f"{WAKE_LABEL} is paused — your Mac is asking to allow file access. "
            "Approve it on the Mac to continue.",
        )
    if reason == "turn_finished":
        return ("Your move", f"{WAKE_LABEL} finished its turn — tap to continue")
    if reason == "turn_failed":
        return ("Turn failed", f"{WAKE_LABEL} hit an error — tap to see what happened")
    if reason == "ended":
        return ("Session ended", f"{WAKE_LABEL} ended")
    return None
