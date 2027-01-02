"""What the coding agent reads about ``show_card``: the tool description
(the guide) and the input schema.

The description names every block and its fields. The fixed values, the limits
and what else a field needs are in the schema, next to the field: they do not
all fit in the description. The schema is flat, so that every agent can read
it:

* no ``anyOf``, ``$ref`` or type lists. Codex keeps one plain type for each
  schema node and drops the rest, enum values included;
* one type for each field name, whatever the block: the figure of a Progress
  is ``percent``, because ``value`` is the binding of an input;
* under :data:`MAX_SCHEMA_BYTES`. Codex removes every description from a
  larger one;
* no property whose name starts with ``@``. The Anthropic API refuses a tool
  whose schema names one, so ``@path`` and ``@accessibility`` are described
  in words and the component objects stay open. Antigravity takes an object
  as open only when its schema says so (``open_components``).

The checker, not the schema, decides what a card may hold.
"""
from __future__ import annotations

import json
from typing import Any, get_args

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
    'The input is {"title": "...", "text": "all that the card shows", "card": {...}}. An example of "card":\n'
    f"{EXAMPLE_TEXT}\n"
    "The description of the tool lists every block and its fields."
)

# Claude Code cuts the description of a tool that loads at the start to this
# many characters (2,048 before Claude Code 2.1.296: the rules come first).
MAX_DESCRIPTION = 4096
# Of the input schema as compact JSON.
MAX_SCHEMA_BYTES = 5000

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
Always give "text": all that the card shows, written out: each figure, table row, tab, list item, and each choice with all its options, like "Size: S, M (chosen), L". The user reads it in place of the card: no summary, no "Fill in the form".
A card holds no links, URLs, images or code blocks: put them in your answer.
If the result is an error, fix the card and call the tool again.

Input: "title" (a short name), "text", and "card": {{"components": [...], "dataModel": {{...}}}}.
"components" is a flat list. Each item has "id" (unique; letters, digits and _), "component" (the block) and the fields of the block. One item has the id "{cat.ROOT_ID}". A container names its children by id. Every item is under "{cat.ROOT_ID}", with one parent.

Blocks and their fields (the schema has the fixed values):
- Column, Row, List: "children" (a list of ids).
- Card: "child" (one id). A framed group.
- Tabs: "tabs" ({cat.MIN_TABS}-{cat.MAX_TABS} items of {{"title", "child"}}). Shows one child at a time. No inputs and no Tabs inside.
- Divider: no fields.
- Heading: "text", "level" (1-3).
- Text: "text" (Markdown: bold, italic, inline code, lists), "variant".
- Stat: "text" (the figure, like "128" or "98%"), "label", "tone".
- Progress: "label", "percent" (0-100), "tone". A bar.
- Table: "columns" ({cat.MIN_COLUMNS}-{cat.MAX_COLUMNS} header texts), "rows" (1-{cat.MAX_ROWS} lists of cell texts, one per column).
- Tag: "text", "tone".
- Icon: "name".
- Button: "label", "variant" ("primary" for the main one). A tap sends the label and the values of the inputs to you as the next user message.
- ChoicePicker: "label", "options" ({cat.MIN_OPTIONS}-{cat.MAX_OPTIONS} items of {{"label", "value"}}, up to {cat.MAX_FILTERABLE_OPTIONS} with "filterable": true), "variant" ("multipleSelection" for many choices), "displayStyle", "filterable", "value".
- CheckBox: "label", "value".
- TextField: "label", "variant" ("longText", "number"), "placeholder", "value".
- Slider: "label", "min", "max", "steps", "value". Whole numbers.
- DateTimeInput: "label", "enableDate", "enableTime", "value".
"tone" is "neutral", "ok", "warn" or "bad".
The "value" of an input is a binding, {{"@path": "/name"}}, with a different name for each input. "dataModel" is optional and gives start values by name: a list of option values for a ChoicePicker, true or false for a CheckBox, a string for a TextField, a whole number for a Slider, "2026-01-31", "14:30" or "2026-01-31T14:30" for a DateTimeInput. A card with inputs needs a Button.
Any block can have "@accessibility": {{"label": "..."}} for screen readers.

Limits: {cat.MAX_COMPONENTS} components, {cat.MAX_DEPTH} levels, {cat.MAX_CHILDREN} children per container, {cat.MAX_BUTTONS} buttons. Characters: {cat.MAX_TITLE} in "title", {cat.MAX_TEXT_VERSION:,} in the top "text", {cat.MAX_LABEL} per label, {cat.MAX_SHORT_TEXT} per Stat text, Tag or tab title, {cat.MAX_CELL} per table cell, {cat.MAX_TEXT_BLOCK:,} per Text, {cat.MAX_TOTAL_TEXT:,} in the whole card, {cat.MAX_NAME} per id.

Example card:
{EXAMPLE_TEXT}"""


_LEAD, _, _RULES = DESCRIPTION.partition("\n\n")
# Junie tells its model about subagents and skills next to the tools. Asked for
# "a card", the model then looked for a card feature of Junie: it gave the task
# to a subagent or wrote a Markdown table. Junie puts no limit on a description,
# and its tool filter sees only the start of it.
JUNIE_DESCRIPTION = f"""\
{_LEAD}

When the user asks for a card, or for something "in a card" or "with a card", they mean this tool. Call it yourself, as your first step. Do not hand the card to a subagent, do not look for documentation, skills or files about cards, and do not write the card as Markdown text: the schema below is all you need.

{_RULES}"""


def _string(description: str, **extra: Any) -> dict[str, Any]:
    return {"type": "string", "description": description, **extra}


def _values(*names: Any) -> list[str]:
    """The fixed values of several ``Literal`` types, in order."""
    return [value for name in names for value in get_args(name)]


def input_schema(*, open_components: bool = False) -> dict[str, Any]:
    """The JSON Schema of the tool input (see the module text for its shape)."""
    component: dict[str, Any] = {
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
            "tabs": {
                "type": "array",
                "minItems": cat.MIN_TABS,
                "maxItems": cat.MAX_TABS,
                "items": {
                    "type": "object",
                    "properties": {
                        "title": _string("The visible title of the tab.", maxLength=cat.MAX_SHORT_TEXT),
                        "child": _string("The id of the block it shows."),
                    },
                    "required": ["title", "child"],
                },
                "description": "Tabs.",
            },
            "text": _string("Heading, Text, Stat, Tag: the text to show."),
            "level": {"type": "integer", "enum": [1, 2, 3], "description": "Heading."},
            "variant": _string(
                'Text: "body" (default) or "caption". '
                'Button: "default" or "primary", at most one primary in a card. '
                'ChoicePicker: "mutuallyExclusive" (default, one choice) or "multipleSelection". '
                'TextField: "shortText" (default, one line), "longText" (many lines) or "number".',
                enum=_values(cat.TextVariant, cat.ButtonVariant, cat.ChoiceVariant, cat.FieldVariant),
            ),
            "name": _string("Icon.", enum=list(cat.ICONS)),
            "label": _string(
                "Button, Stat, Progress and every input: the visible label.",
                maxLength=cat.MAX_LABEL,
            ),
            "tone": _string("Stat, Tag, Progress.", enum=list(cat.TONES)),
            "percent": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Progress: the figure, a whole number.",
            },
            "columns": {
                "type": "array",
                "minItems": cat.MIN_COLUMNS,
                "maxItems": cat.MAX_COLUMNS,
                "items": {"type": "string", "maxLength": cat.MAX_CELL},
                "description": "Table: the header texts.",
            },
            "rows": {
                "type": "array",
                "minItems": 1,
                "maxItems": cat.MAX_ROWS,
                "items": {"type": "array", "items": {"type": "string", "maxLength": cat.MAX_CELL}},
                "description": "Table: each row has one cell per column. Plain text on one line; a cell can be empty.",
            },
            "options": {
                "type": "array",
                "minItems": cat.MIN_OPTIONS,
                "maxItems": cat.MAX_FILTERABLE_OPTIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "label": _string("The visible text of the option."),
                        "value": _string("A short name of the option."),
                    },
                    "required": ["label", "value"],
                },
                "description": f'ChoicePicker. More than {cat.MAX_OPTIONS} need "filterable": true.',
            },
            "displayStyle": _string(
                'ChoicePicker: "checkbox" (default) is a list, "chips" is compact.',
                enum=_values(cat.ChoiceStyle),
            ),
            "filterable": {
                "type": "boolean",
                "description": "ChoicePicker: adds a search field above the options.",
            },
            "placeholder": _string("TextField: a hint in the empty field.", maxLength=cat.MAX_LABEL),
            "min": {"type": "integer", "description": "Slider: the lowest value. Default 0."},
            "max": {"type": "integer", "description": "Slider: the highest value."},
            "steps": {
                "type": "integer",
                "minimum": 1,
                "maximum": cat.MAX_STEPS,
                "description": (
                    'Slider: the number of equal parts between "min" and "max". It must divide the '
                    f"range evenly. Needed for a range wider than {cat.MAX_STEPS}; without it, each "
                    "whole number is a stop."
                ),
            },
            "enableDate": {"type": "boolean", "description": "DateTimeInput: asks for a date."},
            "enableTime": {
                "type": "boolean",
                "description": "DateTimeInput: asks for a time. One of the two or both must be true.",
            },
            "value": {
                "type": "object",
                "description": 'Every input: its binding, {"@path": "/name"}.',
            },
        },
        "required": ["id", "component"],
    }
    if open_components:
        component["additionalProperties"] = True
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
                "All that the card shows, as plain text in place of the card: each figure, table row, "
                'tab, list item and input, and all options of a choice. Like "128 passed. Next step: '
                'Fix the 2 failures (chosen), Open a pull request."',
                maxLength=cat.MAX_TEXT_VERSION,
            ),
        },
        "required": ["title", "card", "text"],
    }


def tool_definition(
    description: str = DESCRIPTION, *, open_components: bool = False
) -> dict[str, Any]:
    """The ``tools/list`` entry of ``show_card``."""
    return {
        "name": cat.TOOL_NAME,
        "title": "Show a card",
        "description": description,
        "inputSchema": input_schema(open_components=open_components),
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
        # Without its own key, Antigravity's model first reads the description
        # from a file: one more step in the chat.
        "_meta": {"anthropic/alwaysLoad": True, "antigravity/alwaysLoad": True},
    }
