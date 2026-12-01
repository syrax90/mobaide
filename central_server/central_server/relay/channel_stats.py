"""Counts of secure and plaintext device connections for the rollout gates.

Two views of the same thing:

* ``CHANNEL_CONNECTIONS`` — cumulative counts since the process started, by
  mode, agent version and device platform. The ``monitoring.sample`` log line
  carries them.
* ``mobile_devices.last_secure_at`` / ``last_plaintext_at`` — when each device
  last used each mode, so a gate can be checked one device at a time.

Neither holds content: only that a connection of one kind was made.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from typing import Any

logger = logging.getLogger(__name__)

MODE_SECURE = "secure"
MODE_PLAINTEXT = "plaintext"

CHANNEL_CONNECTIONS: Counter[str] = Counter()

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


def note_channel_use(
    app: Any, agent_id: str, device_id: str, mode: str, *, count: bool = True
) -> None:
    """Record that ``device_id`` used ``mode`` with ``agent_id``.

    Never delays the caller: the database work runs as its own task, and a
    failure there is logged and dropped. ``count=False`` records only the
    device time (an HTTP proxy request is not a connection).
    """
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


def reset_for_tests() -> None:
    CHANNEL_CONNECTIONS.clear()
    _last_touch.clear()
