"""Python arm of the rich-answer card fixtures shared with the clients.

Every card in ``frames/chat_frames.json`` and ``cards/actions.json`` is in the
form the agent sends: the checker's output for that card, defaults filled
in. The older cards lack the defaults of the options that came later: they
stay as they are, because a client must still draw them.
``events_card_unknown_fields`` is left out on purpose: it holds keys that
only a newer agent would send, which clients must ignore. Each action text of
``actions.json`` follows the action message rule of PROTOCOL.md ("Rich
answers (cards)"), worked out here from the rule itself.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from mobaide.acp.cards.checker import check_show_card

_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "protocol_fixtures"
_FRAMES = json.loads((_FIXTURES / "frames" / "chat_frames.json").read_text(encoding="utf-8"))
_ACTIONS = json.loads((_FIXTURES / "cards" / "actions.json").read_text(encoding="utf-8"))["cases"]
_CLIENT_ONLY = {"events_card_unknown_fields"}
_INPUTS = ("CheckBox", "ChoicePicker", "TextField", "Slider", "DateTimeInput")
# The cards from before these options, and the defaults the agent now adds to them.
_OLDER_CARDS = {
    "events_card",
    "snapshot_card_replayed",
    "actions:edited_values",
    "actions:start_values",
    "actions:nothing_chosen",
    "actions:tree_order_and_option_order",
    "actions:cut_to_4000_code_points",
}
_LATER_DEFAULTS: dict[str, dict[str, Any]] = {
    "Button": {"variant": "default"},
    "ChoicePicker": {"displayStyle": "checkbox", "filterable": False},
    "TextField": {"variant": "shortText"},
}
_MAX_ACTION_TEXT = 4000


def _items(frame: dict[str, Any]) -> list[dict[str, Any]]:
    if frame["t"] == "snapshot":
        return frame["items"]
    return [ev["item"] for ev in frame.get("events", []) if ev["type"] == "item"]


def _frame_cards() -> list[Any]:
    cards = [
        pytest.param(item["card"], item["content"][0]["text"], id=case["name"])
        for case in _FRAMES["server"]
        if case["name"] not in _CLIENT_ONLY
        for item in _items(case["frame"])
        if "card" in item
    ]
    assert cards
    return cards


def _action_cards() -> list[Any]:
    return [pytest.param(case["card"], case["card"]["title"], id=f"actions:{case['name']}") for case in _ACTIONS]


@pytest.mark.parametrize(("card", "text"), [*_frame_cards(), *_action_cards()])
def test_a_fixture_card_is_what_the_check_sends(
    card: dict[str, Any], text: str, request: pytest.FixtureRequest
) -> None:
    check = check_show_card(_call(card, text))

    assert check.ok, check.errors
    expected = card
    if request.node.callspec.id in _OLDER_CARDS:
        blocks = [{**_LATER_DEFAULTS.get(block["component"], {}), **block} for block in card["components"]]
        assert blocks != card["components"]
        expected = {**card, "components": blocks}
    assert {"version": "1.0", "catalogId": "mobaide.com:cards.v1", "title": check.title, **check.card} == expected


def test_the_text_of_the_fullest_card_is_exactly_at_the_limit() -> None:
    """It has text in each field of the newer blocks. The clients add the same
    character, so a client that counts a field in another way fails there."""
    [card] = [case["card"] for case in _ACTIONS if case["name"] == "text_at_the_limit_of_8000"]
    blocks = [{**block, "label": "Send!"} if block["id"] == "send" else block for block in card["components"]]

    check = check_show_card(_call({**card, "components": blocks}, "The card as text."))

    assert len(check.errors) == 1
    assert check.errors[0].startswith("card: has more than 8,000 characters")


def _call(card: dict[str, Any], text: str) -> dict[str, Any]:
    return {
        "title": card["title"],
        "text": text,
        "card": {"components": card["components"], "dataModel": card["dataModel"]},
    }


def _action_text(card: dict[str, Any], values: dict[str, Any], button: str) -> str:
    blocks = {block["id"]: block for block in card["components"]}
    state = {**card["dataModel"], **values}
    lines = [blocks[button]["label"]]

    def visit(block_id: str) -> None:
        block = blocks[block_id]
        if block["component"] in _INPUTS:
            value = state.get(block["value"]["@path"].removeprefix("/"))
            label = block["label"]
            if block["component"] == "CheckBox":
                lines.append(f"{label}: {'Yes' if value is True else 'No'}")
            elif block["component"] == "ChoicePicker":
                chosen = [option["label"] for option in block["options"] if option["value"] in (value or [])]
                lines.append(f"{label}: {', '.join(chosen) or 'None'}")
            elif block["component"] == "Slider":
                lines.append(f"{label}: {block['min'] if value is None else value}")
            else:
                text = re.sub(r"\r\n|\r|\n", " ", value or "").strip()
                if text:
                    lines.append(f"{label}: {text}")
        tabs = [tab["child"] for tab in block.get("tabs", [])]
        for child in [*block.get("children", []), *([block["child"]] if "child" in block else []), *tabs]:
            visit(child)

    visit("root")
    return "\n".join(lines)[:_MAX_ACTION_TEXT]


@pytest.mark.parametrize("case", _ACTIONS, ids=[case["name"] for case in _ACTIONS])
def test_the_action_text_follows_the_rule(case: dict[str, Any]) -> None:
    assert _action_text(case["card"], case["values"], case["button"]) == case["text"]
