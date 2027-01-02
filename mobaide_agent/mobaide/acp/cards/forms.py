"""How each coding agent reports a ``show_card`` call and asks to run one.

ACP has no fields for the server and the name of an MCP tool: every agent puts
them in a place of its own. One :class:`CardForm` per agent knows that place.

A card server of any session counts: a forked or continued chat replays its
calls under the server name they had then. Only a permission request must name
the server that this session lent.

Only the standard library at the top: the session imports this module, and the
checker loads pydantic.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..wake import COPILOT_META, OPENCODE_CHILD_META
from . import lend
from .catalog import INPUT_FIELDS, TOOL_NAME

_CLAUDE_TOOL = re.compile(rf"mcp__({lend.SERVER_NAME_PATTERN})__{TOOL_NAME}")
_ANTIGRAVITY_TOOL = re.compile(rf"mcp_({lend.SERVER_NAME_PATTERN})_{TOOL_NAME}")
_COPILOT_TITLE = re.compile(rf"({lend.SERVER_NAME_PATTERN})-{TOOL_NAME}")
_OPENCODE_TOOL = re.compile(rf"({lend.SERVER_NAME_PATTERN})_{TOOL_NAME}")
_JUNIE_TOOL = re.compile(rf"({lend.SERVER_NAME_PATTERN})/{TOOL_NAME}")
# The title of the tool call that is a subagent of Junie.
_JUNIE_SUBAGENT = re.compile(r"Subagent \S")
# Antigravity's own tool for the MCP tools that it does not load at the start.
_ANTIGRAVITY_MCP_TOOL = "call_mcp_tool"


@dataclass
class CardCall:
    """A card call in flight: its server and the latest input the agent
    reported (None until one came)."""

    server: str
    arguments: Any = None
    # A subagent's call that the agent reports in the parent's own stream.
    nested: bool = False
    # The name of that subagent, when the agent gives one.
    owner: str | None = None


class CardForm:
    """The form of one agent. ``update`` is a ``tool_call`` or a
    ``tool_call_update``, or the ``toolCall`` of a permission request."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        """The card server whose ``show_card`` the update names. None for
        another tool, and for an update that names none: the later updates of
        a call often do not."""
        raise NotImplementedError

    def arguments(self, update: Mapping[str, Any]) -> Any:
        """The tool input that an update of a card call holds, or None."""
        return update.get("rawInput")

    def nested(self, update: Mapping[str, Any]) -> bool:
        """Whether the update marks the call as a subagent's."""
        return False

    def owner(self, update: Mapping[str, Any]) -> str | None:
        """The name of the subagent that a nested call belongs to, when the
        mark of the call holds it."""
        return None

    def subagent_works(self, running: Iterable[Mapping[str, Any]]) -> bool:
        """Whether one of the tool items that run now is a subagent whose
        calls come unmarked in the same stream: a card call that starts
        meanwhile is then the subagent's."""
        return False

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        """Whether a ``session/request_permission`` surely asks to run
        ``show_card`` of ``server``, the one this session lent, for the
        conversation itself. ``known`` is the card call that the updates
        before the request reported under its tool call id. A title is never
        enough: an agent that gives nothing better keeps this answer, and the
        user decides."""
        return False


class ClaudeForm(CardForm):
    """claude-agent-acp: the tool name ``mcp__<server>__show_card`` in
    ``name`` or ``_meta.claudeCode.toolName``, and the input alone."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        claude = self._meta(update)
        return _server_in(_CLAUDE_TOOL, update.get("name")) or _server_in(
            _CLAUDE_TOOL, claude.get("toolName")
        )

    def nested(self, update: Mapping[str, Any]) -> bool:
        return bool(self._meta(update).get("parentToolUseId"))

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        call = _mapping(params.get("toolCall"))
        claude = self._meta(call)
        return (
            claude.get("toolName") == lend.claude_tool_name(server)
            and _mapping(claude.get("mcpServer")).get("name") == server
            and not self.nested(call)
        )

    @staticmethod
    def _meta(update: Mapping[str, Any]) -> Mapping[str, Any]:
        return _mapping(_mapping(update.get("_meta")).get("claudeCode"))


class CodexForm(CardForm):
    """codex-acp: ``rawInput`` ``{server, tool, arguments}``. Its request
    marks an MCP approval in ``_meta`` and names only the tool call."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        return _named_server(update, "server", "tool")

    def arguments(self, update: Mapping[str, Any]) -> Any:
        return _mapping(update.get("rawInput")).get("arguments")

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        if _mapping(params.get("_meta")).get("is_mcp_tool_approval") is not True:
            return False
        named = known.server if known is not None else self.server(_mapping(params.get("toolCall")))
        return named == server


class CursorForm(CardForm):
    """Cursor: ``rawInput`` ``{providerIdentifier, toolName, args}``, from
    the second update on. Its request names the tool in the title alone, but
    it has the id of the call reported before. A subagent's request has an id
    that no update named."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        return _named_server(update, "providerIdentifier", "toolName")

    def arguments(self, update: Mapping[str, Any]) -> Any:
        return _mapping(update.get("rawInput")).get("args")

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        call = _mapping(params.get("toolCall"))
        if call.get("rawInput") and self.server(call) != server:
            return False
        return known is not None and known.server == server


class AntigravityForm(CardForm):
    """Antigravity: the tool name ``mcp_<server>_show_card`` and the input.
    A version that does not load the tool at the start calls it through
    ``call_mcp_tool`` ``{ServerName, ToolName, Arguments}``. Every update and
    the request repeat both."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        if update.get("name") == _ANTIGRAVITY_MCP_TOOL:
            return _named_server(update, "ServerName", "ToolName")
        return _server_in(_ANTIGRAVITY_TOOL, update.get("name"))

    def arguments(self, update: Mapping[str, Any]) -> Any:
        raw = update.get("rawInput")
        if not isinstance(raw, Mapping):
            return raw
        if update.get("name") == _ANTIGRAVITY_MCP_TOOL:
            return raw.get("Arguments")
        # The model also fills in fields for Antigravity itself
        # (``toolSummary``), which never reach the tool.
        return {key: value for key, value in raw.items() if key in INPUT_FIELDS}

    def nested(self, update: Mapping[str, Any]) -> bool:
        # ``<the subagent's conversation id>:<call id>``.
        return ":" in str(update.get("toolCallId"))

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        call = _mapping(params.get("toolCall"))
        return (
            self.server(call) == server
            and known is not None
            and known.server == server
            and not known.nested
        )


class CopilotForm(CardForm):
    """GitHub Copilot: only the title of the first update names the tool, as
    ``<server>-show_card``. That is no proof, so the kind and the input must
    fit too, or a command could hide behind a card; and a request is always the
    user's to answer. Mobaide starts Copilot with a rule for the tool instead
    (:func:`.lend.copilot_allow_args`), so no request comes."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        return _titled_server(_COPILOT_TITLE, update)

    def nested(self, update: Mapping[str, Any]) -> bool:
        return bool(_mapping(_mapping(update.get("_meta")).get(COPILOT_META)).get("agentId"))


class PiForm(CardForm):
    """Pi through Mobaide's bridge: the tool name in ``name``, which Pi
    builds as Claude Code does, and the input alone. Pi never asks."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        return _server_in(_CLAUDE_TOOL, update.get("name"))


class OpenCodeForm(CardForm):
    """OpenCode 2: the tool name ``<server>_show_card`` in ``name`` of the
    first update and of the request, and the input alone. OpenCode 1 has the
    name in the title only, which is no proof (see :class:`CopilotForm`): its
    request, which comes when a rule of the user asks, is the user's."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        if "name" in update:
            return _server_in(_OPENCODE_TOOL, update["name"])
        return _titled_server(_OPENCODE_TOOL, update)

    def nested(self, update: Mapping[str, Any]) -> bool:
        return bool(_mapping(update.get("_meta")).get(OPENCODE_CHILD_META))

    def owner(self, update: Mapping[str, Any]) -> str | None:
        title = _mapping(_mapping(update.get("_meta")).get(OPENCODE_CHILD_META)).get("title")
        return " ".join(title.split()) or None if isinstance(title, str) else None

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        call = _mapping(params.get("toolCall"))
        return (
            _server_in(_OPENCODE_TOOL, call.get("name")) == server
            and not self.nested(call)
            and not (known is not None and known.nested)
        )


class JunieForm(CardForm):
    """Junie: the title ``<server>/show_card`` of a call that
    ``_meta.is_mcp_tool_call`` marks, in every update and in the request. The
    input is JSON text in ``content``, which a short summary replaces at the
    end. A replay holds the summary alone (see :mod:`..junie_transcript`)."""

    def server(self, update: Mapping[str, Any]) -> str | None:
        if _mapping(update.get("_meta")).get("is_mcp_tool_call") is not True:
            return None
        return junie_card_server(update.get("title"))

    def arguments(self, update: Mapping[str, Any]) -> Any:
        if update.get("status") in ("completed", "failed"):
            return None
        content = update.get("content")
        first = content[0] if isinstance(content, list) and content else None
        return junie_input(_mapping(_mapping(first).get("content")).get("text"))

    def subagent_works(self, running: Iterable[Mapping[str, Any]]) -> bool:
        return any(
            item.get("kind") == "think" and _JUNIE_SUBAGENT.match(str(item.get("title")))
            for item in running
        )

    def allows(self, params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
        call = _mapping(params.get("toolCall"))
        if self.server(call) != server or known is None or known.server != server or known.nested:
            return False
        from .checker import check_show_card

        return check_show_card(self.arguments(call)).ok


CLAUDE = ClaudeForm()
CODEX = CodexForm()
CURSOR = CursorForm()
ANTIGRAVITY = AntigravityForm()
COPILOT = CopilotForm()
PI = PiForm()
OPENCODE = OpenCodeForm()
JUNIE = JunieForm()


def junie_card_server(tool: Any) -> str | None:
    """The card server in a tool name as Junie writes it."""
    return _server_in(_JUNIE_TOOL, tool)


def junie_input(text: Any) -> dict[str, Any] | None:
    """The tool input in Junie's JSON text; None for text that is cut or is
    not a JSON object."""
    if not isinstance(text, str):
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _server_in(pattern: re.Pattern[str], value: Any) -> str | None:
    match = pattern.fullmatch(value) if isinstance(value, str) else None
    return match.group(1) if match is not None else None


def _titled_server(pattern: re.Pattern[str], update: Mapping[str, Any]) -> str | None:
    """The card server that only the title of an update names: the kind and
    the input must fit a card call too."""
    raw = update.get("rawInput")
    if update.get("kind") != "other" or not isinstance(raw, Mapping):
        return None
    if "card" not in raw or not raw.keys() <= set(INPUT_FIELDS):
        return None
    return _server_in(pattern, update.get("title"))


def _named_server(update: Mapping[str, Any], server_key: str, tool_key: str) -> str | None:
    """The card server in a ``rawInput`` that names the server and the tool."""
    raw = _mapping(update.get("rawInput"))
    server = raw.get(server_key)
    return server if raw.get(tool_key) == TOOL_NAME and lend.is_server_name(server) else None
