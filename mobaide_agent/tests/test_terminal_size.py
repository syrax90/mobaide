"""Tests for TerminalSizeMemory: the client-asserted terminal size that Auto
Scan sessions spawn at, persisted across agent restarts."""

from __future__ import annotations

import pytest

from mobaide.core.terminal_size import TerminalSizeMemory


class TestPersistence:
    async def test_recorded_size_survives_a_restart(self, tmp_path):
        path = tmp_path / "state" / "terminal_size.json"
        memory = TerminalSizeMemory(path)
        assert memory.size is None

        await memory.record(40, 132)
        await memory.record(50, 100)

        assert memory.size == (50, 100)
        assert TerminalSizeMemory(path).size == (50, 100)

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param("{not json", id="corrupt"),
            pytest.param("[40, 132]", id="not_an_object"),
            pytest.param('{"rows": 1, "cols": 132}', id="out_of_bounds"),
            pytest.param('{"rows": "40", "cols": 132}', id="wrong_type"),
        ],
    )
    def test_unusable_file_loads_as_no_size(self, tmp_path, content):
        path = tmp_path / "terminal_size.json"
        path.write_text(content, encoding="utf-8")

        assert TerminalSizeMemory(path).size is None

    async def test_write_failure_keeps_the_size_in_memory(self, tmp_path):
        blocker = tmp_path / "blocker"
        blocker.write_text("", encoding="utf-8")
        memory = TerminalSizeMemory(blocker / "terminal_size.json")

        await memory.record(40, 132)

        assert memory.size == (40, 132)


class TestRecordValidation:
    @pytest.mark.parametrize(
        ("rows", "cols"),
        [
            pytest.param(1, 120, id="rows_below_min"),
            pytest.param(40, 9, id="cols_below_min"),
            pytest.param(1001, 120, id="rows_above_max"),
            pytest.param(40, 1001, id="cols_above_max"),
            pytest.param(True, 120, id="bool_rows"),
        ],
    )
    async def test_invalid_size_keeps_the_last_valid_one(self, tmp_path, rows, cols):
        path = tmp_path / "terminal_size.json"
        memory = TerminalSizeMemory(path)
        await memory.record(40, 132)

        await memory.record(rows, cols)

        assert memory.size == (40, 132)
        assert TerminalSizeMemory(path).size == (40, 132)

    async def test_bounds_are_inclusive(self):
        memory = TerminalSizeMemory(None)

        await memory.record(2, 10)
        assert memory.size == (2, 10)

        await memory.record(1000, 1000)
        assert memory.size == (1000, 1000)
