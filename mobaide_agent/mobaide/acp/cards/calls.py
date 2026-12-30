"""``show_card`` calls on the chat timeline.

A coding agent reports a card call like any tool call. It is known by the
tool name and by a server name of the ``mobaide_cards_`` form, of any
session: a forked or continued chat replays its calls under the server name
they had then. While the call runs, its input can still be partial, so the
item shows no card. At its end the input is checked again (the card is model
output, and the tool server's verdict reaches the PC only through the coding
agent), and a card that passes goes on the tool item as ``card``. The item's
text content is the text version of the card, which clients that know no
cards show.

The checker loads at the first finished call: until then this module needs
only the standard library.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import catalog as cat
from . import lend

CARD_TITLE = "Show card"
NOT_SHOWN_TEXT = "The card was not shown:"


@dataclass
class CardCall:
    """A card call in flight: its server and the latest input the agent
    reported (None until one came)."""

    server: str
    # codex-acp reports the input as ``{server, tool, arguments}``,
    # claude-agent-acp as the arguments alone.
    wrapped: bool
    arguments: Any = None
    # A Claude subagent's call that the adapter flattened into the parent
    # stream (``_meta.claudeCode.parentToolUseId``).
    nested: bool = False


def card_call(update: Mapping[str, Any], known: CardCall | None) -> CardCall | None:
    """The card call that a ``tool_call`` or ``tool_call_update`` reports,
    with its latest input. ``known`` is what the earlier updates of the same
    tool call said: a later update names neither the tool nor the server."""
    raw = update.get("rawInput")
    call = known or _claude_call(update) or _codex_call(raw)
    if call is None:
        return None
    meta = update.get("_meta")
    claude = meta.get("claudeCode") if isinstance(meta, Mapping) else None
    if isinstance(claude, Mapping) and claude.get("parentToolUseId"):
        call.nested = True
    if raw is None:
        return call
    if not call.wrapped:
        call.arguments = raw
    elif isinstance(raw, Mapping) and "arguments" in raw:
        call.arguments = raw["arguments"]
    return call


def _claude_call(update: Mapping[str, Any]) -> CardCall | None:
    meta = update.get("_meta")
    claude = meta.get("claudeCode") if isinstance(meta, Mapping) else None
    names = [update.get("name")]
    if isinstance(claude, Mapping):
        names.append(claude.get("toolName"))
    for name in names:
        server = lend.server_of_claude_tool(name)
        if server is not None:
            return CardCall(server, wrapped=False)
    return None


def _codex_call(raw: Any) -> CardCall | None:
    if (
        isinstance(raw, Mapping)
        and raw.get("tool") == cat.TOOL_NAME
        and lend.is_server_name(raw.get("server"))
    ):
        return CardCall(raw["server"], wrapped=True)
    return None


def show_running(item: dict[str, Any]) -> None:
    """A card call that still runs. Run after each ``merge_tool_update``,
    which puts back the agent's title (``<server>: show_card``) and the
    raw input, the card as JSON."""
    item["title"] = CARD_TITLE
    item["kind"] = "other"
    item["subtitle"] = None
    item["input"] = None


def show_result(item: dict[str, Any], call: CardCall, *, as_card: bool) -> None:
    """A card call that ended. ``as_card``: it completed in the
    conversation's own session. A failed call, a call that fails the check
    and a subagent's call show the text version alone, or the reasons when
    the text version fails its own check."""
    as_card = as_card and not call.nested
    from .checker import check_show_card, json_size

    check = check_show_card(call.arguments)
    show_running(item)
    item.pop("card", None)
    item["title"] = check.title or CARD_TITLE
    if check.text is not None:
        text = check.text
    else:
        text = "\n".join([NOT_SHOWN_TEXT, *(f"- {reason}" for reason in check.errors)])
    item["content"] = [{"type": "text", "text": text}]
    if as_card and check.card is not None:
        card = {
            "version": cat.A2UI_VERSION,
            "catalogId": cat.CATALOG_ID,
            "title": check.title,
            **check.card,
        }
        # The defaults the check fills in can push a card that was just
        # under the input limit over it: the wire contract caps the card.
        if json_size(card) <= cat.MAX_INPUT_BYTES:
            item["card"] = card


def asks_for_card(params: Mapping[str, Any], server: str, known: CardCall | None) -> bool:
    """Whether a ``session/request_permission`` asks to run ``show_card`` of
    ``server``, the server that this session lent. claude-agent-acp names
    the tool and its server in ``toolCall._meta.claudeCode``; codex-acp marks
    an MCP approval in ``_meta`` and names only the tool call it reported
    before (``known``). A request of a Claude subagent carries
    ``parentToolUseId``."""
    raw_call = params.get("toolCall")
    tool_call: Mapping[str, Any] = raw_call if isinstance(raw_call, Mapping) else {}
    call_meta = tool_call.get("_meta")
    claude = call_meta.get("claudeCode") if isinstance(call_meta, Mapping) else None
    if isinstance(claude, Mapping):
        mcp_server = claude.get("mcpServer")
        return (
            claude.get("toolName") == lend.claude_tool_name(server)
            and isinstance(mcp_server, Mapping)
            and mcp_server.get("name") == server
            and not claude.get("parentToolUseId")
        )
    meta = params.get("_meta")
    if not (isinstance(meta, Mapping) and meta.get("is_mcp_tool_approval") is True):
        return False
    reported = known or _codex_call(tool_call.get("rawInput"))
    return reported is not None and reported.wrapped and reported.server == server
