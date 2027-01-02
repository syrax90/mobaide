"""``show_card`` calls on the chat timeline.

A coding agent reports a card call like any tool call; its
:class:`~.forms.CardForm` tells which calls are one. While the call runs, its
input can still be partial, so the item shows no card. At its end the input is
checked again (the card is model output, and the tool server's verdict reaches
the PC only through the coding agent), and a card that passes goes on the tool
item as ``card``. The item's text content is the text version of the card,
which clients that know no cards show.

The checker loads at the first finished call or the first request about one:
until then this module needs only the standard library.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import catalog as cat
from .forms import CardCall, CardForm

CARD_TITLE = "Show card"
NOT_SHOWN_TEXT = "The card was not shown"
_TITLE_MAX = 200


def card_call(
    form: CardForm | None, update: Mapping[str, Any], known: CardCall | None
) -> CardCall | None:
    """The card call that a ``tool_call`` or ``tool_call_update`` reports,
    with its latest input. ``known`` is what the earlier updates of the same
    tool call said: a later update can name neither the tool nor the server."""
    if form is None:
        return None
    call = known
    if call is None:
        server = form.server(update)
        if server is None:
            return None
        call = CardCall(server)
    if form.nested(update):
        call.nested = True
        call.owner = form.owner(update) or call.owner
    arguments = form.arguments(update)
    # OpenCode 1 asks with an empty input, and its request can be handled after
    # the update that has the input: requests run in a task of their own.
    if arguments or call.arguments is None:
        call.arguments = arguments
    return call


def _titled(call: CardCall, title: str) -> str:
    """The item's title: a subagent's name comes before it, as in the title
    of its other tool calls."""
    return f"{call.owner}: {title}"[:_TITLE_MAX] if call.owner else title


def show_running(item: dict[str, Any], call: CardCall) -> None:
    """A card call that still runs. Run after each ``merge_tool_update``,
    which puts back the agent's title (``<server>: show_card``) and the
    raw input, the card as JSON (Cursor's request has it as content)."""
    item["title"] = _titled(call, CARD_TITLE)
    item["kind"] = "other"
    item["subtitle"] = None
    item["input"] = None
    item["content"] = []


def request_content(call: CardCall) -> list[dict[str, Any]]:
    """What a permission request for a card call shows: the card's text
    version, as the item of the running call shows nothing."""
    from .checker import check_show_card

    text = check_show_card(call.arguments).text
    return [{"type": "text", "text": text}] if text is not None else []


def show_result(item: dict[str, Any], call: CardCall, *, as_card: bool) -> None:
    """A card call that ended. ``as_card``: it completed in the
    conversation's own session. A failed call, a call that fails the check
    and a subagent's call show the text version alone, or the reasons when
    the text version fails its own check."""
    as_card = as_card and not call.nested
    from .checker import check_show_card, json_size

    check = check_show_card(call.arguments)
    show_running(item, call)
    item.pop("card", None)
    if item["status"] == "completed" and not check.ok:
        # Junie ends a card that the tool refused like one it accepted.
        item["status"] = "failed"
    item["title"] = _titled(call, check.title or CARD_TITLE)
    if check.text is not None:
        text = check.text
    elif call.arguments:
        text = "\n".join([f"{NOT_SHOWN_TEXT}:", *(f"- {reason}" for reason in check.errors)])
    else:
        # Mostly a call that the user stopped before the model wrote its input.
        text = f"{NOT_SHOWN_TEXT}."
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
