"""Decides whether one ``show_card`` call may be shown as a card.

A card is model output: the check is the guard, and it runs where the card
arrives (in the tool server, so the model gets its errors back) and again
where the card is shown. Every reason is one short line that starts with the
component id (or ``title``, ``text``, ``card``, ``dataModel``,
``input``), so that the model can fix the card in one more call.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from . import catalog as cat
from .models import (
    BLOCK_MODELS,
    Block,
    Button,
    CheckBox,
    ChoicePicker,
    DateTimeInput,
    Heading,
    Input,
    Progress,
    Slider,
    Stat,
    Table,
    Tabs,
    Tag,
    Text,
    TextField,
    block_fields,
    children_of,
    is_name,
    without_format_marks,
)

_CARD_FIELDS = ("components", "dataModel")
_ACCESSIBILITY = "@accessibility"
# Gemini models often write the quotes of this key as a part of its name.
_QUOTED_ACCESSIBILITY = f'"{_ACCESSIBILITY}"'
# A2UI function calls: ``{"@call": ...}`` in v1.0 (``{"call": ...}`` before
# it), and ``functionCall`` in a Button action.
_FUNCTION_KEYS = frozenset({"@call", "call", "functionCall"})
# A scheme with "//", a "www." host, or a scheme that needs no "//". No word
# boundary before the scheme: "_https://x_" (Markdown italic) is a link too.
# The letters before a host are ASCII, or a dotless i would hide "www." here
# and nowhere else.
_URL = re.compile(
    r"[a-z][a-z0-9+.\-]{1,31}://"
    r"|(?<!(?a:[a-z]))www\.[a-z0-9\-]"
    r"|(?<!(?a:[a-z]))(?:mailto|javascript|vbscript):\S"
    r"|(?<!(?a:[a-z]))data:[a-z]+/[a-z0-9.+\-]+[;,]",
    re.IGNORECASE,
)
# Control characters but tab, line feed and carriage return; the Unicode line
# and paragraph separators; the bidi overrides and isolates, which can reorder
# the words on a button; lone surrogates, which no client can draw; and the
# tag characters, which are invisible and would travel in a tapped label.
_UNSAFE = re.compile(
    "[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff"
    "\U000e0000-\U000e007f]"
)
_DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
# The one form of a DateTimeInput value, by (enableDate, enableTime).
_DATE_TIME_FORMS = {
    (True, False): (re.compile(_DATE), "YYYY-MM-DD"),
    (False, True): (re.compile(_TIME), "HH:mm"),
    (True, True): (re.compile(f"{_DATE}T{_TIME}"), "YYYY-MM-DDTHH:mm"),
}
_URL_REASON = "has a URL. A card cannot hold links: put them in your answer"
_UNSAFE_REASON = "has a control or hidden character"
_SHOWN_MAX = 40


@dataclass(frozen=True)
class CardCheck:
    """The result of :func:`check_show_card`.

    ``card`` is the checked card, with every default written out:
    ``{"components": [...], "dataModel": {...}}``. It is set only when
    ``errors`` is empty. ``title`` and ``text`` are set whenever they
    passed their own checks, so a rejected call can still show its text.
    """

    errors: tuple[str, ...]
    title: str | None = None
    text: str | None = None
    card: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


class _Errors:
    """At most :data:`catalog.MAX_ERRORS` reasons, each once."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, where: str, reason: str) -> None:
        line = f"{where}: {reason}"
        if len(self.lines) < cat.MAX_ERRORS and line not in self.lines:
            self.lines.append(line)

    def __bool__(self) -> bool:
        return bool(self.lines)


def check_show_card(arguments: Any) -> CardCheck:
    """Check the input of one ``show_card`` call: ``title``, ``card``, ``text``."""
    if not isinstance(arguments, dict):
        return CardCheck(("input: must be an object with title, card and text",))
    # Before anything reads the card: the size bounds all the work below.
    if json_size(arguments) > cat.MAX_INPUT_BYTES:
        limit = cat.MAX_INPUT_BYTES // 1024
        return CardCheck((f"input: is larger than {limit} KB of JSON. Make the card smaller",))
    errors = _Errors()
    for key in arguments:
        if key not in cat.INPUT_FIELDS:
            errors.add("input", f'unknown field "{_shown(key)}"')
    title = _top_text(arguments, "title", cat.MAX_TITLE, errors, one_line=True)
    text = _top_text(arguments, "text", cat.MAX_TEXT_VERSION, errors, one_line=False)
    card = _check_card(arguments, errors)
    if errors:
        return CardCheck(tuple(errors.lines), title=title, text=text)
    return CardCheck((), title=title, text=text, card=card)


def json_size(value: Any) -> int:
    """Bytes of ``value`` as compact JSON in UTF-8, the measure of every card
    limit; past the limit when it is no JSON."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return len(encoded.encode("utf-8", "surrogatepass"))
    except (TypeError, ValueError, RecursionError):
        return cat.MAX_INPUT_BYTES + 1


def _shown(value: object) -> str:
    """A model-chosen name, safe and short enough for an error line."""
    text = _UNSAFE.sub("?", str(value)).replace("\n", " ")
    return text if len(text) <= _SHOWN_MAX else text[:_SHOWN_MAX] + "…"


def _strings(value: Any) -> Iterator[str]:
    """Every string value inside a JSON value. Not recursive: the nesting of
    model output has no bound but the input size."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _has_function(value: Any) -> bool:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if not _FUNCTION_KEYS.isdisjoint(item):
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _unsafe_reason(value: Any) -> str | None:
    """Why the strings in a JSON value may not be shown, or None."""
    for text in _strings(value):
        if _UNSAFE.search(text):
            return _UNSAFE_REASON
        if _URL.search(without_format_marks(text)):
            return _URL_REASON
    return None


def _top_text(
    arguments: dict[str, Any], key: str, limit: int, errors: _Errors, *, one_line: bool
) -> str | None:
    if key not in arguments:
        errors.add(key, "is missing")
        return None
    value = arguments[key]
    if not isinstance(value, str):
        errors.add(key, "must be a string")
        return None
    reason = _unsafe_reason(value)
    if reason is None and not without_format_marks(value).strip():
        reason = "must not be empty"
    if reason is None and len(value) > limit:
        reason = f"is longer than {limit:,} characters"
    if reason is None and one_line and ("\n" in value or "\r" in value):
        reason = "must be one line"
    if reason is not None:
        errors.add(key, reason)
        return None
    return value


def _check_card(arguments: dict[str, Any], errors: _Errors) -> dict[str, Any] | None:
    if "card" not in arguments:
        errors.add("card", "is missing")
        return None
    raw = arguments["card"]
    if not isinstance(raw, dict):
        hint = ", not JSON in a string" if isinstance(raw, str) else ""
        errors.add("card", f'must be an object like {{"components": [...]}}{hint}')
        return None
    for key in raw:
        if key not in _CARD_FIELDS:
            errors.add("card", f'unknown field "{_shown(key)}"')
    components = raw.get("components")
    if not isinstance(components, list) or not components:
        errors.add("card", 'needs "components": a list with at least one block')
        return None
    if len(components) > cat.MAX_COMPONENTS:
        errors.add("card", f"has more than {cat.MAX_COMPONENTS} components")
        return None
    blocks: dict[str, Block] = {}
    # False once a component is left out: the tree and the data model are
    # then not checked, as each miss would only repeat that error.
    complete = True
    for index, item in enumerate(components):
        block = _check_component(item, index, errors)
        if block is None:
            complete = False
        elif block.id in blocks:
            errors.add(block.id, "this id is used more than once")
            complete = False
        else:
            blocks[block.id] = block
    if not complete:
        return None
    _check_tree(blocks, errors)
    data_model = _check_inputs(blocks, raw.get("dataModel"), errors)
    _check_totals(blocks, data_model, errors)
    if errors:
        return None
    return {
        "components": [
            block.model_dump(by_alias=True, exclude_none=True) for block in blocks.values()
        ],
        "dataModel": data_model,
    }


def _check_component(item: Any, index: int, errors: _Errors) -> Block | None:
    where = f"components[{index}]"
    if not isinstance(item, dict):
        errors.add(where, "must be an object")
        return None
    if _QUOTED_ACCESSIBILITY in item and _ACCESSIBILITY not in item:
        item = {
            _ACCESSIBILITY if key == _QUOTED_ACCESSIBILITY else key: value
            for key, value in item.items()
        }
    valid = True
    ident = item.get("id")
    if isinstance(ident, str) and is_name(ident):
        where = ident
    elif isinstance(ident, str) and ident.isidentifier():
        errors.add(where, f'"id" is longer than {cat.MAX_NAME} characters')
        valid = False
    else:
        errors.add(where, 'needs an "id" of letters, digits and _ that does not start with a digit')
        valid = False
    name = item.get("component")
    if not isinstance(name, str) or name not in BLOCK_MODELS:
        blocks = ", ".join(cat.BLOCKS)
        if name is None:
            errors.add(where, f'needs "component", one of: {blocks}')
        else:
            errors.add(where, f'unknown block "{_shown(name)}". The blocks are: {blocks}')
        return None
    model = BLOCK_MODELS[name]
    if _has_function(item):
        errors.add(where, "functions are not supported: write the values in the card")
        return None
    reason = _unsafe_reason(item)
    if reason is not None:
        errors.add(where, reason)
        valid = False
    try:
        block = model.model_validate(item)
    except ValidationError as exc:
        for error in exc.errors(include_url=False):
            if valid or error["loc"] != ("id",):
                errors.add(where, _field_reason(error, name))
        return None
    return block if valid else None  # type: ignore[return-value]


_TYPE_REASONS = {
    "string_type": "must be a string",
    "int_type": "must be a whole number, like 5 (not 5.0 and not a string)",
    "bool_type": "must be true or false",
    "list_type": "must be a list",
    "missing": "is missing",
    "string_too_short": "must not be empty",
}
_OBJECT_TYPES = frozenset({"model_type", "model_attributes_type", "dict_type"})


def _field_reason(error: ErrorDetails, block: str) -> str:
    """One pydantic error of a component as a short reason."""
    loc = error["loc"]
    field = ""
    for part in loc:
        field += f"[{part}]" if isinstance(part, int) else ("." if field else "") + _shown(part)
    kind = error["type"]
    context = error.get("ctx") or {}
    if kind == "extra_forbidden":
        reason = f'unknown field "{field}"'
        if len(loc) == 1:
            fields = ", ".join(block_fields(block)) or "none"
            reason += f". The fields of {block} are: {fields}"
        return reason
    if kind == "string_type" and loc[0] == "children":
        return '"children" must be a list of ids. Each child is an item of "components" itself'
    if kind in _TYPE_REASONS:
        return f'"{field}" {_TYPE_REASONS[kind]}'
    if kind in _OBJECT_TYPES:
        if loc[-1] == "value":
            return '"value" must be a binding like {"@path": "/name"}. A start value goes in "dataModel"'
        return f'"{field}" must be an object'
    if kind == "string_too_long":
        return f'"{field}" is longer than {context.get("max_length")} characters'
    if kind == "too_long":
        return f'"{field}" has more than {context.get("max_length")} items'
    if kind == "too_short":
        return f'"{field}" needs {context.get("min_length")} or more items'
    if kind == "greater_than_equal":
        return f'"{field}" must be {context.get("ge")} or more'
    if kind == "less_than_equal":
        return f'"{field}" must be {context.get("le")} or less'
    if kind == "literal_error":
        return f'"{field}" must be {context.get("expected")}'
    if not loc:
        # A rule on more than one field: the message names them.
        return error["msg"]
    # The custom errors of the models, and any type this table does not name.
    message = error["msg"]
    return f'"{field}" {message[:1].lower()}{message[1:]}'


def _check_tree(blocks: dict[str, Block], errors: _Errors) -> None:
    """One tree under the root: every child exists and has one parent, and
    every component hangs under the root within the depth limit."""
    if cat.ROOT_ID not in blocks:
        errors.add("card", f'needs one component with the id "{cat.ROOT_ID}": the block that holds the others')
    parents: dict[str, str] = {}
    well_formed = True
    for block in blocks.values():
        for child in children_of(block):
            if child not in blocks:
                errors.add(block.id, f'the child "{_shown(child)}" does not exist')
            elif child in parents:
                errors.add(child, "is the child of more than one component")
            else:
                parents[child] = block.id
                continue
            well_formed = False
    if cat.ROOT_ID in parents:
        errors.add(cat.ROOT_ID, "must not be the child of another component")
        well_formed = False
    if not well_formed or cat.ROOT_ID not in blocks:
        return
    # With one parent each, the way up from a component ends at a top
    # component or runs into a cycle.
    for start in blocks:
        seen = [start]
        current = start
        while current in parents:
            current = parents[current]
            if current in seen:
                errors.add(start, "its children lead back to it: a cycle")
                break
            seen.append(current)
        else:
            if current != cat.ROOT_ID:
                errors.add(start, f'is not under "{cat.ROOT_ID}". Add it to a container or remove it')
            elif len(seen) > cat.MAX_DEPTH:
                errors.add(start, f"is deeper than {cat.MAX_DEPTH} levels")
        # A tap sends what the user sees, and only one tab is seen at a time.
        above = next((item for item in seen[1:] if isinstance(blocks[item], Tabs)), None)
        if above is not None and isinstance(blocks[start], (Tabs, Input)):
            kind = blocks[start].component
            errors.add(start, f'a {kind} cannot be under the Tabs "{above}". Move it out of the tabs')


def _check_inputs(blocks: dict[str, Block], raw: Any, errors: _Errors) -> dict[str, Any]:
    """The inputs and the start values that the data model gives them."""
    inputs: dict[str, Input] = {}
    for block in blocks.values():
        if isinstance(block, ChoicePicker):
            for key in ("label", "value"):
                values = [getattr(option, key) for option in block.options]
                if len(set(values)) != len(values):
                    errors.add(block.id, f"two options have the same {key}")
        if isinstance(block, Input):
            other = inputs.get(block.value.name)
            if other is not None:
                errors.add(block.id, f'the path "{block.value.path}" is already used by "{other.id}"')
            else:
                inputs[block.value.name] = block
    if inputs and not any(isinstance(block, Button) for block in blocks.values()):
        errors.add("card", "has inputs but no Button to send them")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.add("dataModel", "must be an object of start values, by path name")
        return {}
    data_model: dict[str, Any] = {}
    for key, value in raw.items():
        target = inputs.get(key)
        if target is None:
            errors.add("dataModel", f'"{_shown(key)}" is not the path of an input')
            continue
        if isinstance(target, ChoicePicker) and isinstance(value, str):
            # Some models leave out the brackets around one chosen option. The
            # clients read a list only, so the card must not go on with this.
            value = [value]
        reason = _start_value_reason(target, value)
        if reason is not None:
            errors.add(target.id, f"its start value in dataModel {reason}")
        else:
            data_model[key] = value
    return data_model


def _start_value_reason(target: Input, value: Any) -> str | None:
    if isinstance(target, CheckBox):
        return None if isinstance(value, bool) else "must be true or false"
    if isinstance(target, TextField):
        return _field_value_reason(target, value)
    if isinstance(target, Slider):
        if not isinstance(value, int) or isinstance(value, bool):
            return "must be a whole number, like 5 (not 5.0 and not a string)"
        if not target.min <= value <= target.max or (value - target.min) % target.step:
            return f"is not a stop: the stops go from {target.min} to {target.max} by {target.step}"
        return None
    if isinstance(target, DateTimeInput):
        pattern, form = _DATE_TIME_FORMS[target.enableDate, target.enableTime]
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return f'must be a string in the form "{form}"'
        if target.enableDate and not _is_date(value[:10]):
            return "is not a real date"
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return "must be a list of option values"
    known = {option.value for option in target.options}
    for item in value:
        if item not in known:
            return f'has "{_shown(item)}", which is not an option value'
    if len(set(value)) != len(value):
        return "names an option twice"
    if target.variant == "mutuallyExclusive" and len(value) > 1:
        return "can name one option: the picker is mutuallyExclusive"
    return None


def _field_value_reason(target: TextField, value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    long_text = target.variant == "longText"
    limit = cat.MAX_LONG_FIELD_VALUE if long_text else cat.MAX_FIELD_VALUE
    if len(value) > limit:
        return f"is longer than {limit:,} characters"
    if target.variant == "number" and not _DECIMAL.fullmatch(value):
        return 'must be a string that is a decimal number, like "5" or "2.5"'
    if not long_text and ("\n" in value or "\r" in value):
        return 'must be one line: only the variant "longText" takes line breaks'
    return _unsafe_reason(value)


def _is_date(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _shown_texts(block: Block) -> Iterator[str]:
    """Every text of a block that counts against the total."""
    if isinstance(block, (Text, Heading, Tag, Stat)):
        yield block.text
    if isinstance(block, Button | Stat | Progress | Input):
        yield block.label
    if isinstance(block, ChoicePicker):
        yield from (option.label for option in block.options)
    if isinstance(block, TextField):
        yield block.placeholder or ""
    if isinstance(block, Tabs):
        yield from (tab.title for tab in block.tabs)
    if isinstance(block, Table):
        yield from block.columns
        for row in block.rows:
            yield from row
    if block.accessibility is not None:
        yield block.accessibility.label or ""
        yield block.accessibility.description or ""


def _check_totals(blocks: dict[str, Block], data_model: dict[str, Any], errors: _Errors) -> None:
    buttons = [block for block in blocks.values() if isinstance(block, Button)]
    characters = sum(len(text) for block in blocks.values() for text in _shown_texts(block))
    characters += sum(len(value) for value in data_model.values() if isinstance(value, str))
    if len(buttons) > cat.MAX_BUTTONS:
        errors.add("card", f"has more than {cat.MAX_BUTTONS} buttons")
    primary = [button for button in buttons if button.variant == "primary"]
    for button in primary[cat.MAX_PRIMARY_BUTTONS :]:
        errors.add(button.id, f'only one Button can be "primary", and "{primary[0].id}" already is')
    if characters > cat.MAX_TOTAL_TEXT:
        errors.add("card", f"has more than {cat.MAX_TOTAL_TEXT:,} characters of text")
