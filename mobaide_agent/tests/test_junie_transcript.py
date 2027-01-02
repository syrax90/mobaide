"""The ``show_card`` calls in Junie's own record of a session
(``mobaide/acp/junie_transcript.py``): which lines of ``events.jsonl`` give a
call, and what gives nothing (a bad line, a missing file, an id that is a path)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mobaide.acp.cards.forms import CardCall
from mobaide.acp.fake_agent import CARD_FORM, CARD_UNKNOWN_BLOCK
from mobaide.acp.junie_transcript import stored_card_calls

SERVER = "mobaide_cards_0a1b2c"
SESSION = "session-261116-204456-ieyl"


def _line(step: str, arguments: Any, *, agent: str = "MainAgent", **fields: Any) -> bytes:
    """One update of an MCP call, as Junie 26.12 writes it."""
    text = arguments if isinstance(arguments, str) else "\n" + json.dumps(arguments, indent=4)
    detail = {
        "kind": "McpBlockUpdatedEvent",
        "stepId": step,
        "toolName": f"{SERVER}/show_card",
        "input": text,
        "agent": {"kind": agent},
        **fields,
    }
    return json.dumps({"event": {"agentEvent": detail}}).encode() + b"\n"


def _store(junie_dir: Path, *lines: bytes, session: str = SESSION) -> None:
    folder = junie_dir / "sessions" / session
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "events.jsonl").write_bytes(b"".join(lines))


def test_each_card_call_has_its_last_whole_input_and_its_agent(tmp_path):
    _store(
        tmp_path,
        _line("c1", CARD_UNKNOWN_BLOCK),
        _line("c1", CARD_FORM),
        _line("c1", json.dumps(CARD_FORM)[:-20]),
        _line("c1", CARD_UNKNOWN_BLOCK, toolName=None),
        _line("c2", CARD_FORM, agent="SubAgent"),
        _line("c3", CARD_FORM, toolName=f"{SERVER}/other_tool"),
        _line("c4", CARD_FORM, toolName="figma/show_card"),
        _line("c5", CARD_FORM, kind="ToolBlockUpdatedEvent"),
    )

    assert stored_card_calls(tmp_path, SESSION) == {
        "c1": CardCall(SERVER, CARD_FORM),
        "c2": CardCall(SERVER, CARD_FORM, nested=True),
    }


def test_a_line_it_cannot_read_does_not_hide_the_other_calls(tmp_path):
    whole = _line("c1", CARD_FORM)
    _store(
        tmp_path,
        whole[:200] + b"\n",
        b'["McpBlockUpdatedEvent", "show_card"]\n',
        b'{"event": null, "note": "McpBlockUpdatedEvent show_card"}\n',
        b'{"event": {"agentEvent": "McpBlockUpdatedEvent show_card"}}\n',
        b"\xff\xfe McpBlockUpdatedEvent show_card\n",
        _line("c0", CARD_FORM, stepId=None),
        b"\n",
        whole,
        # Junie still writes the last line.
        _line("c2", CARD_FORM)[:-40],
    )

    assert stored_card_calls(tmp_path, SESSION) == {"c1": CardCall(SERVER, CARD_FORM)}


def test_a_session_without_a_record_has_no_calls(tmp_path):
    assert stored_card_calls(tmp_path / "no-junie", SESSION) == {}

    (tmp_path / "sessions" / SESSION / "events.jsonl").mkdir(parents=True)
    assert stored_card_calls(tmp_path, SESSION) == {}


@pytest.mark.parametrize("session", ["../outside", "inside/deeper", ".", "..", ""])
def test_an_id_that_is_a_path_reads_nothing(tmp_path, session):
    """A client can send the id. Each of these would find a file with a card."""
    _store(tmp_path, _line("c1", CARD_FORM))
    _store(tmp_path, _line("c1", CARD_FORM), session=session)

    assert stored_card_calls(tmp_path, SESSION) != {}
    assert stored_card_calls(tmp_path, session) == {}


def test_an_absolute_path_as_the_id_reads_nothing(tmp_path):
    _store(tmp_path / "other", _line("c1", CARD_FORM))

    assert stored_card_calls(tmp_path, str(tmp_path / "other" / "sessions" / SESSION)) == {}
