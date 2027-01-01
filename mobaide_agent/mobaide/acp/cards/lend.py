"""Lends the ``show_card`` tool server to one chat session.

The session names the server in ``mcpServers`` of ``session/new`` and
``session/load``; the coding agent then starts it as its own child, for that
session only. Nothing is written to the agent's settings, so the tool never
shows up in the user's own terminal or IDE sessions. OpenCode 2 gets the server
in the environment of the chat's process instead (:class:`CardStart`).

Only the standard library: the session imports this module, never the checker.
"""
from __future__ import annotations

import functools
import hashlib
import os
import re
import site
import sys
from dataclasses import dataclass, field
from typing import Any

import mobaide

from .catalog import TOOL_NAME

SERVER_NAME_PREFIX = "mobaide_cards_"
SERVER_NAME_PATTERN = rf"{SERVER_NAME_PREFIX}[0-9a-f]{{6}}"
_SERVER_NAME = re.compile(SERVER_NAME_PATTERN)
SERVER_MODULE = "mobaide.acp.cards.server"
# A source checkout is not on the isolated interpreter's path: its folder
# goes in front, which holds only this project.
_SOURCE_START = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    f"from {SERVER_MODULE} import main; sys.exit(main())"
)


@dataclass(frozen=True)
class CardStart:
    """How one start of an agent process gets the card tool."""

    env: dict[str, str] = field(repr=False)
    # Whether the session names the server in ``mcpServers`` too. False for a
    # server that ``env`` already holds.
    named: bool = True


def server_name(session_id: str) -> str:
    """The MCP server name for a Mobaide session.

    The same over a restart and a load in that session, so the tool keeps
    its name in the conversation. The suffix keeps it apart from any server
    in the user's own config: Codex skips a session server whose name the
    config already has.
    """
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:6]
    return f"{SERVER_NAME_PREFIX}{digest}"


def claude_tool_name(server: str) -> str:
    """The tool as Claude Code names it, in permission rules and tool calls."""
    return f"mcp__{server}__{TOOL_NAME}"


def copilot_allow_args(server: str) -> list[str]:
    """Start arguments that let GitHub Copilot run the card tool without
    asking, in that process only. The option takes a list of rules, so the
    rule is joined with ``=``: a separate argument would not end the list."""
    return [f"--allow-tool={server}({TOOL_NAME})"]


def is_server_name(value: object) -> bool:
    """Whether ``value`` names a card server of any Mobaide session."""
    return isinstance(value, str) and _SERVER_NAME.fullmatch(value) is not None


def _same_dir(left: str, right: str) -> bool:
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))


@functools.cache
def server_args() -> tuple[str, ...]:
    """The interpreter arguments that start the server.

    Always isolated (``-I``): the coding agent starts the server in the
    session folder with its own environment, and neither that folder nor a
    ``PYTHON*`` variable may choose the code that runs. An installed agent
    is then on the path by itself. A source checkout is not (and
    another copy of the package can be), so its folder is named.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(mobaide.__file__)))
    try:
        site_dirs = site.getsitepackages()
    except AttributeError:
        site_dirs = []
    if any(_same_dir(root, site_dir) for site_dir in site_dirs):
        return ("-I", "-m", SERVER_MODULE)
    return ("-I", "-c", _SOURCE_START, root)


def stdio_server(session_id: str) -> dict[str, Any]:
    """The ACP ``mcpServers`` entry for a session: a stdio server that gets
    no variables of its own."""
    return {
        "name": server_name(session_id),
        "command": sys.executable,
        "args": list(server_args()),
        "env": [],
    }
