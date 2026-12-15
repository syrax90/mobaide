"""Read liveness of the agent's outbound WebSockets: the relay tunnel and
the preview socket.

The connection stamps each read from the socket, so a watchdog measures the
path, not the progress of a reader that is busy with a slow handler. On a dead
path the watchdog aborts the transport: a close waits for a send buffer that
never drains.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from websockets.asyncio.client import ClientConnection


class StampedConnection(ClientConnection):
    last_data_at = 0.0

    def data_received(self, data: bytes) -> None:
        self.last_data_at = time.monotonic()
        super().data_received(data)


async def wait_for_silence(
    ws: object,
    timeout: float,
    *,
    last_seen: Callable[[], float] = lambda: 0.0,
    clock: Callable[[], float] = time.monotonic,
) -> float:
    """Return the idle time once ``ws`` brought no data for ``timeout``
    seconds. ``last_seen`` gives a later mark of the caller's own."""
    step = min(5.0, timeout / 4)
    while True:
        await asyncio.sleep(step)
        arrived = getattr(ws, "last_data_at", 0.0)
        last = max(last_seen(), arrived if isinstance(arrived, float) else 0.0)
        idle = clock() - last
        if idle > timeout:
            return idle


def abort_transport(ws: object) -> None:
    transport = getattr(ws, "transport", None)
    if transport is not None and not transport.is_closing():
        transport.abort()
