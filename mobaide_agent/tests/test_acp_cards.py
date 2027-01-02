"""Cards (``mobaide/acp/cards``): the checker of one ``show_card`` call (every
block of the catalog, every limit, the tree of components, the inputs and
their start values, and what a card may never hold: URLs, function calls,
control characters), what the coding agent reads about the tool (the
description and the input schema), the MCP server in process and as the
session lends it (a real subprocess, started in a folder that holds files
with the names of its own modules), the server name of a session, and the
folders that Antigravity leaves for it."""
from __future__ import annotations

import copy
import io
import json
import os
import re
import site
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

import pytest

import mobaide
from mobaide.acp.cards import catalog as cat
from mobaide.acp.cards import guide, leftovers, lend, models, server
from mobaide.acp.cards.checker import check_show_card
from tests.conftest import skip_if_not_linux

pytestmark = pytest.mark.timeout(60)

URL = "https://example.com"

# One card that uses each of the 19 blocks.
EVERY_BLOCK: list[dict[str, Any]] = [
    {
        "id": "root",
        "component": "Column",
        "children": [
            "head", "figures", "frame", "items", "line", "pick", "again", "branch", "workers", "start", "views", "send",
        ],
    },
    {"id": "head", "component": "Heading", "text": "Test run"},
    {"id": "figures", "component": "Row", "children": ["mark", "passed", "state"]},
    {"id": "mark", "component": "Icon", "name": "check"},
    {"id": "passed", "component": "Stat", "text": "128", "label": "Passed"},
    {"id": "state", "component": "Tag", "text": "green"},
    {"id": "frame", "component": "Card", "child": "note"},
    {"id": "note", "component": "Text", "text": "**All** tests pass."},
    {"id": "items", "component": "List", "children": ["first"]},
    {"id": "first", "component": "Text", "text": "One slow test", "variant": "caption"},
    {"id": "line", "component": "Divider", "@accessibility": {"label": "End of the summary"}},
    {
        "id": "pick",
        "component": "ChoicePicker",
        "label": "Next step",
        "options": [{"label": "Fix it", "value": "fix"}, {"label": "Ship it", "value": "ship"}],
        "value": {"@path": "/next"},
    },
    {"id": "again", "component": "CheckBox", "label": "Run the tests again", "value": {"@path": "/again"}},
    {"id": "branch", "component": "TextField", "label": "Branch name", "value": {"@path": "/branch"}},
    {"id": "workers", "component": "Slider", "label": "Workers", "max": 16, "value": {"@path": "/workers"}},
    {
        "id": "start",
        "component": "DateTimeInput",
        "label": "Start",
        "enableDate": True,
        "value": {"@path": "/start"},
    },
    {
        "id": "views",
        "component": "Tabs",
        "tabs": [{"title": "Results", "child": "results"}, {"title": "Coverage", "child": "covered"}],
    },
    {
        "id": "results",
        "component": "Table",
        "columns": ["Suite", "Failed"],
        "rows": [["Unit", "0"], ["End to end", ""]],
    },
    {"id": "covered", "component": "Progress", "label": "Covered lines", "percent": 80},
    {"id": "send", "component": "Button", "label": "Continue"},
]
# What the checker writes out when the card leaves a field to its default.
DEFAULTS: dict[str, dict[str, Any]] = {
    "Heading": {"level": 2},
    "Text": {"variant": "body"},
    "Stat": {"tone": "neutral"},
    "Tag": {"tone": "neutral"},
    "Button": {"variant": "default"},
    "ChoicePicker": {"variant": "mutuallyExclusive", "displayStyle": "checkbox", "filterable": False},
    "TextField": {"variant": "shortText"},
    "Slider": {"min": 0},
    "DateTimeInput": {"enableTime": False},
    "Progress": {"tone": "neutral"},
}
REQUIRED_FIELDS = [
    (block["id"], field)
    for block in EVERY_BLOCK
    for field in block
    if field not in ("id", "component", "variant", "@accessibility")
]


def _call(
    components: list[dict[str, Any]] | None = None, data_model: Any = None, **top: Any
) -> dict[str, Any]:
    """The input of one ``show_card`` call; without ``components``, the card
    with every block."""
    card: dict[str, Any] = {
        "components": copy.deepcopy(EVERY_BLOCK if components is None else components)
    }
    if data_model is not None:
        card["dataModel"] = data_model
    return {"title": "Test run", "text": "128 tests passed.", "card": card, **top}


def _changed(block_id: str, **fields: Any) -> list[dict[str, Any]]:
    """The card with every block, with ``fields`` set on one component."""
    assert block_id in [block["id"] for block in EVERY_BLOCK]
    return [{**block, **fields} if block["id"] == block_id else block for block in EVERY_BLOCK]


def _under_root(*blocks: dict[str, Any], data_model: Any = None, **top: Any) -> dict[str, Any]:
    root = {"id": "root", "component": "Column", "children": [block["id"] for block in blocks]}
    return _call([root, *blocks], data_model, **top)


def _rejected(arguments: Any) -> tuple[str, ...]:
    check = check_show_card(arguments)
    assert not check.ok
    assert check.card is None
    return check.errors


def _one_reason(arguments: Any, where: str) -> str:
    """The only reason of a rejected call, which must name ``where``."""
    [reason] = _rejected(arguments)
    assert reason.startswith(f"{where}: ")
    return reason


def _divider(block_id: str) -> dict[str, Any]:
    return {"id": block_id, "component": "Divider"}


def _button(block_id: str, label: str = "Go") -> dict[str, Any]:
    return {"id": block_id, "component": "Button", "label": label}


def _options(count: int) -> list[dict[str, str]]:
    return [{"label": f"Option {index}", "value": f"o{index}"} for index in range(count)]


def _picker(**fields: Any) -> dict[str, Any]:
    picker = {
        "id": "pick",
        "component": "ChoicePicker",
        "label": "Next step",
        "options": _options(3),
        "value": {"@path": "/next"},
    }
    return {**picker, **fields}


def _slider(start_value: Any = None, **fields: Any) -> dict[str, Any]:
    """A card with one Slider, a Button and, when given, the start value of the Slider."""
    slider = {"id": "size", "component": "Slider", "label": "Size", "value": {"@path": "/size"}, **fields}
    return _under_root(slider, _button("go"), data_model=None if start_value is None else {"size": start_value})


def _tabs(*children: dict[str, Any]) -> dict[str, Any]:
    """A card whose Tabs holds each of ``children`` in a tab of its own."""
    tabs = [{"title": f"Tab {index}", "child": child["id"]} for index, child in enumerate(children)]
    root = {"id": "root", "component": "Column", "children": ["tabs", "go"]}
    return _call([root, {"id": "tabs", "component": "Tabs", "tabs": tabs}, *children, _button("go")])


def _table(columns: int, rows: int, first_cell: str = "x") -> dict[str, Any]:
    return _under_root(
        {
            "id": "table",
            "component": "Table",
            "columns": [f"Column {index}" for index in range(columns)],
            "rows": [[first_cell, *["x"] * (columns - 1)] for _ in range(rows)],
        }
    )


class TestBlocks:
    def test_a_card_with_every_block_passes_with_its_defaults_written_out(self):
        assert {block["component"] for block in EVERY_BLOCK} == set(cat.BLOCKS)
        start_values = {
            "next": ["ship"], "again": True, "branch": "main", "workers": 4, "start": "2026-12-24",
        }

        check = check_show_card(_call(data_model=start_values))

        assert check.errors == ()
        assert check.title == "Test run"
        assert check.text == "128 tests passed."
        assert check.card == {
            "components": [{**DEFAULTS.get(block["component"], {}), **block} for block in EVERY_BLOCK],
            "dataModel": start_values,
        }
        # The session checks the card again where it is shown.
        again = check_show_card(_call(check.card["components"], check.card["dataModel"]))
        assert again.card == check.card

    def test_an_accessibility_key_with_quotes_in_its_name_counts_as_the_key(self):
        """As Gemini models write it in a tool call."""
        label = {"label": "Passed"}

        check = check_show_card(_call(_changed("mark", **{'"@accessibility"': label})))

        assert check.errors == ()
        assert check.card == check_show_card(_call(_changed("mark", **{"@accessibility": label}))).card

    def test_a_card_without_start_values_has_an_empty_data_model(self):
        check = check_show_card(_call())

        assert check.ok
        assert check.card is not None and check.card["dataModel"] == {}

    @pytest.mark.parametrize("block", EVERY_BLOCK, ids=lambda block: block["component"])
    def test_a_field_the_block_does_not_have_is_refused(self, block):
        reason = _one_reason(_call(_changed(block["id"], colour="red")), block["id"])

        assert '"colour"' in reason

    @pytest.mark.parametrize(("block_id", "field"), REQUIRED_FIELDS)
    def test_a_block_without_one_of_its_fields_is_refused(self, block_id, field):
        components = [
            {key: value for key, value in block.items() if (block["id"], key) != (block_id, field)}
            for block in EVERY_BLOCK
        ]

        reason = _one_reason(_call(components), block_id)

        assert f'"{field}"' in reason

    @pytest.mark.parametrize(
        ("block_id", "fields"),
        [
            ("head", {"level": 4}),
            ("head", {"level": "2"}),
            ("note", {"variant": "title"}),
            ("mark", {"name": "rocket"}),
            ("passed", {"tone": "good"}),
            ("state", {"tone": "OK"}),
            ("pick", {"variant": "single"}),
            ("pick", {"options": [{"label": "Fix it", "value": "a"}, {"label": "Ship it", "value": "a"}]}),
            ("pick", {"options": [{"label": "Same", "value": "a"}, {"label": "Same", "value": "b"}]}),
            ("pick", {"options": [{"label": "Fix it"}, {"label": "Ship it", "value": "b"}]}),
            ("pick", {"options": ["Fix it", "Ship it"]}),
            ("note", {"text": {"@path": "/note"}}),
            ("note", {"text": "   "}),
            ("head", {"text": "Two\nlines"}),
            ("send", {"label": "Two\nlines"}),
            ("send", {"action": {"event": {"name": "submit"}}}),
            ("again", {"value": True}),
            ("branch", {"value": "main"}),
            ("branch", {"value": {"@path": "branch"}}),
            ("branch", {"value": {"@path": "/form/branch"}}),
            ("frame", {"child": ["note"]}),
            ("items", {"children": "first"}),
            ("line", {"@accessibility": {"label": "Line", "role": "separator"}}),
            ("send", {"variant": "borderless"}),
            ("send", {"borderless": True}),
            ("branch", {"variant": "obscured"}),
            ("branch", {"obscured": True}),
            ("branch", {"placeholder": "Two\nlines"}),
            ("pick", {"displayStyle": "radio"}),
            ("workers", {"max": 16.0}),
            ("workers", {"min": 16}),
            ("workers", {"steps": 5}),
            ("workers", {"steps": 0}),
            ("workers", {"max": 101}),
            ("start", {"enableDate": False}),
            ("start", {"min": "2026-01-01"}),
            ("covered", {"percent": 101}),
            ("covered", {"percent": 99.5}),
            ("results", {"rows": [["Unit", "0"], ["End to end"]]}),
            ("results", {"rows": [["Unit", "0", "1"]]}),
            ("results", {"rows": [["Unit", "Two\nlines"]]}),
            ("results", {"columns": ["Suite", " "]}),
        ],
        ids=[
            "level-4",
            "level-as-text",
            "text-variant",
            "icon",
            "stat-tone",
            "tag-tone",
            "picker-variant",
            "option-value-twice",
            "option-label-twice",
            "option-without-value",
            "option-as-text",
            "text-from-the-data-model",
            "blank-text",
            "heading-of-two-lines",
            "label-of-two-lines",
            "button-action",
            "checkbox-value",
            "field-value",
            "path-without-slash",
            "nested-path",
            "child-as-a-list",
            "children-as-text",
            "screen-reader-role",
            "borderless-variant",
            "borderless",
            "obscured-variant",
            "obscured",
            "placeholder-of-two-lines",
            "picker-style",
            "slider-end-with-a-fraction",
            "slider-without-a-range",
            "slider-steps-that-do-not-divide",
            "slider-without-parts",
            "slider-over-100-wide-without-steps",
            "neither-date-nor-time",
            "date-with-a-first-day",
            "percent-over-100",
            "percent-with-a-fraction",
            "row-with-a-cell-too-few",
            "row-with-a-cell-too-many",
            "cell-of-two-lines",
            "blank-header",
        ],
    )
    def test_a_value_outside_the_catalog_is_refused(self, block_id, fields):
        errors = _rejected(_call(_changed(block_id, **fields)))

        assert {reason.split(":")[0] for reason in errors} == {block_id}

    def test_only_one_button_can_be_primary(self):
        main, other = [{**_button(name, name), "variant": "primary"} for name in ("main", "other")]

        assert check_show_card(_under_root(main, _button("go"))).errors == ()
        assert '"main"' in _one_reason(_under_root(main, _button("go"), other), "other")

    def test_a_whole_number_with_a_fraction_gets_the_form_it_must_have(self):
        """Models like to write 5.0, and JSON has one type for both."""
        for arguments in (_slider(max=5.0), _slider(5.0, max=5)):
            assert "like 5 (not 5.0" in _one_reason(arguments, "size")

    def test_an_unknown_block_is_refused_with_the_blocks_that_exist(self):
        reason = _one_reason(_under_root({"id": "where", "component": "Map"}), "where")

        assert '"Map"' in reason
        assert all(name in reason for name in cat.BLOCKS)

    def test_a_block_name_is_exact(self):
        _one_reason(_under_root({"id": "line", "component": "divider"}), "line")


def _chain(levels: int) -> dict[str, Any]:
    """Cards inside each other: the root is level 1, the last level a Divider."""
    names = ["root", *[f"level{level}" for level in range(2, levels + 1)]]
    components = [
        {"id": name, "component": "Card", "child": child} for name, child in zip(names, names[1:])
    ]
    return _call([*components, _divider(names[-1])])


def _components(count: int) -> dict[str, Any]:
    """``count`` components: the root, three columns and their dividers."""
    columns: list[list[str]] = [[], [], []]
    leaves = [_divider(f"leaf{index}") for index in range(count - 4)]
    for index, leaf in enumerate(leaves):
        columns[index % 3].append(leaf["id"])
    groups = [
        {"id": f"group{index}", "component": "Column", "children": children}
        for index, children in enumerate(columns)
    ]
    root = {"id": "root", "component": "Row", "children": [group["id"] for group in groups]}
    return _call([root, *groups, *leaves])


def _all_text(characters: int) -> dict[str, Any]:
    """Text blocks of 2,000 characters and one for the rest."""
    full, rest = divmod(characters, 2000)
    sizes = [2000] * full + ([rest] if rest else [])
    return _under_root(
        *[
            {"id": f"t{index}", "component": "Text", "text": "x" * size}
            for index, size in enumerate(sizes)
        ]
    )


def _text_field(start_value: str, **fields: Any) -> dict[str, Any]:
    field = {"id": "field", "component": "TextField", "label": "Name", "value": {"@path": "/name"}, **fields}
    return _under_root(field, _button("go"), data_model={"name": start_value})


def _long_option(length: int) -> dict[str, Any]:
    options = [{"label": "x" * length, "value": "long"}, *_options(2)]
    return _under_root(_picker(options=options), _button("go"))


# What is limited, the largest value that passes, the input for a value, and
# what the reason for a larger value names.
LIMITS = [
    ("components", 60, _components, "card"),
    ("levels", 8, _chain, "level9"),
    ("children", 20, lambda n: _under_root(*[_divider(f"d{i}") for i in range(n)]), "root"),
    ("buttons", 4, lambda n: _under_root(*[_button(f"b{i}", f"Go {i}") for i in range(n)]), "card"),
    ("label", 120, lambda n: _under_root(_button("go", "x" * n)), "go"),
    (
        "heading",
        120,
        lambda n: _under_root({"id": "head", "component": "Heading", "text": "x" * n}),
        "head",
    ),
    ("option-label", 120, _long_option, "pick"),
    (
        "screen-reader-label",
        120,
        lambda n: _under_root({**_divider("line"), "@accessibility": {"label": "x" * n}}),
        "line",
    ),
    ("tag-text", 40, lambda n: _under_root({"id": "tag", "component": "Tag", "text": "x" * n}), "tag"),
    (
        "stat-text",
        40,
        lambda n: _under_root({"id": "stat", "component": "Stat", "text": "9" * n, "label": "Passed"}),
        "stat",
    ),
    ("one-text", 2000, lambda n: _under_root({"id": "note", "component": "Text", "text": "x" * n}), "note"),
    ("all-text", 8000, _all_text, "card"),
    ("title", 80, lambda n: _under_root(_divider("line"), title="x" * n), "title"),
    ("text-version", 4000, lambda n: _under_root(_divider("line"), text="x" * n), "text"),
    ("options", 12, lambda n: _under_root(_picker(options=_options(n)), _button("go")), "pick"),
    (
        "filterable-options",
        30,
        lambda n: _under_root(_picker(options=_options(n), filterable=True), _button("go")),
        "pick",
    ),
    ("field-value", 500, lambda n: _text_field("x" * n), "field"),
    ("long-field-value", 2000, lambda n: _text_field("x\n" * (n // 2) + "x" * (n % 2), variant="longText"), "field"),
    ("placeholder", 120, lambda n: _text_field("", placeholder="x" * n), "field"),
    ("slider-steps", 100, lambda n: _slider(max=n * 3, steps=n), "size"),
    ("slider-end", 1_000_000_000, lambda n: _slider(min=n - 10, max=n), "size"),
    ("tabs", 6, lambda n: _tabs(*[_divider(f"d{i}") for i in range(n)]), "tabs"),
    (
        "tab-title",
        40,
        lambda n: _call(_changed("views", tabs=[{"title": "x" * n, "child": "results"}, {"title": "B", "child": "covered"}])),
        "views",
    ),
    ("columns", 5, lambda n: _table(n, 1), "table"),
    ("rows", 15, lambda n: _table(2, n), "table"),
    ("cell", 80, lambda n: _table(2, 1, "x" * n), "table"),
]


class TestLimits:
    @pytest.mark.parametrize(
        ("limit", "build", "where"),
        [case[1:] for case in LIMITS],
        ids=[case[0] for case in LIMITS],
    )
    def test_a_card_at_a_limit_passes_and_one_above_it_is_refused(self, limit, build, where):
        assert check_show_card(build(limit)).errors == ()

        _one_reason(build(limit + 1), where)

    @pytest.mark.parametrize(
        ("arguments", "where"),
        [
            (_under_root(_divider("line"), title=""), "title"),
            (_under_root(_divider("line"), title=" "), "title"),
            (_under_root(_divider("line"), text=""), "text"),
            (_under_root(_divider("line"), title="Two\nlines"), "title"),
            (_call([{"id": "root", "component": "Column", "children": []}]), "root"),
            (_under_root(_picker(options=_options(1)), _button("go")), "pick"),
            (_tabs(_divider("only")), "tabs"),
            (_table(1, 1), "table"),
            (_table(2, 0), "table"),
            (_call([]), "card"),
        ],
        ids=[
            "no-title",
            "blank-title",
            "no-text",
            "title-of-two-lines",
            "no-children",
            "one-option",
            "one-tab",
            "one-column",
            "no-rows",
            "no-components",
        ],
    )
    def test_a_card_below_a_lower_limit_is_refused(self, arguments, where):
        _one_reason(arguments, where)

    def test_an_input_over_32_kb_is_refused_before_it_is_read(self):
        """The size is of the whole input, and it is the only reason: nothing
        else of an oversized input is checked."""
        components = [{"id": "root", "component": "Map", "text": "x" * (32 * 1024)}]

        reason = _one_reason(_call(components, title=""), "input")

        assert "32 KB" in reason

    def test_the_size_is_counted_in_bytes_of_json(self):
        """11,000 characters of three bytes each."""
        arguments = {**_call(), "note": "\u20ac" * 11_000}

        reason = _one_reason(arguments, "input")

        assert "32 KB" in reason

    def test_at_most_ten_reasons_come_back_each_with_its_component(self):
        blocks = [{"id": f"b{index}", "component": "Map"} for index in range(15)]

        errors = _rejected(_under_root(*blocks))

        assert [reason.split(":")[0] for reason in errors] == [f"b{index}" for index in range(10)]

    def test_every_problem_of_a_card_comes_back_in_one_answer(self):
        """The model fixes the card in one more call: it needs all of them."""
        components = [
            {**block, "label": URL} if block["id"] == "send" else block
            for block in _changed("head", level=7)
        ]

        errors = _rejected(_call(components, title="x" * 81))

        assert sorted(reason.split(":")[0] for reason in errors) == ["head", "send", "title"]
        assert all("\n" not in reason for reason in errors)


def _root_with(*children: str) -> dict[str, Any]:
    return {"id": "root", "component": "Column", "children": list(children)}


def _two_tabs(first: str, second: str, block_id: str = "views") -> dict[str, Any]:
    tabs = [{"title": "One", "child": first}, {"title": "Two", "child": second}]
    return {"id": block_id, "component": "Tabs", "tabs": tabs}


class TestTree:
    @pytest.mark.parametrize(
        ("components", "where"),
        [
            ([_root_with("a"), _divider("a"), _divider("a")], "a"),
            ([_root_with("a"), _divider("a"), {"component": "Divider"}], "components[2]"),
            ([_root_with("a-1"), _divider("a-1")], "components[1]"),
            ([_root_with("1a"), _divider("1a")], "components[1]"),
            ([_root_with("a"), {"id": 7, "component": "Divider"}], "components[1]"),
            ([{"id": "main", "component": "Column", "children": ["a"]}, _divider("a")], "card"),
            ([_root_with("a")], "root"),
            ([_root_with("a"), _divider("a"), _divider("loose")], "loose"),
            ([_root_with("a", "a"), _divider("a")], "a"),
            (
                [
                    _root_with("one", "two"),
                    {"id": "one", "component": "Card", "child": "a"},
                    {"id": "two", "component": "Card", "child": "a"},
                    _divider("a"),
                ],
                "a",
            ),
            ([_root_with("a"), {"id": "a", "component": "Card", "child": "root"}], "root"),
            ([_root_with("views"), _two_tabs("a", "b"), _divider("a")], "views"),
            ([_root_with("views"), _two_tabs("a", "a"), _divider("a")], "a"),
        ],
        ids=[
            "id-used-twice",
            "no-id",
            "id-with-a-dash",
            "id-starts-with-a-digit",
            "id-is-a-number",
            "no-root",
            "child-does-not-exist",
            "not-under-the-root",
            "child-named-twice",
            "two-parents",
            "root-is-a-child",
            "tab-child-does-not-exist",
            "two-tabs-of-one-child",
        ],
    )
    def test_a_card_that_is_not_one_tree_under_the_root_is_refused(self, components, where):
        errors = _rejected(_call(components))

        assert {reason.split(":")[0] for reason in errors} == {where}

    @pytest.mark.parametrize(
        ("loop", "members"),
        [
            ([{"id": "a", "component": "Card", "child": "a"}], {"a"}),
            (
                [
                    {"id": "a", "component": "Card", "child": "b"},
                    {"id": "b", "component": "Card", "child": "a"},
                ],
                {"a", "b"},
            ),
            (
                [
                    {"id": "a", "component": "Column", "children": ["b"]},
                    {"id": "b", "component": "List", "children": ["c"]},
                    {"id": "c", "component": "Row", "children": ["a"]},
                ],
                {"a", "b", "c"},
            ),
            (
                [
                    _two_tabs("b", "c", block_id="a"),
                    {"id": "b", "component": "Card", "child": "a"},
                    _divider("c"),
                ],
                {"a", "b", "c"},
            ),
        ],
        ids=["itself", "two", "three", "through-a-tab"],
    )
    def test_a_cycle_is_refused(self, loop, members):
        errors = _rejected(_call([_root_with("line"), _divider("line"), *loop]))

        assert {reason.split(":")[0] for reason in errors} == members

    @pytest.mark.parametrize("block_id", ["pick", "again", "branch", "workers", "start", "views"])
    def test_no_input_and_no_tabs_can_be_under_a_tabs(self, block_id):
        """At any depth: a tap would send a value from a tab the user does not see."""
        [block] = [block for block in EVERY_BLOCK if block["id"] == block_id]
        inside = [block for block in EVERY_BLOCK if block_id == "views" and block["id"] in ("results", "covered")]
        arguments = _tabs({"id": "box", "component": "Card", "child": block_id}, _divider("line"))
        arguments["card"]["components"] += [block, *inside]

        reason = _one_reason(arguments, block_id)

        assert '"tabs"' in reason


class TestUnsafeContent:
    @pytest.mark.parametrize(
        ("arguments", "where"),
        [
            (_call(title=f"See {URL}"), "title"),
            (_call(text=f"See {URL}"), "text"),
            (_call(_changed("note", text=f"See {URL}")), "note"),
            (_call(_changed("head", text=URL)), "head"),
            (_call(_changed("send", label=URL)), "send"),
            (_call(_changed("passed", label=URL)), "passed"),
            (_call(_changed("passed", text=URL)), "passed"),
            (_call(_changed("state", text=URL)), "state"),
            (_call(_changed("again", label=URL)), "again"),
            (_call(_changed("branch", label=URL)), "branch"),
            (_call(_changed("pick", label=URL)), "pick"),
            (
                _call(_changed("pick", options=[{"label": URL, "value": "a"}, *_options(2)])),
                "pick",
            ),
            (
                _call(_changed("pick", options=[{"label": "Docs", "value": URL}, *_options(2)])),
                "pick",
            ),
            (_call(_changed("line", **{"@accessibility": {"label": URL}})), "line"),
            (_call(_changed("line", **{"@accessibility": {"description": URL}})), "line"),
            (_call(data_model={"branch": URL}), "branch"),
        ],
        ids=[
            "title",
            "text-version",
            "Text",
            "Heading",
            "Button",
            "Stat-label",
            "Stat-text",
            "Tag",
            "CheckBox",
            "TextField",
            "ChoicePicker",
            "option-label",
            "option-value",
            "screen-reader-label",
            "screen-reader-description",
            "start-value",
        ],
    )
    def test_a_url_is_refused_in_every_field(self, arguments, where):
        reason = _one_reason(arguments, where)

        assert "URL" in reason

    @pytest.mark.parametrize(
        "value",
        [f"See {URL}", "Cancel\u202eteleD", {"@call": "formatString", "args": {}}],
        ids=["url", "hidden-character", "function-call"],
    )
    @pytest.mark.parametrize(
        ("block_id", "fields"),
        [
            ("workers", lambda value: {"label": value}),
            ("start", lambda value: {"label": value}),
            ("covered", lambda value: {"label": value}),
            ("branch", lambda value: {"placeholder": value}),
            ("views", lambda value: {"tabs": [{"title": value, "child": "results"}, {"title": "B", "child": "covered"}]}),
            ("results", lambda value: {"columns": ["Suite", value]}),
            ("results", lambda value: {"rows": [["Unit", value]]}),
        ],
        ids=["Slider", "DateTimeInput", "Progress", "placeholder", "tab-title", "header", "cell"],
    )
    def test_the_newer_text_fields_take_plain_text_only(self, block_id, fields, value):
        _one_reason(_call(_changed(block_id, **fields(value))), block_id)

    def test_the_lines_of_a_long_text_are_checked_too(self):
        assert "URL" in _one_reason(_text_field(f"First line\n{URL}", variant="longText"), "field")
        _one_reason(_text_field("First line\nCancel\u202eteleD", variant="longText"), "field")

    @pytest.mark.parametrize(
        "text",
        [
            "https://example.com/a?b=c",
            "HTTP://EXAMPLE.COM",
            "www.example.com",
            "ftp://example.com/file",
            "file:///etc/hosts",
            "mailto:someone@example.com",
            "javascript:alert(1)",
            "data:text/html;base64,PGI+",
            "[the docs](https://example.com)",
            "![logo](https://example.com/logo.png)",
            "<https://example.com>",
            "https\u200b://example.com",
            "h\u200bttps://example.com",
            "www\u2060.example.com",
            "_https://example.com_",
            "1https://example.com",
            "\u8a73\u7d30\u306fhttps://example.com",
            "see_www.example.com",
            "9www.example.com",
            "\u0131www.example.com",
            "http\u017f://example.com",
            "_mailto:someone@example.com",
            "0javascript:alert(1)",
        ],
    )
    def test_every_form_of_a_url_is_refused(self, text):
        reason = _one_reason(_call(_changed("note", text=f"Read {text} first")), "note")

        assert "URL" in reason

    @pytest.mark.parametrize(
        "text",
        [
            "Ratio 16:9, score 3:2",
            "Note: all 128 tests passed",
            "See src/app/main.py:12 and docs/readme.md",
            "Use **bold**, *italic* and `code`\n- one\n- two",
            "Version 2.1.350 or later",
            "Use std::vector, not C://temp",
            "awww.x is a name; metadata: text/plain, ok",
            "\U0001f468\u200d\U0001f469\u200d\U0001f467 one family",
        ],
    )
    def test_plain_text_with_colons_slashes_and_dots_passes(self, text):
        assert check_show_card(_call(_changed("note", text=text))).errors == ()

    @pytest.mark.parametrize(
        ("block_id", "fields"),
        [
            ("note", {"text": {"@call": "formatDate", "args": {"value": "2026-01-01"}}}),
            ("note", {"text": {"call": "formatString", "args": {}}}),
            ("send", {"action": {"functionCall": {"call": "openUrl", "args": {}}}}),
            ("again", {"checks": [{"condition": {"@call": "required"}, "message": "Needed"}]}),
        ],
        ids=["call-v1", "call-before-v1", "button-action", "input-check"],
    )
    def test_a_function_call_is_refused(self, block_id, fields):
        _one_reason(_call(_changed(block_id, **fields)), block_id)

    @pytest.mark.parametrize(
        "text",
        [
            "\x1b[31mDelete",
            "Cancel\u202eteleD",
            "Del\x00ete",
            "\u2066Delete\u2069",
            "Delete\x7f",
            "Keep\u2028Delete",
            "Keep\u2029Delete",
            "Keep\U000e0044\U000e0065\U000e006c",
        ],
        ids=[
            "escape",
            "bidi-override",
            "nul",
            "bidi-isolate",
            "delete",
            "line-separator",
            "paragraph-separator",
            "tag-characters",
        ],
    )
    @pytest.mark.parametrize("place", ["button", "title", "text-version"])
    def test_a_control_or_hidden_character_is_refused(self, text, place):
        _one_reason(*self._placed(text, place))

    @pytest.mark.parametrize(
        "text",
        ["\u200b", "\u2060\u00ad", "\u200b \u200d"],
        ids=["zero-width-space", "word-joiner-and-soft-hyphen", "marks-around-a-space"],
    )
    @pytest.mark.parametrize("place", ["button", "title", "text-version"])
    def test_a_text_of_marks_that_show_nothing_counts_as_empty(self, text, place):
        """A button that looks blank, or a card without a visible title."""
        _one_reason(*self._placed(text, place))

    @staticmethod
    def _placed(text: str, place: str) -> tuple[dict[str, Any], str]:
        """The call with ``text`` in one place, and what its reason names."""
        if place == "button":
            return _call(_changed("send", label=text)), "send"
        if place == "title":
            return _call(title=text), "title"
        return _call(text=text), "text"


class TestInputs:
    def test_two_inputs_cannot_share_a_path(self):
        reason = _one_reason(_call(_changed("again", value={"@path": "/next"})), "again")

        assert "pick" in reason

    def test_inputs_need_a_button_to_send_them(self):
        box = {"id": "box", "component": "CheckBox", "label": "Run again", "value": {"@path": "/again"}}

        _one_reason(_under_root(box), "card")

    @pytest.mark.parametrize(
        ("data_model", "where"),
        [
            ({"again": "yes"}, "again"),
            ({"again": 1}, "again"),
            ({"branch": 5}, "branch"),
            ({"branch": ["main"]}, "branch"),
            ({"branch": "two\nlines"}, "branch"),
            ({"next": True}, "pick"),
            ({"next": ["later"]}, "pick"),
            ({"next": ["fix", "ship"]}, "pick"),
            ({"next": ["fix", "fix"]}, "pick"),
            ({"next": [1]}, "pick"),
            ({"workers": "4"}, "workers"),
            ({"workers": True}, "workers"),
            ({"workers": 17}, "workers"),
            ({"start": 20261224}, "start"),
            ({"other": True}, "dataModel"),
            ({"/again": True}, "dataModel"),
            (["again"], "dataModel"),
            ("again", "dataModel"),
        ],
        ids=[
            "checkbox-text",
            "checkbox-number",
            "field-number",
            "field-list",
            "field-two-lines",
            "picker-not-a-list",
            "picker-unknown-option",
            "picker-two-of-one-choice",
            "picker-option-twice",
            "picker-number",
            "slider-text",
            "slider-flag",
            "slider-out-of-range",
            "date-as-a-number",
            "no-such-input",
            "path-instead-of-name",
            "list",
            "string",
        ],
    )
    def test_a_start_value_that_does_not_fit_its_input_is_refused(self, data_model, where):
        _one_reason(_call(data_model=data_model), where)

    def test_a_slider_starts_at_one_of_its_stops(self):
        """``steps`` is the number of parts, as in A2UI: here the stops are -10, 0, 10, 20 and 30."""
        for stop in (-10, 0, 30):
            assert check_show_card(_slider(stop, min=-10, max=30, steps=4)).errors == ()

        for number in (5, -20, 40):
            assert "not a stop" in _one_reason(_slider(number, min=-10, max=30, steps=4), "size")

    @pytest.mark.parametrize(
        ("flags", "good", "bad"),
        [
            (
                {"enableDate": True},
                ["2028-02-29", "0001-01-01"],
                ["2027-02-29", "2027-2-9", "09.02.2027", "2027-02-09T10:00", "0000-01-01", "2027-02-09\n", ""],
            ),
            ({"enableTime": True}, ["00:00", "23:59"], ["24:00", "7:05", "07:60", "07:05:00", "2027-02-09", ""]),
            (
                {"enableDate": True, "enableTime": True},
                ["2027-12-31T23:59"],
                ["2027-12-31 23:59", "2027-12-31", "23:59", "2027-12-31T23:59Z", "2027-11-31T23:59", ""],
            ),
        ],
        ids=["date", "time", "date-and-time"],
    )
    def test_a_date_or_time_starts_in_the_one_form_of_its_flags(self, flags, good, bad):
        """Every client reads and sends this form, so none may see another one."""

        def call(value: str) -> dict[str, Any]:
            block = {"id": "when", "component": "DateTimeInput", "label": "When", "value": {"@path": "/when"}, **flags}
            return _under_root(block, _button("go"), data_model={"when": value})

        for value in good:
            assert check_show_card(call(value)).errors == (), value
        for value in bad:
            _one_reason(call(value), "when")

    def test_a_number_field_starts_with_a_decimal_number(self):
        for value in ("0", "-2.50", "1000000"):
            assert check_show_card(_text_field(value, variant="number")).errors == (), value

        for value in ("", "2,5", "1e3", " 5", "5.", ".5", "+5", "\u0663", "5\n", "ten"):
            _one_reason(_text_field(value, variant="number"), "field")

    def test_a_picker_of_many_takes_several_start_values(self):
        components = _changed("pick", variant="multipleSelection")

        check = check_show_card(_call(components, data_model={"next": ["fix", "ship"]}))

        assert check.errors == ()
        assert check.card is not None and check.card["dataModel"] == {"next": ["fix", "ship"]}

    @pytest.mark.parametrize("variant", ["mutuallyExclusive", "multipleSelection"])
    def test_one_start_value_of_a_picker_without_a_list_becomes_a_list(self, variant):
        """As Copilot's models often write it. The clients read a list only, and
        would show a picker with nothing chosen."""
        components = _changed("pick", variant=variant)

        check = check_show_card(_call(components, data_model={"next": "fix"}))

        assert check.errors == ()
        assert check.card is not None and check.card["dataModel"] == {"next": ["fix"]}
        for value in ("Fix", "fix, ship", ""):
            assert "is not an option value" in _one_reason(_call(components, data_model={"next": value}), "pick")


class TestRejectedCall:
    def test_a_bad_card_keeps_the_title_and_the_text_version(self):
        """The text version can still be shown in place of the card."""
        check = check_show_card(_call(_changed("head", level=9)))

        assert not check.ok
        assert (check.title, check.text, check.card) == ("Test run", "128 tests passed.", None)

    def test_a_bad_title_is_not_kept(self):
        check = check_show_card(_call(title=URL))

        assert not check.ok
        assert (check.title, check.text, check.card) == (None, "128 tests passed.", None)

    @pytest.mark.parametrize(
        "arguments",
        [
            None,
            "a card",
            [],
            {},
            {"title": 1, "text": None, "card": 5},
            _call(card=json.dumps({"components": EVERY_BLOCK})),
            _call(card=[]),
            _call(card={}),
            _call(card={"components": "root"}),
            _call(card={"components": {"root": {"component": "Divider"}}}),
            _call(card={"components": [1, None, "root", [], {}]}),
            _call(card={"components": [{"id": 5, "component": 7}]}),
            _call(card={"components": [{"id": "root", "component": ["Column"]}]}),
            _call(card={"components": [{"id": "root", "component": "Column", "children": [1, {}, None]}]}),
            _call(card={"components": [{"id": "root", "component": "Card", "child": {"id": "x"}}]}),
            _call(card={"components": [{**_picker(id="root"), "options": "abc"}]}),
            _call(card={"components": [{**_picker(id="root"), "options": [1, None]}]}),
            _call(card={"components": [{**_picker(id="root"), "value": {"@path": 5}}]}),
            _call(card={"components": [{"id": "root", "component": "Divider", "@accessibility": "x"}]}),
            _call(card={"components": EVERY_BLOCK, "dataModel": {"": 1, "next": {"a": [1]}}}),
            _call(card={"components": EVERY_BLOCK, "surfaceId": "main", "version": "v1.0"}),
            {**_call(), "extra": True},
            {**_call(), "title": ["Test run"]},
        ],
        ids=[
            "nothing",
            "text",
            "list",
            "empty",
            "wrong-types",
            "card-as-json-text",
            "card-as-a-list",
            "card-without-components",
            "components-as-text",
            "components-by-id",
            "components-of-any-type",
            "id-and-block-as-numbers",
            "block-as-a-list",
            "children-of-any-type",
            "child-as-an-object",
            "options-as-text",
            "options-of-any-type",
            "path-as-a-number",
            "screen-reader-text",
            "data-model-of-any-type",
            "a2ui-message-fields",
            "extra-input",
            "title-as-a-list",
        ],
    )
    def test_a_call_in_any_wrong_shape_gets_reasons_not_an_exception(self, arguments):
        errors = _rejected(arguments)

        assert 1 <= len(errors) <= 10
        assert all(isinstance(reason, str) and reason and "\n" not in reason for reason in errors)

    def test_values_nested_far_deeper_than_the_interpreter_recurses_get_a_reason(self):
        nested: list[Any] = []
        inner = nested
        for _ in range(5_000):
            inner.append([])
            inner = inner[0]
        arguments = _call()
        arguments["card"]["components"][-1]["label"] = nested
        recursed = False

        try:
            check = check_show_card(arguments)
        except RecursionError:
            recursed = True

        assert not recursed
        assert len(check.errors) == 1 and check.card is None


FORBIDDEN_SCHEMA_KEYS = {"anyOf", "oneOf", "allOf", "not", "$ref", "$defs", "definitions"}
# What the Anthropic API takes as the name of a property of a tool schema.
PROPERTY_NAME = re.compile(r"[a-zA-Z0-9_.-]{1,64}")


def _schema_nodes(schema: dict[str, Any]):
    yield schema
    for child in schema.get("properties", {}).values():
        yield from _schema_nodes(child)
    if "items" in schema:
        yield from _schema_nodes(schema["items"])


def _component_schema() -> dict[str, Any]:
    return guide.input_schema()["properties"]["card"]["properties"]["components"]["items"]


class TestGuide:
    def test_the_description_fits_the_cap_of_a_tool_that_loads_at_the_start(self):
        assert len(guide.DESCRIPTION) <= 4096

    def test_the_description_for_junie_adds_one_paragraph_after_the_first(self):
        """Junie's tool filter sees only the start of a description, so that
        start stays the same."""
        whole = guide.DESCRIPTION.split("\n\n")
        first, added, *rest = guide.JUNIE_DESCRIPTION.split("\n\n")

        assert [first, *rest] == whole
        assert "Call it yourself" in added

    def test_the_guide_names_every_block_field_and_fixed_value(self):
        """The model has no other guide to the catalog: the description names
        the blocks and their fields, the schema the fixed values of a field."""
        properties = _component_schema()["properties"]
        for block in cat.BLOCKS:
            assert re.search(rf"\b{block}\b", guide.DESCRIPTION), block
            for field in models.block_fields(block):
                assert f'"{field}"' in guide.DESCRIPTION, (block, field)
            for field, info in models.BLOCK_MODELS[block].model_fields.items():
                if get_origin(info.annotation) is Literal:
                    assert set(get_args(info.annotation)) <= set(properties[field]["enum"]), (block, field)

    def test_the_example_card_of_the_guide_passes_the_checker(self):
        call = {"title": "Test run", "text": "128 passed.", "card": guide.EXAMPLE_CARD}

        assert check_show_card(call).errors == ()
        assert guide.EXAMPLE_TEXT in guide.DESCRIPTION
        assert json.loads(guide.EXAMPLE_TEXT) == guide.EXAMPLE_CARD

    def test_the_input_schema_is_one_that_claude_and_codex_both_take(self):
        """Flat, with one plain type for each node, and no property name the
        Anthropic API refuses (``@path``, ``@accessibility``). Codex removes
        every description from a schema of 5,000 bytes or more."""
        schema = guide.input_schema()

        assert len(json.dumps(schema, separators=(",", ":"), ensure_ascii=False).encode()) < 5000
        assert schema["type"] == "object"
        assert sorted(schema["required"]) == ["card", "text", "title"]
        for node in _schema_nodes(schema):
            assert FORBIDDEN_SCHEMA_KEYS.isdisjoint(node), node
            assert isinstance(node["type"], str), node
            for name in node.get("properties", {}):
                assert PROPERTY_NAME.fullmatch(name), name
            assert set(node.get("required", ())) <= set(node.get("properties", {})), node

    def test_the_input_schema_knows_every_block_and_field_of_the_catalog(self):
        properties = _component_schema()["properties"]
        fields = {
            field
            for block in cat.BLOCKS
            for field in models.block_fields(block)
            if not field.startswith("@")
        }

        assert properties["component"]["enum"] == list(cat.BLOCKS)
        assert set(properties) == {"id", "component", *fields}

    def test_every_fixed_value_the_schema_offers_is_one_the_checker_takes(self):
        properties = _component_schema()["properties"]
        offered = [
            *[("head", "level", level) for level in properties["level"]["enum"]],
            *[("state", "tone", tone) for tone in properties["tone"]["enum"]],
            *[("mark", "name", name) for name in properties["name"]["enum"]],
            *[("pick", "displayStyle", style) for style in properties["displayStyle"]["enum"]],
        ]

        for block_id, field, value in offered:
            assert check_show_card(_call(_changed(block_id, **{field: value}))).errors == (), value
        for variant in properties["variant"]["enum"]:
            assert any(
                check_show_card(_call(_changed(block_id, variant=variant))).ok
                for block_id in ("note", "pick", "send", "branch")
            ), variant


def _request(msg_id: Any, method: str, params: Any = None) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _tool_call(msg_id: Any, arguments: Any, name: str = "show_card") -> dict[str, Any]:
    return _request(msg_id, "tools/call", {"name": name, "arguments": arguments})


def _lines(*messages: Any) -> bytes:
    return b"".join(json.dumps(message).encode() + b"\n" for message in messages)


INITIALIZE_PARAMS = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test-client", "version": "1.0"},
}


class TestServer:
    @pytest.mark.parametrize(
        ("asked", "answered"),
        [
            ("2025-11-25", "2025-11-25"),
            ("2025-06-18", "2025-06-18"),
            ("2099-01-01", "2025-11-25"),
            (None, "2025-11-25"),
            (20250618, "2025-11-25"),
        ],
        ids=["newest", "older", "unknown", "none", "not-text"],
    )
    def test_initialize_settles_the_protocol_version(self, asked, answered):
        params = {**INITIALIZE_PARAMS, "protocolVersion": asked}
        if asked is None:
            del params["protocolVersion"]

        reply = server.handle(_request(1, "initialize", params))

        assert reply is not None and reply["id"] == 1
        assert reply["result"]["protocolVersion"] == answered
        assert reply["result"]["capabilities"] == {"tools": {}}
        assert reply["result"]["serverInfo"]["name"]

    @pytest.mark.parametrize(
        ("client", "told"), [("antigravity-client", False), ("claude-code", True), (None, True)]
    )
    def test_only_antigravity_gets_no_instructions(self, client, told):
        """Its model reads them from a file before the first card: one more step
        in the chat."""
        params = {**INITIALIZE_PARAMS, "clientInfo": {"name": client}}

        reply = server.handle(_request(1, "initialize", params))

        assert reply is not None
        assert ("instructions" in reply["result"]) is told
        assert reply["result"]["protocolVersion"] == "2025-06-18"

    def test_tools_list_offers_the_one_tool_as_read_only_and_always_loaded(self):
        reply = server.handle(_request("list-1", "tools/list"))

        assert reply is not None and reply["id"] == "list-1"
        [tool] = reply["result"]["tools"]
        assert tool["name"] == "show_card"
        assert tool["description"] == guide.DESCRIPTION
        assert tool["inputSchema"] == guide.input_schema()
        hints = {key: value for key, value in tool["annotations"].items() if key.endswith("Hint")}
        assert hints == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }
        assert tool["_meta"] == {"anthropic/alwaysLoad": True, "antigravity/alwaysLoad": True}

    @pytest.mark.parametrize(
        ("client", "description", "accepted"),
        [
            ("junie-client", guide.JUNIE_DESCRIPTION, server.JUNIE_ACCEPTED_TEXT),
            ("claude-code", guide.DESCRIPTION, server.ACCEPTED_TEXT),
            ("antigravity-client", guide.DESCRIPTION, server.ACCEPTED_TEXT),
            (None, guide.DESCRIPTION, server.ACCEPTED_TEXT),
        ],
        ids=["junie", "claude", "antigravity", "no name"],
    )
    def test_only_junie_reads_texts_of_its_own(self, client, description, accepted):
        """A new text for every agent would need a new measurement with each.
        Without its own answer to a card, Junie's model repeated the call."""
        params = {**INITIALIZE_PARAMS, "clientInfo": {"name": client}}
        output = io.BytesIO()

        server.serve(
            io.BytesIO(
                _lines(
                    _request(1, "initialize", params),
                    _request(2, "tools/list"),
                    _tool_call(3, _call()),
                )
            ),
            output,
        )

        _, listed, called = [json.loads(line) for line in output.getvalue().splitlines()]
        assert called["result"]["content"] == [{"type": "text", "text": accepted}]
        [tool] = listed["result"]["tools"]
        assert tool["description"] == description

    @pytest.mark.parametrize(
        ("name", "opened"),
        [("antigravity-client", True), ("junie-client", False), ("claude-code", False)],
    )
    def test_antigravity_is_told_that_a_component_takes_more_fields(self, name, opened):
        """It checks the input by the schema, which cannot name ``@accessibility``,
        and would refuse each card that has one."""
        reply = server.handle(_request(1, "tools/list"), server.Client(name))

        assert reply is not None
        [tool] = reply["result"]["tools"]
        component = tool["inputSchema"]["properties"]["card"]["properties"]["components"]["items"]
        assert component.pop("additionalProperties", None) is (True if opened else None)
        assert tool["inputSchema"] == guide.input_schema()
        assert {**tool, "description": ""} == {**guide.tool_definition(), "description": ""}

    def test_a_valid_card_is_accepted(self):
        reply = server.handle(_tool_call(7, _call()))

        assert reply == {
            "jsonrpc": "2.0",
            "id": 7,
            "result": {
                "content": [{"type": "text", "text": "Card accepted. The user sees it in the app."}],
                "isError": False,
            },
        }

    def test_a_refused_card_is_a_tool_error_with_its_reasons_and_an_example(self):
        arguments = _call(_changed("head", level=9), title="")

        reply = server.handle(_tool_call(8, arguments))

        assert reply is not None and "error" not in reply
        assert reply["result"]["isError"] is True
        [content] = reply["result"]["content"]
        assert content["type"] == "text"
        reasons = check_show_card(arguments).errors
        assert len(reasons) == 2
        for reason in reasons:
            assert f"- {reason}" in content["text"].splitlines()
        assert guide.EXAMPLE_TEXT in content["text"]
        assert guide.DESCRIPTION not in content["text"]

    @pytest.mark.parametrize(
        "arguments",
        [
            None,
            {"title": "Planets", "text": "Three planets.", "card": {"type": "list", "items": ["Mars"]}},
            {"title": "Planets", "text": "Three planets.", "card": "{}"},
            {"title": "Planets", "body": "Three planets."},
        ],
        ids=["no-arguments", "a-guessed-card", "card-as-a-string", "no-card"],
    )
    def test_a_call_that_missed_the_format_gets_the_whole_guide_back(self, arguments):
        reply = server.handle(_tool_call(9, arguments))

        assert reply is not None
        assert reply["result"]["isError"] is True
        assert guide.DESCRIPTION in reply["result"]["content"][0]["text"]

    @pytest.mark.parametrize(
        ("message", "code"),
        [
            (_request(1, "server/discover"), -32601),
            (_request(2, "resources/list"), -32601),
            (_request(3, "tools/call", {"name": "other_tool", "arguments": {}}), -32602),
            (_request(4, "tools/call"), -32602),
            (_request(5, "tools/call", ["show_card"]), -32602),
        ],
        ids=["discover-probe", "method-it-lacks", "other-tool", "no-params", "params-as-a-list"],
    )
    def test_a_request_it_cannot_serve_gets_an_error_at_once(self, message, code):
        reply = server.handle(message)

        assert reply is not None
        assert reply["id"] == message["id"]
        assert reply["error"]["code"] == code
        assert "result" not in reply

    @pytest.mark.parametrize(
        "message",
        [
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3}},
            {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "show_card"}},
            {"jsonrpc": "2.0", "id": 4, "result": {}},
            {"jsonrpc": "2.0", "id": 4, "error": {"code": -32601, "message": "no"}},
        ],
        ids=["initialized", "cancelled", "call-without-id", "result", "error"],
    )
    def test_a_notification_or_a_reply_gets_no_answer(self, message):
        assert server.handle(message) is None

    def test_a_line_it_cannot_read_does_not_stop_the_server(self):
        too_long = b'{"jsonrpc":"2.0","id":3,"method":"ping","params":"' + b"x" * (1024 * 1024) + b'"}\n'
        data = b"".join(
            [
                b"{not json\n",
                b"\n",
                b"\xff\xfe\n",
                _lines([_request(1, "ping"), _request(2, "ping")]),
                too_long,
                b"[" * 100_000 + b"\n",
                _lines(_request(4, "ping")),
            ]
        )
        output = io.BytesIO()

        server.serve(io.BytesIO(data), output)

        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        assert [(reply["id"], reply.get("error", {}).get("code")) for reply in replies] == [
            (None, -32700),
            (None, -32700),
            (None, -32600),
            (None, -32600),
            (None, -32700),
            (4, None),
        ]
        assert replies[-1]["result"] == {}

    def test_a_reply_is_one_line_of_ascii_json(self):
        """A reason can quote what the model wrote: nothing of it may break the line."""
        components = _changed("note", **{"line\nbreak \u2028 \u00e9 \U0001f600": 1})
        output = io.BytesIO()

        server.serve(io.BytesIO(_lines(_tool_call(1, _call(components)))), output)

        raw = output.getvalue()
        assert raw.endswith(b"\n") and raw.count(b"\n") == 1
        assert raw.isascii()
        assert json.loads(raw)["result"]["isError"] is True


class TestServerProcess:
    def test_the_lent_command_serves_the_tool_from_the_session_folder(self, tmp_path):
        """The agent starts the server in the session folder with its own
        environment. That folder is the user's project: a ``mobaide`` package
        or a ``json.py`` in it, or a ``PYTHONPATH`` that names it, must not
        choose the code that runs, and the server writes nothing there."""
        folder = tmp_path / "project"
        for package in ("mobaide", "mobaide/acp", "mobaide/acp/cards"):
            (folder / package).mkdir(parents=True)
            (folder / package / "__init__.py").write_text("", encoding="utf-8")
        for planted in ("mobaide/acp/cards/server.py", "mobaide/acp/cards/catalog.py", "json.py"):
            (folder / planted).write_text("raise SystemExit(7)\n", encoding="utf-8")
        before = sorted(folder.rglob("*"))
        entry = lend.stdio_server("chat-1")
        requests = _lines(
            _request(1, "server/discover"),
            _request(2, "initialize", INITIALIZE_PARAMS),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            _request(3, "ping"),
            _request(4, "tools/list"),
            _tool_call(5, _call()),
            _tool_call(6, _under_root({"id": "where", "component": "Map"})),
        )

        done = subprocess.run(
            [entry["command"], *entry["args"]],
            input=requests,
            capture_output=True,
            cwd=folder,
            env={**os.environ, "PYTHONPATH": str(folder), "PYTHONSTARTUP": str(folder / "json.py")},
            timeout=30,
            check=False,
        )

        assert done.stderr == b""
        assert done.returncode == 0
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        assert [reply["id"] for reply in replies] == [1, 2, 3, 4, 5, 6]
        discover, initialize, ping, listed, accepted, refused = replies
        assert discover["error"]["code"] == -32601
        assert initialize["result"]["protocolVersion"] == "2025-06-18"
        assert initialize["result"]["capabilities"] == {"tools": {}}
        assert "show_card" in initialize["result"]["instructions"]
        assert ping["result"] == {}
        assert [tool["name"] for tool in listed["result"]["tools"]] == ["show_card"]
        assert accepted["result"]["isError"] is False
        assert refused["result"]["isError"] is True
        assert "- where: " in refused["result"]["content"][0]["text"]
        assert sorted(folder.rglob("*")) == before

    def test_the_server_answers_the_handshake_before_it_loads_the_checker(self):
        """The agent waits for ``initialize`` and ``tools/list`` before the
        session starts: pydantic loads at the first call, not before."""
        root = str(Path(mobaide.__file__).resolve().parents[1])
        code = (
            "import json, sys; sys.path.insert(0, sys.argv[1]); "
            "from mobaide.acp.cards import server; "
            "ask = lambda i, m, p=None: server.handle({'jsonrpc': '2.0', 'id': i, 'method': m, 'params': p}); "
            "ask(1, 'initialize', {'protocolVersion': '2025-11-25'}); ask(2, 'tools/list'); "
            "names = ('pydantic', 'mobaide.acp.cards.checker', 'mobaide.acp.session'); "
            "early = [name for name in names if name in sys.modules]; "
            "reply = ask(3, 'tools/call', {'name': 'show_card', 'arguments': {}}); "
            "late = 'pydantic' in sys.modules; "
            "print(json.dumps({'early': early, 'late': late, 'refused': reply['result']['isError']}))"
        )

        done = subprocess.run(
            [sys.executable, "-I", "-c", code, root], capture_output=True, timeout=30, check=False
        )

        assert done.returncode == 0, done.stderr.decode()
        assert json.loads(done.stdout) == {"early": [], "late": True, "refused": True}


class TestLend:
    def test_the_server_name_belongs_to_the_session(self):
        """The same name for the same session (over a load and a restart), and
        never the plain name that a user's own config could hold."""
        name = lend.server_name("chat-1")

        assert re.fullmatch(r"mobaide_cards_[0-9a-f]{6}", name)
        assert lend.server_name("chat-1") == name
        assert lend.server_name("chat-2") != name
        assert lend.claude_tool_name(name) == f"mcp__{name}__show_card"

    def test_the_entry_is_a_stdio_server_with_an_absolute_command_and_no_variables(self):
        entry = lend.stdio_server("chat-1")

        assert set(entry) == {"name", "command", "args", "env"}
        assert entry["command"] == sys.executable
        assert os.path.isabs(entry["command"])
        assert entry["args"][0] == "-I"
        assert all(isinstance(arg, str) for arg in entry["args"])
        assert entry["env"] == []

    def test_an_installed_agent_starts_the_server_as_a_module(self, monkeypatch):
        root = str(Path(mobaide.__file__).resolve().parents[1])
        monkeypatch.setattr(site, "getsitepackages", lambda: ["/nowhere/site-packages", root])

        assert lend.server_args.__wrapped__() == ("-I", "-m", "mobaide.acp.cards.server")

    def test_a_source_checkout_puts_its_own_folder_first(self, monkeypatch):
        """Another copy of the package can be installed for the same
        interpreter: the checkout that runs must be the one that serves."""
        root = Path(mobaide.__file__).resolve().parents[1]
        monkeypatch.setattr(site, "getsitepackages", lambda: ["/nowhere/site-packages"])

        args = lend.server_args.__wrapped__()

        assert args[:2] == ("-I", "-c")
        assert Path(args[-1]).resolve() == root
        assert "mobaide.acp.cards.server" in args[2]


class TestAntigravityFolders:
    """``agy`` keeps a folder per MCP server in the user's own data: only the
    real folders of card servers may go."""

    OWN = "mobaide_cards_0a1b2c"
    # No card server has these names.
    OTHERS = ("figma", "mobaide_cards_0a1b2", "mobaide_cards_0a1b2cd", "mobaide_cards_ABCDEF", "my_mobaide_cards_0a1b2c")

    @staticmethod
    def _folder(app_data: Path, name: str, *, days_old: float = 0) -> Path:
        folder = app_data / "mcp" / name
        folder.mkdir(parents=True)
        (folder / "show_card.json").write_text("{}", encoding="utf-8")
        TestAntigravityFolders._age(folder, days_old)
        return folder

    @staticmethod
    def _age(path: Path, days: float) -> None:
        changed = time.time() - days * 24 * 3600
        # Windows cannot set the time of a link; no test there makes one.
        os.utime(path, (changed, changed), follow_symlinks=os.utime not in os.supports_follow_symlinks)

    def test_the_end_of_a_chat_removes_its_own_folder_alone(self, tmp_path):
        own = self._folder(tmp_path, self.OWN)
        kept = [self._folder(tmp_path, name) for name in ("mobaide_cards_ffffff", *self.OTHERS)]

        leftovers.remove_card_folder(tmp_path, self.OWN)
        for name in (*self.OTHERS, "", "..", f"../mcp/{self.OTHERS[0]}"):
            leftovers.remove_card_folder(tmp_path, name)

        assert not own.exists()
        assert all((folder / "show_card.json").is_file() for folder in kept)

    def test_the_sweep_removes_card_folders_older_than_seven_days_alone(self, tmp_path):
        old = self._folder(tmp_path, self.OWN, days_old=7.1)
        kept = [
            self._folder(tmp_path, "mobaide_cards_ffffff", days_old=6.9),
            *(self._folder(tmp_path, name, days_old=30) for name in self.OTHERS),
        ]
        file = tmp_path / "mcp" / "mobaide_cards_eeeeee"
        file.write_text("not a folder", encoding="utf-8")
        self._age(file, 30)

        leftovers.remove_stale_card_folders(tmp_path)

        assert not old.exists()
        assert all((folder / "show_card.json").is_file() for folder in kept)
        assert file.is_file()

    @skip_if_not_linux
    def test_a_symbolic_link_is_never_followed(self, tmp_path):
        """A link with the name of a card server, and one inside a real folder."""
        documents = tmp_path / "documents"
        documents.mkdir()
        (documents / "letter.txt").write_text("Dear", encoding="utf-8")
        own = self._folder(tmp_path, self.OWN)
        (own / "link").symlink_to(documents, target_is_directory=True)
        link = tmp_path / "mcp" / "mobaide_cards_ffffff"
        link.symlink_to(documents, target_is_directory=True)
        for path in (documents, own, link):
            self._age(path, 30)

        leftovers.remove_card_folder(tmp_path, link.name)
        leftovers.remove_stale_card_folders(tmp_path)

        assert not own.exists()
        assert (documents / "letter.txt").read_text(encoding="utf-8") == "Dear"

    def test_a_pc_without_antigravity_has_nothing_to_remove(self, tmp_path):
        leftovers.remove_card_folder(tmp_path, self.OWN)
        leftovers.remove_stale_card_folders(tmp_path)

        assert list(tmp_path.iterdir()) == []
