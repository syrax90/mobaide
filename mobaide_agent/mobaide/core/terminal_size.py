"""The last terminal size a client asserted, kept across agent restarts.

A session the agent starts on its own (Auto Scan) has no client to size it, so
it spawns at this size instead of the 80-column default that would be baked
into the replayed scrollback.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from mobaide.agent._env_writer import atomic_write

logger = logging.getLogger(__name__)

TERMINAL_SIZE_FILE_NAME = "terminal_size.json"

# A frame outside these bounds is a client bug, never a real screen.
_MIN_ROWS, _MIN_COLS = 2, 10
_MAX_DIMENSION = 1000


def _valid_size(rows: object, cols: object) -> tuple[int, int] | None:
    if type(rows) is not int or type(cols) is not int:
        return None
    if _MIN_ROWS <= rows <= _MAX_DIMENSION and _MIN_COLS <= cols <= _MAX_DIMENSION:
        return rows, cols
    return None


class TerminalSizeMemory:
    """Remembers the most recent ``(rows, cols)`` any client asserted.

    ``path`` ``None`` keeps the value in memory only.
    """

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._size: tuple[int, int] | None = self._load()
        self._write_lock = asyncio.Lock()

    def _load(self) -> tuple[int, int] | None:
        if self._path is None:
            return None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            logger.warning("terminal_size.unreadable path=%s: %s", self._path, exc)
            return None
        if not isinstance(raw, dict):
            return None
        return _valid_size(raw.get("rows"), raw.get("cols"))

    @property
    def size(self) -> tuple[int, int] | None:
        """The last asserted ``(rows, cols)``, or ``None`` when none was seen."""
        return self._size

    async def record(self, rows: int, cols: int) -> None:
        """Remember a client-asserted size; never raises."""
        size = _valid_size(rows, cols)
        if size is None or size == self._size:
            return
        self._size = size
        if self._path is None:
            return
        # Serialised so a burst of resizes lands on disk as its last value.
        async with self._write_lock:
            size = self._size
            if size is None:
                return
            content = json.dumps({"rows": size[0], "cols": size[1]}) + "\n"
            try:
                await asyncio.to_thread(atomic_write, self._path, content)
            except OSError as exc:
                logger.warning("terminal_size.write_failed path=%s: %s", self._path, exc)
