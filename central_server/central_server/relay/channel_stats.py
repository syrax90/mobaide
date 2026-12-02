"""Counts of secure and plaintext device connections for the rollout gates.

Three views of the same thing:

* ``CHANNEL_CONNECTIONS`` and ``SECURE_CLOSES`` — cumulative counts since the
  process started: connections by mode, agent version and device platform,
  and secure connections that ended with a secure channel close code (4020 to
  4027), by code and platform. The ``monitoring.sample`` log line carries them.
* ``mobile_devices.last_secure_at`` / ``last_plaintext_at`` — when each device
  last used each mode, so a gate can be checked one device at a time.
* ``secure_channel_daily`` — per device and UTC day, the secure connections
  that opened and the ends with each secure channel close code. They wait in
  memory until the next flush, so a restart loses at most one interval.

None holds content: only that a connection of one kind was made or ended.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from .envelope import SECURE_CHANNEL_CLOSE_CODE_MAX, SECURE_CHANNEL_CLOSE_CODE_MIN

logger = logging.getLogger(__name__)

MODE_SECURE = "secure"
MODE_PLAINTEXT = "plaintext"

CHANNEL_CONNECTIONS: Counter[str] = Counter()
SECURE_CLOSES: Counter[str] = Counter()

EVENT_OPENED = "opened"
# The privacy policy's "operational logs": counts only, deleted with the account.
DAILY_RETENTION_DAYS = 35
_DAILY_PENDING_CAP = 20_000
_daily_pending: Counter[tuple[str, str, str]] = Counter()

_UNKNOWN = "unknown"
_KNOWN_PLATFORMS = frozenset({"android", "ios", "web"})
_MAX_VERSION_CHARS = 32
# An agent reports its own version text, so the number of keys needs a limit.
_MAX_COUNTER_KEYS = 256
_OTHER_VERSION = "other"
# One row write for each device and mode in this window.
_TOUCH_INTERVAL_SECONDS = 600.0
_TOUCH_MEMORY_CAP = 20_000

_last_touch: dict[tuple[str, str], float] = {}
_tasks: set[asyncio.Task] = set()


def _clean_version(version: object) -> str:
    if not isinstance(version, str) or not version:
        return _UNKNOWN
    kept = "".join(c for c in version if c.isalnum() or c in ".-+_")
    return kept[:_MAX_VERSION_CHARS] or _UNKNOWN


def _clean_platform(platform: object) -> str:
    if isinstance(platform, str) and platform.lower() in _KNOWN_PLATFORMS:
        return platform.lower()
    return _UNKNOWN


def channel_connection_counts() -> dict[str, int]:
    return dict(CHANNEL_CONNECTIONS)


def secure_close_counts() -> dict[str, int]:
    return dict(SECURE_CLOSES)


def close_event(code: int) -> str:
    return f"close_{code}"


def daily_cutoff_day() -> str:
    """The oldest UTC day whose daily counts are kept."""
    oldest = datetime.now(timezone.utc).date() - timedelta(days=DAILY_RETENTION_DAYS)
    return oldest.isoformat()


def _count_daily(device_id: str, event: str) -> None:
    key = (datetime.now(timezone.utc).date().isoformat(), device_id, event)
    if key not in _daily_pending and len(_daily_pending) >= _DAILY_PENDING_CAP:
        return
    _daily_pending[key] += 1


def note_channel_use(
    app: Any, agent_id: str, device_id: str, mode: str, *, count: bool = True
) -> None:
    """Record that ``device_id`` used ``mode`` with ``agent_id``.

    Never delays the caller: the database work runs as its own task, and a
    failure there is logged and dropped. ``count=False`` records only the
    device time (an HTTP proxy request is not a connection).
    """
    if count and mode == MODE_SECURE:
        _count_daily(device_id, EVENT_OPENED)
    now = time.monotonic()
    key = (device_id, mode)
    last = _last_touch.get(key)
    touch = last is None or now - last >= _TOUCH_INTERVAL_SECONDS
    if not count and not touch:
        return
    if touch:
        if len(_last_touch) >= _TOUCH_MEMORY_CAP:
            _last_touch.clear()
        _last_touch[key] = now
    conn = app.state.routing.get_agent(agent_id)
    agent_version = _clean_version(getattr(conn, "agent_version", None))
    task = asyncio.create_task(
        _record(app, device_id, mode, agent_version, count=count, touch=touch),
        name="relay-channel-stats",
    )
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _record(
    app: Any,
    device_id: str,
    mode: str,
    agent_version: str,
    *,
    count: bool,
    touch: bool,
) -> None:
    try:
        db = app.state.db
        if count:
            platform = _clean_platform(await db.get_mobile_device_platform(device_id))
            key = f"{mode}|{agent_version}|{platform}"
            if key not in CHANNEL_CONNECTIONS and len(CHANNEL_CONNECTIONS) >= _MAX_COUNTER_KEYS:
                key = f"{mode}|{_OTHER_VERSION}|{platform}"
            CHANNEL_CONNECTIONS[key] += 1
        if touch:
            await db.touch_mobile_device_channel(
                device_id, secure=mode == MODE_SECURE
            )
    except Exception:
        logger.warning("relay.channel_stats.record_failed mode=%s", mode, exc_info=True)


def note_secure_close(app: Any, device_id: str, code: int) -> None:
    """Record that a secure connection of ``device_id`` ended with ``code``.

    Only the codes that a side of the channel sends count (4020 to 4027): a
    normal close or a lost network says nothing about the channel. A
    handshake failure is an end with 4020.
    """
    if not SECURE_CHANNEL_CLOSE_CODE_MIN <= code <= SECURE_CHANNEL_CLOSE_CODE_MAX:
        return
    _count_daily(device_id, close_event(code))
    task = asyncio.create_task(
        _record_close(app, device_id, code), name="relay-channel-stats"
    )
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _record_close(app: Any, device_id: str, code: int) -> None:
    try:
        platform = _clean_platform(
            await app.state.db.get_mobile_device_platform(device_id)
        )
        SECURE_CLOSES[f"{code}|{platform}"] += 1
    except Exception:
        logger.warning("relay.channel_stats.close_record_failed code=%s", code, exc_info=True)


async def flush_daily_counts(db: Any) -> int:
    """Add the counts held in memory to ``secure_channel_daily``.

    Returns the number of rows written. A failed write loses those counts: the
    gate report reads a share, and one lost minute does not move it.
    """
    if not _daily_pending:
        return 0
    rows = [
        (day, device_id, event, count)
        for (day, device_id, event), count in _daily_pending.items()
    ]
    _daily_pending.clear()
    await db.add_secure_channel_daily_counts(rows)
    return len(rows)


def reset_for_tests() -> None:
    CHANNEL_CONNECTIONS.clear()
    SECURE_CLOSES.clear()
    _daily_pending.clear()
    _last_touch.clear()
