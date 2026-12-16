"""The Mobaide card catalog: block names, fixed values and limits.

Constants only, and only the standard library: the tool server and the
session read them without loading the checker.
"""
from __future__ import annotations

from typing import Literal, get_args

A2UI_VERSION = "1.0"
# Opaque, as A2UI asks of a catalog id: it names this catalog, nothing more.
CATALOG_ID = "mobaide.com:cards.v1"
TOOL_NAME = "show_card"
# A2UI draws the component with this id first.
ROOT_ID = "root"

BlockName = Literal[
    "Text",
    "Heading",
    "Row",
    "Column",
    "Card",
    "List",
    "Divider",
    "Icon",
    "Button",
    "ChoicePicker",
    "CheckBox",
    "TextField",
    "Stat",
    "Tag",
]
BLOCKS: tuple[str, ...] = get_args(BlockName)

# Names from the A2UI v1.0 basic catalog; every client bundles these icons.
IconName = Literal[
    "add",
    "arrowForward",
    "attachFile",
    "check",
    "close",
    "delete",
    "download",
    "edit",
    "error",
    "folder",
    "help",
    "info",
    "lock",
    "play",
    "refresh",
    "search",
    "settings",
    "star",
    "stop",
    "warning",
]
ICONS: tuple[str, ...] = get_args(IconName)

Tone = Literal["neutral", "ok", "warn", "bad"]
TONES: tuple[str, ...] = get_args(Tone)
TextVariant = Literal["body", "caption"]
ChoiceVariant = Literal["mutuallyExclusive", "multipleSelection"]

# Of the tool input as compact JSON in UTF-8.
MAX_INPUT_BYTES = 32 * 1024
MAX_COMPONENTS = 60
# The root is level 1.
MAX_DEPTH = 8
MAX_CHILDREN = 20
MAX_BUTTONS = 4
MAX_LABEL = 120
# The text of a Tag and of a Stat.
MAX_SHORT_TEXT = 40
MAX_TEXT_BLOCK = 2000
MAX_TOTAL_TEXT = 8000
MAX_TITLE = 80
MAX_TEXT_VERSION = 4000
MIN_OPTIONS = 2
MAX_OPTIONS = 12
MAX_FIELD_VALUE = 500
# Of a component id, a path name and an option value.
MAX_NAME = 64
MAX_ERRORS = 10
