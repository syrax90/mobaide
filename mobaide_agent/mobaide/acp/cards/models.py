"""Pydantic models of the 19 blocks of the Mobaide card catalog.

The shape is A2UI v1.0: a component is a flat object with ``id``,
``component`` and its own fields, names its children by id, binds an input
to the data model with ``{"@path": "/name"}`` and carries
``@accessibility``. Fourteen blocks keep the names of the A2UI basic catalog;
Heading, Stat, Tag, Progress and Table are Mobaide's own. Against the basic
catalog, a Button has a ``label`` and no action (every button sends), every
input has a label and a bound value, a Slider holds whole numbers, a
DateTimeInput has no ``min`` and ``max``, and no field takes a function call.

The models check one component alone. What needs the whole card (the tree,
the data model, the totals) is in :mod:`.checker`.
"""
from __future__ import annotations

import unicodedata
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from . import catalog as cat


def is_name(value: object) -> bool:
    """A UAX #31 identifier (what A2UI asks of an id), of a bounded length."""
    return isinstance(value, str) and value.isidentifier() and len(value) <= cat.MAX_NAME


def without_format_marks(text: str) -> str:
    """The text without its zero-width marks, so as a reader sees it. The
    marks stay allowed in a card: emoji and several scripts need them."""
    if text.isascii():
        return text
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _visible(value: str) -> str:
    if not without_format_marks(value).strip():
        raise PydanticCustomError("blank", "must not be empty")
    return value


def _no_line_break(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise PydanticCustomError("multiline", "must be one line")
    return value


def _one_line(value: str) -> str:
    return _visible(_no_line_break(value))


def _path(value: str) -> str:
    name = value[1:]
    if value.startswith("/") and name.isidentifier() and len(name) > cat.MAX_NAME:
        raise PydanticCustomError(
            "path_long", "has a name longer than {limit} characters", {"limit": cat.MAX_NAME}
        )
    if not value.startswith("/") or not is_name(name):
        raise PydanticCustomError("path", 'must be "/" and a name, like "/size"')
    return value


def _option_value(value: str) -> str:
    if not value or len(value) > cat.MAX_NAME or value != value.strip() or "\n" in value or "\r" in value:
        raise PydanticCustomError("option_value", "must be a short name")
    return value


Label = Annotated[str, Field(max_length=cat.MAX_LABEL), AfterValidator(_one_line)]
ShortText = Annotated[str, Field(max_length=cat.MAX_SHORT_TEXT), AfterValidator(_one_line)]
Markdown = Annotated[str, Field(max_length=cat.MAX_TEXT_BLOCK), AfterValidator(_visible)]
Children = Annotated[list[str], Field(min_length=1, max_length=cat.MAX_CHILDREN)]
Header = Annotated[str, Field(max_length=cat.MAX_CELL), AfterValidator(_one_line)]
Cell = Annotated[str, Field(max_length=cat.MAX_CELL), AfterValidator(_no_line_break)]
SliderNumber = Annotated[int, Field(ge=-cat.MAX_SLIDER_NUMBER, le=cat.MAX_SLIDER_NUMBER)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Accessibility(_Strict):
    label: Label | None = None
    description: Label | None = None


class PathRef(_Strict):
    """Where an input keeps its value: one top-level key of the data model."""

    path: Annotated[str, AfterValidator(_path)] = Field(alias="@path")

    @property
    def name(self) -> str:
        return self.path[1:]


class Option(_Strict):
    label: Label
    # A key for the clients. Never shown and never sent: a tap sends labels.
    value: Annotated[str, AfterValidator(_option_value)]


class _Block(_Strict):
    id: str
    accessibility: Accessibility | None = Field(default=None, alias="@accessibility")


class Text(_Block):
    component: Literal["Text"]
    text: Markdown
    variant: cat.TextVariant = "body"


class Heading(_Block):
    component: Literal["Heading"]
    text: Label
    level: Literal[1, 2, 3] = 2


class Row(_Block):
    component: Literal["Row"]
    children: Children


class Column(_Block):
    component: Literal["Column"]
    children: Children


class Card(_Block):
    component: Literal["Card"]
    child: str


class List(_Block):
    component: Literal["List"]
    children: Children


class Divider(_Block):
    component: Literal["Divider"]


class Icon(_Block):
    component: Literal["Icon"]
    name: cat.IconName


class Button(_Block):
    component: Literal["Button"]
    label: Label
    variant: cat.ButtonVariant = "default"


class ChoicePicker(_Block):
    component: Literal["ChoicePicker"]
    label: Label
    variant: cat.ChoiceVariant = "mutuallyExclusive"
    displayStyle: cat.ChoiceStyle = "checkbox"
    filterable: bool = False
    options: Annotated[
        list[Option], Field(min_length=cat.MIN_OPTIONS, max_length=cat.MAX_FILTERABLE_OPTIONS)
    ]
    value: PathRef

    @model_validator(mode="after")
    def _many_options_need_a_filter(self) -> Self:
        if len(self.options) > cat.MAX_OPTIONS and not self.filterable:
            raise PydanticCustomError(
                "options_filter",
                '"options" has more than {limit} items. A longer list needs "filterable": true',
                {"limit": cat.MAX_OPTIONS},
            )
        return self


class CheckBox(_Block):
    component: Literal["CheckBox"]
    label: Label
    value: PathRef


class TextField(_Block):
    component: Literal["TextField"]
    label: Label
    variant: cat.FieldVariant = "shortText"
    # A hint in the empty field. Never a value and never sent.
    placeholder: Label | None = None
    value: PathRef


class Slider(_Block):
    component: Literal["Slider"]
    label: Label
    min: SliderNumber = 0
    max: SliderNumber
    # The number of equal parts between the ends, as in A2UI: one less than
    # the number of stops. Without it every whole number is a stop.
    steps: Annotated[int, Field(ge=1, le=cat.MAX_STEPS)] | None = None
    value: PathRef

    @model_validator(mode="after")
    def _stops_are_whole_numbers(self) -> Self:
        width = self.max - self.min
        if width <= 0:
            raise PydanticCustomError("slider_ends", '"max" must be greater than "min"')
        if self.steps is None and width > cat.MAX_STEPS:
            raise PydanticCustomError(
                "slider_wide",
                'a range wider than {limit} needs "steps", the number of equal parts',
                {"limit": cat.MAX_STEPS},
            )
        if self.steps is not None and width % self.steps:
            raise PydanticCustomError(
                "slider_steps",
                '"steps" must divide "max" - "min" evenly: {width} / {steps} is not a whole number',
                {"width": width, "steps": self.steps},
            )
        return self

    @property
    def step(self) -> int:
        """The distance between two stops."""
        return 1 if self.steps is None else (self.max - self.min) // self.steps


class DateTimeInput(_Block):
    component: Literal["DateTimeInput"]
    label: Label
    enableDate: bool = False
    enableTime: bool = False
    value: PathRef

    @model_validator(mode="after")
    def _has_a_part(self) -> Self:
        if not self.enableDate and not self.enableTime:
            raise PydanticCustomError(
                "date_time_parts", 'needs "enableDate": true, "enableTime": true or both'
            )
        return self


class Tab(_Strict):
    title: ShortText
    child: str


class Tabs(_Block):
    component: Literal["Tabs"]
    tabs: Annotated[list[Tab], Field(min_length=cat.MIN_TABS, max_length=cat.MAX_TABS)]


class Stat(_Block):
    component: Literal["Stat"]
    # The figure itself ("128", "98.2%"). Not ``value``: on an input that
    # field is a binding, and one field name keeps one type in the tool schema.
    text: ShortText
    label: Label
    tone: cat.Tone = "neutral"


class Tag(_Block):
    component: Literal["Tag"]
    text: ShortText
    tone: cat.Tone = "neutral"


class Progress(_Block):
    component: Literal["Progress"]
    label: Label
    # Not ``value``, for the reason given at Stat.
    percent: Annotated[int, Field(ge=0, le=100)]
    tone: cat.Tone = "neutral"


class Table(_Block):
    component: Literal["Table"]
    columns: Annotated[list[Header], Field(min_length=cat.MIN_COLUMNS, max_length=cat.MAX_COLUMNS)]
    rows: Annotated[list[list[Cell]], Field(min_length=1, max_length=cat.MAX_ROWS)]

    @model_validator(mode="after")
    def _one_cell_per_column(self) -> Self:
        for index, row in enumerate(self.rows):
            if len(row) != len(self.columns):
                raise PydanticCustomError(
                    "table_row",
                    '"rows[{index}]" has {cells} cells, but the table has {columns} columns',
                    {"index": index, "cells": len(row), "columns": len(self.columns)},
                )
        return self


Block = (
    Text
    | Heading
    | Row
    | Column
    | Card
    | List
    | Divider
    | Icon
    | Button
    | ChoicePicker
    | CheckBox
    | TextField
    | Stat
    | Tag
    | Slider
    | DateTimeInput
    | Tabs
    | Progress
    | Table
)
Input = ChoicePicker | CheckBox | TextField | Slider | DateTimeInput

BLOCK_MODELS: dict[str, type[_Block]] = {
    "Text": Text,
    "Heading": Heading,
    "Row": Row,
    "Column": Column,
    "Card": Card,
    "List": List,
    "Divider": Divider,
    "Icon": Icon,
    "Button": Button,
    "ChoicePicker": ChoicePicker,
    "CheckBox": CheckBox,
    "TextField": TextField,
    "Stat": Stat,
    "Tag": Tag,
    "Slider": Slider,
    "DateTimeInput": DateTimeInput,
    "Tabs": Tabs,
    "Progress": Progress,
    "Table": Table,
}


def block_fields(name: str) -> tuple[str, ...]:
    """The fields of a block as the card writes them, without id and component."""
    fields = BLOCK_MODELS[name].model_fields
    return tuple(
        info.alias or key for key, info in fields.items() if key not in ("id", "component")
    )


def children_of(block: _Block) -> tuple[str, ...]:
    if isinstance(block, (Row, Column, List)):
        return tuple(block.children)
    if isinstance(block, Card):
        return (block.child,)
    if isinstance(block, Tabs):
        return tuple(tab.child for tab in block.tabs)
    return ()
