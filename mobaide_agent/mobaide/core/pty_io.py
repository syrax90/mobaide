"""Event-loop PTY I/O for one terminal session: the readiness path.

The thread path parks one default-pool thread per session in a blocking
``os.read``. Idle sessions then hold every pool thread, so keystrokes, stops
and ``asyncio.to_thread`` jobs wait until some session prints. This
path watches the PTY master from the event loop instead. A persistent
``add_reader`` callback does one non-blocking read per wake-up. Writes go
through a FIFO per session that waits for room with ``add_writer``.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypeGuard

from .pty_backend import PollablePtyBackend, PtyBackend

logger = logging.getLogger(__name__)

PtyIoMode = Literal["readiness", "thread"]

# Bytes per read, as on the thread path. Readiness is level-triggered, so the
# callback runs again while output remains; one read per call keeps the chunk
# size and event rate that the 64-slot event queue was sized for.
READ_CHUNK_BYTES = 4096

# Cap on terminal-query replies (DA, OSC colour, OSC 7501) queued behind a
# PTY that takes no input. Replies past it are dropped and counted. User
# writes need no cap: each input pump awaits its own write.
REPLY_QUEUE_CAP_BYTES = 64 * 1024


def resolve_pty_io_mode(setting: str | None = None, platform: str | None = None) -> PtyIoMode:
    """The PTY I/O path for a ``PTY_IO_MODE`` value.

    ``auto`` means readiness on macOS and the thread path on every other
    platform. ``None`` reads the process environment. An unknown value counts
    as ``auto``.
    """
    raw = os.environ.get("PTY_IO_MODE", "auto") if setting is None else setting
    value = raw.strip().lower()
    if value == "readiness":
        return "readiness"
    if value == "thread":
        return "thread"
    if value not in ("auto", ""):
        logger.warning("session.pty_io unknown PTY_IO_MODE=%r, using auto", raw)
    return "readiness" if (platform or sys.platform) == "darwin" else "thread"


def is_pollable(backend: PtyBackend) -> TypeGuard[PollablePtyBackend]:
    """Whether the event loop can watch this backend's master fd."""
    return callable(getattr(backend, "reader_fd", None))


@dataclass(slots=True)
class _PendingWrite:
    data: memoryview
    # Resolved once the last byte is in the kernel. None for a terminal-query
    # reply, which nobody awaits.
    done: asyncio.Future[None] | None
    offset: int = 0


class PtyIo:
    """Reads and writes one PTY master on the event loop.

    ``on_output`` gets each chunk read, until EOF, ``release()``, or the first
    exception it raises.
    """

    def __init__(
        self,
        backend: PollablePtyBackend,
        on_output: Callable[[bytes], None],
        session_id: str,
    ) -> None:
        self._backend = backend
        self._on_output = on_output
        self._session_id = session_id
        self._loop = asyncio.get_running_loop()
        self._fd = backend.reader_fd()
        self._eof: asyncio.Future[None] = self._loop.create_future()
        self._writes: collections.deque[_PendingWrite] = collections.deque()
        self._reply_bytes = 0
        self._replies_dropped = 0
        self._dropping_replies = False
        self._reading = False
        self._writer_armed = False
        self._released = False

    def start(self) -> None:
        """Start watching the master for output.

        Raises when the loop cannot watch the fd. The fd is then left as it
        was, so the caller can fall back to the thread path.
        """
        self._loop.add_reader(self._fd, self._on_readable)
        try:
            self._backend.set_nonblocking()
        except BaseException:
            self._loop.remove_reader(self._fd)
            raise
        self._reading = True

    async def wait_eof(self) -> None:
        """Return once reading has ended: EOF, ``on_output`` failed, or the PTY
        was released."""
        await asyncio.shield(self._eof)

    async def write(self, data: bytes) -> None:
        """Queue ``data`` and return once its last byte is in the kernel.

        Raises ``ConnectionResetError`` when the PTY is released first, or the
        ``OSError`` the write met.
        """
        if self._released:
            raise ConnectionResetError("the terminal session's PTY is closed")
        if not data:
            return
        done: asyncio.Future[None] = self._loop.create_future()
        self._writes.append(_PendingWrite(memoryview(data), done))
        if not self._writer_armed:
            self._flush()
        await done

    def write_reply(self, data: bytes) -> None:
        """Queue a terminal-query reply behind the writes already queued.

        Never waits, and so never interleaves with a user write.
        """
        if self._released or not data:
            return
        if self._reply_bytes + len(data) > REPLY_QUEUE_CAP_BYTES:
            self._replies_dropped += 1
            if not self._dropping_replies:
                self._dropping_replies = True
                logger.warning(
                    "pty.reply_dropped session_id=%s count=%d",
                    self._session_id,
                    self._replies_dropped,
                )
            return
        self._dropping_replies = False
        self._reply_bytes += len(data)
        self._writes.append(_PendingWrite(memoryview(data), None))
        if not self._writer_armed:
            self._flush()

    def release(self) -> None:
        """Stop watching the master, fail the queued writes, close the master.

        The fd leaves the loop before it closes: libuv must not poll a closed
        fd, and the OS can give the number to the next PTY at once.
        Idempotent.
        """
        if self._released:
            return
        self._released = True
        self._stop_reading()
        self._disarm_writer()
        pending, self._writes = self._writes, collections.deque()
        self._reply_bytes = 0
        for entry in pending:
            if entry.done is not None and not entry.done.done():
                entry.done.set_exception(
                    ConnectionResetError("the terminal session's PTY is closed"),
                )
        self._backend.close_master()

    def _on_readable(self) -> None:
        if not self._reading:
            return
        data = self._backend.read_nonblocking(READ_CHUNK_BYTES)
        if data is None:
            return
        if not data:
            self._stop_reading()
            return
        try:
            self._on_output(data)
        except Exception:
            logger.debug(
                "Reader callback failed for session %s", self._session_id, exc_info=True,
            )
            self._stop_reading()

    def _stop_reading(self) -> None:
        if self._reading:
            self._reading = False
            self._loop.remove_reader(self._fd)
        if not self._eof.done():
            self._eof.set_result(None)

    def _flush(self) -> None:
        """Write queued entries in order until the PTY is full or the queue is empty."""
        while self._writes:
            entry = self._writes[0]
            if entry.offset == 0 and entry.done is not None and entry.done.cancelled():
                # Its writer gave up before any byte went out.
                self._writes.popleft()
                continue
            try:
                written = self._backend.write_nonblocking(entry.data[entry.offset:])
            except OSError as exc:
                self._writes.popleft()
                self._settle(entry, exc)
                continue
            if written == 0:
                self._arm_writer()
                return
            entry.offset += written
            if entry.offset == len(entry.data):
                self._writes.popleft()
                self._settle(entry, None)
        self._disarm_writer()

    def _settle(self, entry: _PendingWrite, exc: OSError | None) -> None:
        if entry.done is None:
            self._reply_bytes -= len(entry.data)
            if exc is not None:
                logger.warning(
                    "Session %s: terminal-query reply write failed: %r",
                    self._session_id,
                    exc,
                )
            return
        if entry.done.done():
            return
        if exc is None:
            entry.done.set_result(None)
        else:
            entry.done.set_exception(exc)

    def _arm_writer(self) -> None:
        if not self._writer_armed:
            self._loop.add_writer(self._fd, self._flush)
            self._writer_armed = True

    def _disarm_writer(self) -> None:
        if self._writer_armed:
            self._writer_armed = False
            self._loop.remove_writer(self._fd)
