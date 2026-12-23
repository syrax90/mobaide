"""Daily byte budgets of dev-server previews.

Bytes are counted in memory for every message of a preview socket (socket.py)
and written to ``preview_usage`` every 60 s and at shutdown. The first check of
an account on a day reads the stored count once; later checks are in memory. One
lock keeps a read and a write of the same counts apart, so a count is neither
lost nor added twice.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..db.database import Database

USAGE_RETENTION_DAYS = 35


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def usage_cutoff_day() -> str:
    """The oldest UTC day whose usage rows are kept."""
    oldest = datetime.now(timezone.utc).date() - timedelta(days=USAGE_RETENTION_DAYS)
    return oldest.isoformat()


class UsageMeter:
    def __init__(self, db: "Database", *, user_daily_bytes: int, global_daily_bytes: int) -> None:
        self._db = db
        self._user_limit = user_daily_bytes
        self._global_limit = global_daily_bytes
        # Accounts with a limit from ``set_limit``; the others have ``_user_limit``.
        self._limits: dict[str, int] = {}
        # Not yet written: (user_id, day) -> bytes.
        self._pending: dict[tuple[str, str], int] = {}
        # Loaded totals, kept current in memory.
        self._used: dict[tuple[str, str], int] = {}
        self._global: dict[str, int] = {}
        self._lock = asyncio.Lock()

    def set_limit(self, user_id: str, daily_bytes: int) -> None:
        self._limits[user_id] = daily_bytes

    def add(self, user_id: str, count: int) -> None:
        if count <= 0:
            return
        day = today()
        key = (user_id, day)
        self._pending[key] = self._pending.get(key, 0) + count
        if key in self._used:
            self._used[key] += count
        if day in self._global:
            self._global[day] += count

    def over(self, user_id: str) -> bool:
        """Whether a loaded account or the whole relay used up today's
        budget. An account not loaded today reads as not over, so callers
        use ``check``, which loads it (also after 00:00 UTC on an open
        stream)."""
        day = today()
        used = self._used.get((user_id, day))
        limit = self._limits.get(user_id, self._user_limit)
        if used is not None and limit and used >= limit:
            return True
        total = self._global.get(day)
        return total is not None and bool(self._global_limit) and total >= self._global_limit

    async def check(self, user_id: str) -> bool:
        """Load today's counts when needed; True when the budget is used up.
        In memory once the day is loaded, so it is cheap for every message."""
        day = today()
        if (user_id, day) not in self._used or day not in self._global:
            async with self._lock:
                key = (user_id, day)
                if key not in self._used:
                    stored = await self._db.get_preview_bytes(user_id, day)
                    self._used[key] = stored + self._pending.get(key, 0)
                if day not in self._global:
                    stored = await self._db.get_preview_bytes_total(day)
                    self._global[day] = stored + sum(
                        count for (_, pending_day), count in self._pending.items()
                        if pending_day == day
                    )
        return self.over(user_id)

    async def flush(self) -> None:
        async with self._lock:
            pending, self._pending = self._pending, {}
            day = today()
            self._used = {key: v for key, v in self._used.items() if key[1] == day}
            self._global = {d: v for d, v in self._global.items() if d == day}
            if not pending:
                return
            try:
                await self._db.add_preview_usage(
                    [(user_id, row_day, count) for (user_id, row_day), count in pending.items()]
                )
            except BaseException:
                # Written on the next round instead.
                for key, count in pending.items():
                    self._pending[key] = self._pending.get(key, 0) + count
                raise
