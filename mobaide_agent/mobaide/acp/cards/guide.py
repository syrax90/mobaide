"""What the coding agent reads about ``show_card``: the tool description
(the guide) and the input schema.

The description carries the whole catalog. The schema repeats it only as far
as every agent can read it, so it is flat on purpose:

* no ``anyOf``, ``$ref`` or type lists. Codex keeps one plain type for each
  schema node and drops the rest, enum values included;
* no property whose name starts with ``@``. The Anthropic API refuses a tool
  whose schema names one, so ``@path`` and ``@accessibility`` are described
  in words and the component objects stay open.

The checker, not the schema, decides what a card may hold.
"""
from __future__ import annotations

import json
from typing import Any

from . import catalog as cat

# One card that uses a container, an input with a start value and a button.
# Shown in the description, and again with each rejection: a model that
# guessed the format gets it right from an example sooner than from errors.
EXAMPLE_CARD: dict[str, Any] = {
    "components": [
        {"id": "root", "component": "Column", "children": ["title", "tests", "pick", "go"]},
        {"id": "title", "component": "Heading", "text": "Test run"},
        {"id": "tests", "component": "Stat", "text": "128", "label": "Passed", "tone": "ok"},
        {
            "id": "pick",
            "component": "ChoicePicker",
            "label": "Next step",
            "options": [
                {"label": "Fix the 2 failures", "value": "fix"},
                {"label": "Open a pull request", "value": "pr"},
            ],
            "value": {"@path": "/next"},
        },
        {"id": "go", "component": "Button", "label": "Continue"},
    ],
    "dataModel": {"next": ["fix"]},
}


def _example_text() -> str:
    """The example with one component on each line."""
    components = ",\n".join(json.dumps(item) for item in EXAMPLE_CARD["components"])
    data_model = json.dumps(EXAMPLE_CARD["dataModel"])
    return f'{{"components": [\n{components}],\n"dataModel": {data_model}}}'


EXAMPLE_TEXT = _example_text()
FORMAT_REMINDER = (
    'The input is {"title": "...", "text": "...", "card": {...}}. An example of "card":\n'
    f"{EXAMPLE_TEXT}\n"
    "The description of the tool lists every block and its fields."
)

# Claude Code cuts the description of a tool that loads at the start to this
# many characters (2,048 before Claude Code 2.1.296: the rules come first).
MAX_DESCRIPTION = 4096

DESCRIPTION = f"""\
Show the user one card: a small native UI in the Mobaide app, next to your answer.

Call this tool without being asked when your answer does one of these:
- It reports results with numbers, like a test run, a build or a benchmark. Also when all is well and the answer is short.
- It offers 2-5 options to pick from, like names, plans or next steps. Do not end with "Which one do you pick?" in text only: put the options in a card.
- It gives a checklist, or needs a few short values from the user.
Call it when you have the facts, before you write the final answer.
Do not use a card for other answers, like a simple question, an explanation or a plain report of a code change.
Do not use a card for an approval or for a question that blocks your work: ask those the normal way.
Keep the main answer in normal text. Show at most one card per answer.
Always give "text": the card as plain text, complete without the card.
A card holds no links, URLs, images or code blocks: put them in your answer.
If the result is an error, fix the card and call the tool again.

Input: "title" (a short name), "text", and "card": {{"components": [...], "dataModel": {{...}}}}.
"components" is a flat list. Each item has "id" (unique; letters, digits and _), "component" (the block) and the fields of the block. One item has the id "{cat.ROOT_ID}". A container names its children by id. Every item is under "{cat.ROOT_ID}", with one parent.

Blocks and their fields:
- Column, Row, List: "children" (a list of ids).
- Card: "child" (one id). A framed group.
- Divider: no fields.
- Heading: "text", "level" (1-3).
- Text: "text" (Markdown: bold, italic, inline code, lists), "variant" ("body" or "caption").
- Stat: "text" (the figure, like "128" or "98%"), "label", "tone".
- Tag: "text", "tone".
- Icon: "name", one of: {", ".join(cat.ICONS)}.
- Button: "label". A tap sends the label and the values of the inputs to you as the next user message.
- ChoicePicker: "label", "options" ({cat.MIN_OPTIONS}-{cat.MAX_OPTIONS} items of {{"label", "value"}}), "variant" ("mutuallyExclusive" for one choice, "multipleSelection" for many), "value".
- CheckBox: "label", "value".
- TextField: "label", "value". One line of text.
"tone" is "neutral", "ok", "warn" or "bad".
The "value" of an input is a binding, {{"@path": "/name"}}, with a different name for each input. "dataModel" is optional and gives start values by name: a list of option values for a ChoicePicker, true or false for a CheckBox, a string for a TextField. A card with inputs needs a Button.
Any block can have "@accessibility": {{"label": "..."}} for screen readers.

Limits: {cat.MAX_COMPONENTS} components, {cat.MAX_DEPTH} levels, {cat.MAX_CHILDREN} children per container, {cat.MAX_BUTTONS} buttons. Characters: {cat.MAX_TITLE} in "title", {cat.MAX_TEXT_VERSION:,} in the top "text", {cat.MAX_LABEL} per label, {cat.MAX_SHORT_TEXT} per Stat or Tag text, {cat.MAX_TEXT_BLOCK:,} per Text, {cat.MAX_TOTAL_TEXT:,} in the whole card, {cat.MAX_NAME} per id.

Example card:
{EXAMPLE_TEXT}"""


def _string(description: str, **extra: Any) -> dict[str, Any]:
    return {"type": "string", "description": description, **extra}


def input_schema() -> dict[str, Any]:
    """The JSON Schema of the tool input (see the module text for its shape)."""
    component = {
        "type": "object",
        "properties": {
            "id": _string(f'Unique. Letters, digits and _. One component has the id "{cat.ROOT_ID}".'),
            "component": _string("The block.", enum=list(cat.BLOCKS)),
            "children": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": cat.MAX_CHILDREN,
                "description": "Column, Row, List: the ids of the children.",
            },
            "child": _string("Card: the id of its one child."),
            "text": _string("Heading, Text, Stat, Tag: the text to show."),
            "level": {"type": "integer", "enum": [1, 2, 3], "description": "Heading."},
            "variant": _string(
                'Text: "body" or "caption". ChoicePicker: "mutuallyExclusive" or "multipleSelection".',
                enum=["body", "caption", "mutuallyExclusive", "multipleSelection"],
            ),
            "name": _string("Icon.", enum=list(cat.ICONS)),
            "label": _string(
                "Button, ChoicePicker, CheckBox, TextField, Stat: the visible label.",
                maxLength=cat.MAX_LABEL,
            ),
            "tone": _string("Stat, Tag.", enum=list(cat.TONES)),
            "options": {
                "type": "array",
                "minItems": cat.MIN_OPTIONS,
                "maxItems": cat.MAX_OPTIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": _string("The visible text of the option."),
                        "value": _string("A short name of the option."),
                    },
                    "required": ["label", "value"],
                },
                "description": "ChoicePicker.",
            },
            "value": {
                "type": "object",
                "description": (
                    "ChoicePicker, CheckBox, TextField: the binding of the input, "
                    '{"@path": "/name"}.'
                ),
            },
        },
        "required": ["id", "component"],
    }
    return {
        "type": "object",
        "properties": {
            "title": _string("A short name of the card.", maxLength=cat.MAX_TITLE),
            "card": {
                "type": "object",
                "properties": {
                    "components": {
                        "type": "array",
                        "items": component,
                        "minItems": 1,
                        "maxItems": cat.MAX_COMPONENTS,
                        "description": "The blocks of the card, as a flat list.",
                    },
                    "dataModel": {
                        "type": "object",
                        "description": "Optional start values of the inputs, by binding name.",
                    },
                },
                "required": ["components"],
            },
            "text": _string(
                "The card as plain text, complete without the card.",
                maxLength=cat.MAX_TEXT_VERSION,
            ),
        },
        "required": ["title", "card", "text"],
    }


def tool_definition() -> dict[str, Any]:
    """The ``tools/list`` entry of ``show_card``."""
    return {
        "name": cat.TOOL_NAME,
        "title": "Show a card",
        "description": DESCRIPTION,
        "inputSchema": input_schema(),
        # The call changes nothing anywhere: in its default mode Codex then
        # runs it without asking.
        "annotations": {
            "title": "Show a card",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        # Claude Code defers MCP tools to its tool search unless the tool
        # says this; a deferred tool is one the model rarely thinks to use.
        "_meta": {"anthropic/alwaysLoad": True},
    }
