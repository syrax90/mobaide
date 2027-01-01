"""Junie's stored sessions on this PC:
``<Junie home>/sessions/<session id>/events.jsonl``, one JSON event a line.

Read only. Junie's ``session/load`` replays a ``show_card`` call without its
input, so a card in the history can come back only from here.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from .cards.catalog import TOOL_NAME
from .cards.forms import CardCall, junie_card_server, junie_input

# The id names a folder, and a client can send it.
_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_MCP_EVENT = "McpBlockUpdatedEvent"
_MAIN_AGENT = "MainAgent"


def stored_card_calls(junie_dir: Path, session_id: str) -> dict[str, CardCall]:
    """The ``show_card`` calls of a stored session with their input, by the
    tool call id that the replay uses. Empty when the session has no file."""
    if _SESSION_ID.fullmatch(session_id) is None:
        return {}
    calls: dict[str, CardCall] = {}
    try:
        for event in _mcp_events(junie_dir / "sessions" / session_id / "events.jsonl"):
            server = junie_card_server(event.get("toolName"))
            tool_id = event.get("stepId")
            arguments = junie_input(event.get("input"))
            if server is None or arguments is None or not isinstance(tool_id, str):
                continue
            agent = event.get("agent")
            nested = not isinstance(agent, dict) or agent.get("kind") != _MAIN_AGENT
            calls[tool_id] = CardCall(server, arguments, nested=nested)
    except OSError:
        return {}
    return calls


def _mcp_events(path: Path) -> Iterator[Mapping[str, Any]]:
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if _MCP_EVENT not in line or TOOL_NAME not in line:
                continue
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            event = entry.get("event") if isinstance(entry, dict) else None
            detail = event.get("agentEvent") if isinstance(event, dict) else None
            if isinstance(detail, dict) and detail.get("kind") == _MCP_EVENT:
                yield detail
