"""The readiness PTY path: terminal sessions read and write their PTYs
on the event loop, so idle sessions hold no pool thread and keystrokes, stops
and other pool jobs never wait behind them.

The async tests run on asyncio and on uvloop, the production loop
(``conftest.pytest_asyncio_loop_factories``). Sessions force
``pty_io_mode="readiness"``, so the path is tested on Linux as well as on
macOS, where it is the default.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import select
import signal
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import pytest

from mobaide.core.da_responder import DA1_REPLY
from mobaide.core.executor_watchdog import THREAD_NAME_PREFIX, ExecutorWatchdog
from mobaide.core.models import SessionConfig, SessionKind, SessionState
from mobaide.core.pty_backend import LinuxPtyBackend, PtyBackend
from mobaide.core.session import TerminalSession
from tests.conftest import skip_if_not_linux

pytestmark = pytest.mark.timeout(60)


def _config(session_id: str, command: list[str], **overrides: Any) -> SessionConfig:
    # A shell kind: no startup-stall watchdog and no hook gating.
    return SessionConfig(
        session_id=session_id,
        command=command,
        rows=24,
        cols=80,
        scrollback_size=100,
        kind=SessionKind.SHELL,
        **overrides,
    )


def _session(config: SessionConfig, backend: PtyBackend | None = None) -> TerminalSession:
    return TerminalSession(config, backend=backend, pty_io_mode="readiness")


async def _read_until(session: TerminalSession, marker: bytes) -> bytes:
    """Output events from now on, joined, up to the one that completes ``marker``."""
    seen = b""
    while marker not in seen:
        event = await session.event_queue.get()
        if event.event_type == "output" and event.data:
            seen += event.data
    return seen


def _numbered_blocks(count: int) -> bytes:
    """``count`` 8-byte decimal blocks: printable, and a lost, doubled or
    reordered block changes the bytes."""
    return b"".join(b"%08d" % i for i in range(count))


@skip_if_not_linux
class TestRealPty:
    async def test_idle_sessions_echo_and_stop_while_the_pool_is_starved(self) -> None:
        # On the thread path each idle session parks one pool thread in a
        # read, and keystrokes and stops queue behind them. Here the pool has one
        # thread and a job holds it for the whole test.
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        gate = threading.Event()
        pool_job = loop.run_in_executor(None, gate.wait)
        sessions: list[TerminalSession] = []
        try:
            for i in range(16):
                session = _session(_config(f"idle-{i}", ["cat"]))
                await session.start()
                sessions.append(session)

            async with asyncio.timeout(10):
                await sessions[-1].write(b"ping-1115\n")
                await _read_until(sessions[-1], b"ping-1115")

            started = loop.time()
            async with asyncio.timeout(10):
                await sessions[0].stop()
            assert loop.time() - started < 1.0
            assert sessions[0].state == SessionState.STOPPED
            assert not pool_job.done(), "the pool was free for part of the test"
        finally:
            # Should a session read in the pool, its read would hold the one
            # thread once the gate opens. A fresh pool lets the stops below
            # end, so such a regression fails instead of hanging the run.
            loop.set_default_executor(ThreadPoolExecutor(max_workers=32))
            gate.set()
            await asyncio.gather(*(session.stop() for session in sessions))
            await pool_job

    async def test_stop_returns_while_a_grandchild_keeps_the_terminal_open(self) -> None:
        # The grandchild ignores SIGTERM and SIGHUP and keeps the PTY slave
        # open. On Linux the master then never reads EOF (macOS revokes the
        # terminal when the session leader exits). No reader thread may be
        # left parked on it.
        loop = asyncio.get_running_loop()
        script = "(trap '' TERM HUP; echo grandchild-ready; exec sleep 30) & exec sleep 30"
        session = _session(_config("grandchild", ["/bin/sh", "-c", script]))
        threads_before = set(threading.enumerate())
        await session.start()
        process_group = session.pid
        assert process_group is not None
        try:
            async with asyncio.timeout(10):
                await _read_until(session, b"grandchild-ready")

            started = loop.time()
            async with asyncio.timeout(10):
                await session.stop()
            assert loop.time() - started < 1.0
            assert session.state == SessionState.STOPPED
            assert set(threading.enumerate()) - threads_before == set()
        finally:
            await session.stop()
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process_group, signal.SIGKILL)

    async def test_a_large_paste_reaches_a_raw_mode_program_whole_and_in_order(self) -> None:
        # In raw mode macOS takes about 1 KB before the master would block, so
        # most of the paste waits for room on the loop's writer callback.
        paste = _numbered_blocks(51_200)  # 400 KiB
        child = (
            "import hashlib, os, tty\n"
            "tty.setraw(0)\n"
            "os.write(1, b'raw-ready')\n"
            f"want = {len(paste)}\n"
            "got = bytearray()\n"
            "while len(got) < want:\n"
            "    chunk = os.read(0, 65536)\n"
            "    if not chunk:\n"
            "        break\n"
            "    got += chunk\n"
            "os.write(1, b'got %d %s;' % (len(got), hashlib.sha256(got).hexdigest().encode()))\n"
            # Wait for the stop, so the report is read before any end of output.
            "os.read(0, 1)\n"
        )
        session = _session(_config("paste", [sys.executable, "-c", child]))
        await session.start()
        try:
            async with asyncio.timeout(30):
                await _read_until(session, b"raw-ready")
                await session.write(paste)
                report = await _read_until(session, b";")
            digest = hashlib.sha256(paste).hexdigest().encode()
            assert b"got %d %s;" % (len(paste), digest) in report
        finally:
            await session.stop()

    async def test_a_megabyte_of_output_arrives_whole_and_the_session_ends_at_eof(self) -> None:
        # One read per readable callback, then the end of output after the
        # child exits: 0 bytes on macOS, EIO on Linux.
        expected = _numbered_blocks(131_072)  # 1 MiB; the default ring holds 4 MiB
        child = (
            "import sys\n"
            "sys.stdout.buffer.write(b''.join(b'%08d' % i for i in range(131_072)))\n"
        )
        session = _session(
            _config("flood", [sys.executable, "-c", child], exits_when_done=True),
        )
        await session.start()
        try:
            # Drain the queue: the event queue holds 64 events and drops the
            # oldest, so the bytes are checked in the ring instead.
            async with asyncio.timeout(30):
                while (await session.event_queue.get()).event_type != "stopped":
                    pass
            assert session.state == SessionState.STOPPED
            ring = session.get_ring()
            assert len(ring) == len(expected)
            assert ring == expected
        finally:
            await session.stop()


@skip_if_not_linux
@pytest.mark.timeout(15)
def test_the_master_reads_without_blocking_only_once_asked() -> None:
    backend = LinuxPtyBackend()
    backend.spawn(
        [sys.executable, "-c", "import sys; sys.stdin.readline()"],
        cwd=None, env=None, rows=24, cols=80,
    )
    try:
        fd = backend.reader_fd()
        # Sign-in reads this master with the blocking read() from its own
        # thread; a non-blocking fd would end its output at once.
        assert os.get_blocking(fd)

        backend.set_nonblocking()
        assert not os.get_blocking(fd)
        assert backend.read_nonblocking() is None  # nothing yet: EAGAIN

        assert backend.write_nonblocking(b"\n") == 1  # the child reads it and exits
        chunks: list[bytes] = []
        deadline = time.monotonic() + 10.0
        while not chunks or chunks[-1] != b"":
            assert time.monotonic() < deadline, f"no end of output after {chunks!r}"
            select.select([fd], [], [], 1.0)
            chunk = backend.read_nonblocking()
            if chunk is not None:
                chunks.append(chunk)
        # The loop ends on b"": Linux raises EIO once the slave is closed,
        # macOS reads 0 bytes.
    finally:
        backend.terminate(force=True)
        backend.close()


class _SocketPty:
    """A pollable PTY double. The loop watches one end of a socket pair, the
    test plays the child on the other, and writes take at most ``room``
    bytes, like a PTY input queue that is full."""

    def __init__(self) -> None:
        self._master, self.child = socket.socketpair()
        self._master.setblocking(False)
        self.room: int | None = None  # None: no limit
        self.full = asyncio.Event()
        self.written = bytearray()
        self._alive = True

    def spawn(self, cmd, cwd, env, rows, cols) -> None:  # noqa: ARG002
        return None

    def is_alive(self) -> bool:
        return self._alive

    def get_pid(self) -> int | None:
        return 4242

    def terminate(self, force: bool = False, *, hangup: bool = False) -> None:  # noqa: ARG002
        self._alive = False

    def reader_fd(self) -> int:
        return self._master.fileno()

    def set_nonblocking(self) -> None:
        return None

    def read_nonblocking(self, size: int = 4096) -> bytes | None:
        try:
            return self._master.recv(size)
        except BlockingIOError:
            return None

    def write_nonblocking(self, data: bytes | memoryview) -> int:
        taken = len(data) if self.room is None else min(len(data), self.room)
        if self.room is not None:
            self.room -= taken
        if taken == 0:
            self.full.set()
        self.written += data[:taken]
        return taken

    def close_master(self) -> None:
        self._master.close()


@skip_if_not_linux
async def test_a_query_reply_waits_behind_a_user_write_and_writes_end_with_the_session() -> None:
    backend = _SocketPty()
    session = _session(_config("fifo", ["does-not-run"]), cast(PtyBackend, backend))
    await session.start()
    try:
        # The PTY takes 5 bytes of the user's input, then is full.
        backend.room = 5
        typed = b"typed by the user " * 4
        writing = asyncio.create_task(session.write(typed))
        async with asyncio.timeout(5):
            await backend.full.wait()
            # Meanwhile the child asks for its device attributes.
            backend.child.sendall(b"\x1b[c$ ")
            await _read_until(session, b"$ ")
        assert bytes(backend.written) == typed[:5]

        backend.room = None
        async with asyncio.timeout(5):
            await writing
        # The reply follows the whole user write, never inside it.
        assert bytes(backend.written) == typed + DA1_REPLY

        # A write the child never takes ends with the session instead of hanging.
        backend.room = 0
        backend.full.clear()
        stuck = asyncio.create_task(session.write(b"never read"))
        async with asyncio.timeout(5):
            await backend.full.wait()
            await session.stop()
            with pytest.raises(ConnectionResetError):
                await stuck
    finally:
        await session.stop()
        backend.child.close()


class _WatchdogLog(logging.Handler):
    """The watchdog's log lines; ``wait_for`` waits for one on the loop."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []
        self._changed = asyncio.Event()

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())
        self._changed.set()

    async def wait_for(self, prefix: str) -> None:
        while not any(message.startswith(prefix) for message in self.messages):
            self._changed.clear()
            await self._changed.wait()


async def test_the_watchdog_reports_a_starved_pool_once_and_then_its_recovery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    loop = asyncio.get_running_loop()
    loop.set_default_executor(
        ThreadPoolExecutor(max_workers=1, thread_name_prefix=THREAD_NAME_PREFIX),
    )
    gate = threading.Event()
    holding = asyncio.Event()

    def _blocked_write(data: bytes) -> None:
        loop.call_soon_threadsafe(holding.set)
        gate.wait()

    pool_job = loop.run_in_executor(None, _blocked_write, b"hunter2 typed into a session")
    watchdog = ExecutorWatchdog(1, interval=0.01, threshold=0.05, log_interval=3600)
    log = _WatchdogLog()
    logger = logging.getLogger("mobaide.core.executor_watchdog")
    with caplog.at_level(logging.INFO, logger=logger.name):
        logger.addHandler(log)
        try:
            async with asyncio.timeout(10):
                await holding.wait()
                watchdog.start()
                await log.wait_for("executor.starved")
                gate.set()
                await log.wait_for("executor.recovered")
        finally:
            gate.set()
            await watchdog.stop()
            await pool_job
            logger.removeHandler(log)

    assert [message.split()[0] for message in log.messages] == [
        "executor.starved", "executor.recovered",
    ]
    # Where the pool is stuck, by function name; never the data it holds.
    assert "_blocked_write" in log.messages[0]
    assert "hunter2" not in log.messages[0]
