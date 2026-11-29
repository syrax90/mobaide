"""Tests for the agent's side of the PTY holders (``mobaide/core/held_pty.py``).

With ``PERSIST_TERMINAL_SESSIONS`` on, a terminal session's PTY lives in a
holder process and ``HeldPtyBackend`` reaches it through a Unix socket. These
tests start real holder processes with small stdlib programs as the CLI. They
cover what a user would lose first: a session that does not outlive its agent
connection, output that comes back with a gap or twice, a CLI that keeps
running after its holder was told to end, and a session that cannot start
because its holder cannot.

The holder itself is covered in ``test_pty_holder.py``, the session manager's
take-over in ``test_held_sessions.py``.
"""
from __future__ import annotations

import hashlib
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mobaide.core import held_pty
from mobaide.core import pty_holder as wire
from mobaide.core.held_pty import (
    INPUT_WINDOW_BYTES,
    HeldPtyBackend,
    HeldSessions,
    HolderHello,
    HolderLink,
    HolderRuntime,
    end_all_holders,
    end_leftover_holders,
    holder_namespace,
)
from mobaide.core.models import SessionConfig
from mobaide.core.pty_backend import FakePtyBackend, PtyBackend

from .conftest import skip_if_not_linux
from .held_pty_support import (
    SLEEPER,
    RawClient,
    detached_holder,
    ended_pid,
    holder_hello,
    make_runtime,
    no_fallback,
    pid_alive,
    python_child,
    wait_until,
    write_holder_record,
)
from .test_pty_backend import (
    TestLinuxPtyControllingTerminal as _ControllingTerminalContract,
)
from .test_pty_backend import TestPtyBackendLifecycle as _LifecycleContract

pytestmark = [skip_if_not_linux, pytest.mark.timeout(60)]

def _spawn(
    runtime: HolderRuntime,
    session_id: str,
    argv: list[str],
    env: dict[str, str] | None = None,
) -> HeldPtyBackend:
    backend = HeldPtyBackend(runtime, session_id, no_fallback)
    backend.spawn(argv, cwd=None, env=env, rows=24, cols=80)
    return backend


def _read_until(backend: PtyBackend, marker: bytes, seen: bytes = b"") -> bytes:
    """Output up to and including ``marker``. A read that never brings it
    ends in the test's timeout."""
    output = bytearray(seen)
    while marker not in output:
        data = backend.read(4096)
        assert data, f"the session ended before {marker!r}: {bytes(output)!r}"
        output += data
    return bytes(output)


class TestHeldBackendLifecycle(_LifecycleContract):
    """The in-process backend's contract, held to by a PTY in a holder."""

    @pytest.fixture(autouse=True)
    def _use_runtime(self, runtime: HolderRuntime) -> None:
        self._runtime = runtime

    def _make_backend(self) -> HeldPtyBackend:  # type: ignore[override]
        return HeldPtyBackend(self._runtime, "lifecycle", no_fallback)


class TestHeldBackendControllingTerminal(_ControllingTerminalContract):
    """The holder starts the CLI with the shared spawn code, so the CLI owns
    its terminal there too: a resize and Ctrl+C reach it as signals."""

    @pytest.fixture(autouse=True)
    def _use_runtime(self, runtime: HolderRuntime) -> None:
        self._runtime = runtime

    def _spawn_python(self, code: str) -> HeldPtyBackend:  # type: ignore[override]
        return _spawn(self._runtime, "ctty", [sys.executable, "-u", "-c", code])

    def test_an_interrupt_byte_delivers_sigint(self) -> None:
        code = (
            "import signal, time\n"
            "signal.signal(\n"
            "    signal.SIGINT, lambda *_: print('GOT_INT', flush=True)\n"
            ")\n"
            "print('READY', flush=True)\n"
            "time.sleep(30)\n"
        )
        backend = self._spawn_python(code)
        try:
            ready = self._read_until(backend, b"READY")
            assert b"READY" in ready, f"child never signalled readiness: {ready!r}"

            backend.write(b"\x03")

            output = self._read_until(backend, b"GOT_INT")
            assert b"GOT_INT" in output, f"0x03 did not interrupt the child: {output!r}"
        finally:
            backend.terminate(force=True)
            backend.close()


# Says with which file mode mask and in which folder it was started.
_REPORTER = """
import os, time
print("UMASK=%03o CWD=%s END" % (os.umask(0), os.getcwd()), flush=True)
time.sleep(300)
"""


class TestWhatTheCliStartsWith:
    def test_a_cli_in_a_holder_gets_the_agents_file_mode_mask_and_folder(
        self, runtime: HolderRuntime, holder_home: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # As a session in the agent process: a holder that set a mask of its
        # own made every file the CLI wrote unreadable for the user's group,
        # and a session with no folder started in "/".
        monkeypatch.chdir(holder_home)
        mask_before = os.umask(0o027)
        try:
            backend = _spawn(runtime, "s1", python_child(_REPORTER))
        finally:
            os.umask(mask_before)
        try:
            output = _read_until(backend, b"END")
        finally:
            backend.close()

        assert backend.held
        assert b"UMASK=027 " in output
        assert f"CWD={os.path.realpath(holder_home)} ".encode() in output


_TALKER = """
import sys
print("BEFORE", flush=True)
for line in sys.stdin:
    print("AFTER:" + line.strip(), flush=True)
"""

_TICKER_LINES = 60
_TICKER = f"""
import time
for index in range({_TICKER_LINES}):
    print("%06d" % index, flush=True)
    time.sleep(0.002)
print("END", flush=True)
time.sleep(300)
"""

# Prints when it gets SIGUSR1.
_SIGNALLED = """
import os, signal, time
signal.signal(signal.SIGUSR1, lambda *_: os.write(1, b"STILL-HERE"))
os.write(1, b"READY")
while True:
    time.sleep(300)
"""


def _take_the_connection(path: Path, times: int) -> None:
    """Take a holder's one connection, ``times`` times over. Each time, wait
    until the backend that reads from the holder has taken it back."""
    for _ in range(times):
        with RawClient(path) as other:
            try:
                # The backend can be back before this connection got its HELLO.
                while other.next_frame() is not None:
                    pass
            except TimeoutError:
                raise AssertionError("the backend did not open its connection again") from None


class TestOutlivingTheConnection:
    def test_a_detached_cli_keeps_running_and_the_next_backend_reads_on(
        self, runtime: HolderRuntime,
    ) -> None:
        first = _spawn(runtime, "s1", python_child(_TALKER))
        pid = first.get_pid()
        assert first.held and pid is not None
        _read_until(first, b"BEFORE")

        first.detach()

        assert pid_alive(pid)
        held = HeldSessions(runtime=runtime, fallback_factory=no_fallback)
        [probe] = held.probe()
        assert probe.hello is not None
        assert (probe.hello.session_id, probe.hello.child_pid, probe.hello.exit_status) == (
            "s1", pid, None,
        )
        second = held.adopted_backend(probe)
        history = second.read_history()
        assert history.count(b"BEFORE") == 1
        assert second.get_pid() == pid
        second.write(b"go\n")
        assert b"AFTER:go" in _read_until(second, b"AFTER:go")

        second.close()

        wait_until(lambda: not pid_alive(pid))
        wait_until(lambda: list(runtime.socket_dir.iterdir()) == [])

    def test_a_replaced_connection_is_opened_again_with_no_gap_and_no_repeat(
        self, runtime: HolderRuntime,
    ) -> None:
        backend = _spawn(runtime, "s1", python_child(_TICKER))
        try:
            output = _read_until(backend, b"000010")

            # A holder serves one connection: this one takes the backend's.
            with RawClient(runtime.socket_path("s1")) as other:
                other.hello()

            output = _read_until(backend, b"END\r\n", output)
        finally:
            backend.close()

        expected = b"".join(b"%06d\r\n" % index for index in range(_TICKER_LINES))
        assert output == expected + b"END\r\n"

    def test_only_a_read_opens_a_replaced_connection_again(
        self, runtime: HolderRuntime,
    ) -> None:
        # A liveness check runs on the agent's event loop, and a new
        # connection can take seconds: it is left to the thread that reads.
        backend = _spawn(runtime, "s1", python_child(_TALKER))
        try:
            _read_until(backend, b"BEFORE")
            with RawClient(runtime.socket_path("s1")) as other:
                other.hello()

                assert backend.is_alive()
                assert backend.wait_exit(0.0) is None

                # The holder still serves the other connection.
                other.attach(0)
                other.send(wire.FRAME_INPUT, b"go\n")
                other.read_output(lambda seen: b"AFTER:go" in seen)

            assert b"AFTER:go" in _read_until(backend, b"AFTER:go")
        finally:
            backend.close()

    def test_a_connection_taken_many_times_over_is_opened_again_every_time(
        self, runtime: HolderRuntime,
    ) -> None:
        # Each loss of the connection stands on its own: nothing counts them
        # over the life of a session, which can be days.
        backend = _spawn(runtime, "s1", python_child(_SIGNALLED))
        pid = backend.get_pid()
        assert pid is not None
        output = bytearray()

        def read_on() -> None:
            while data := backend.read(4096):
                output.extend(data)

        reader = threading.Thread(target=read_on, daemon=True)
        reader.start()
        try:
            wait_until(lambda: b"READY" in output)

            for taken in range(1, 9):
                _take_the_connection(runtime.socket_path("s1"), 1)
                # Output that comes through shows the new connection works.
                os.kill(pid, signal.SIGUSR1)
                wait_until(lambda: output.count(b"STILL-HERE") == taken)

            assert backend.is_alive()
        finally:
            backend.close()
            reader.join(10.0)

    def test_closing_a_session_whose_connection_was_taken_still_ends_its_cli(
        self, runtime: HolderRuntime,
    ) -> None:
        backend = _spawn(runtime, "s1", SLEEPER)
        pid = backend.get_pid()
        assert pid is not None
        try:
            # No thread reads the session, so nothing opens the backend's
            # connection again: the holder has closed it for this one.
            with RawClient(runtime.socket_path("s1")) as other:
                other.hello()

                backend.close()

            # The user stopped the session: its CLI must not run on in a
            # holder that no session row can stop any more.
            wait_until(lambda: not pid_alive(pid))
            wait_until(lambda: list(runtime.socket_dir.iterdir()) == [])
        finally:
            if pid_alive(pid):
                os.killpg(pid, signal.SIGKILL)


def _silent_listener(path: Path) -> socket.socket:
    """Takes connections and never reads from them, as a holder that hangs."""
    held_pty.prepare_socket_dir(path.parent)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(2)
    return listener


class TestHolderThatStopsReading:
    def test_a_send_gives_up_at_its_time_limit(self, runtime: HolderRuntime) -> None:
        # The event loop sends the resize frames itself. On macOS a send on
        # a blocking Unix socket waited for a holder that hangs with no limit.
        listener = _silent_listener(runtime.socket_path("s1"))
        link = HolderLink.connect(str(runtime.socket_path("s1")), 5.0)
        frame = b"x" * wire.OUTPUT_CHUNK_BYTES
        try:
            with pytest.raises(TimeoutError):
                # More than the socket buffers of any system take.
                for _ in range(1024):
                    link.send(wire.FRAME_INPUT, frame, timeout=0.2)
        finally:
            link.close()
            listener.close()

    def test_a_resize_that_finds_a_write_in_the_way_leaves_the_connection_whole(
        self, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The resize gave up after its time limit and cut the connection, in
        # the middle of the frame the write was sending. To the agent that
        # looked like a holder that is gone.
        monkeypatch.setattr(held_pty, "CONTROL_SEND_TIMEOUT_SECONDS", 0.1)
        ours, theirs = socket.socketpair()
        # Less than one input frame fits: the write stays in its send until
        # the other end reads.
        ours.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        ours.setblocking(False)
        theirs.settimeout(10.0)
        hello = HolderHello.parse(
            {"protocol": wire.PROTOCOL_VERSION, "namespace": runtime.namespace, "session_id": "s1"}
        )
        backend = HeldPtyBackend(runtime, "s1", no_fallback, link=HolderLink(ours), hello=hello)
        typed = bytes(range(256)) * (INPUT_WINDOW_BYTES // 256)
        writer = threading.Thread(target=backend.write, args=(typed,), daemon=True)
        writer.start()
        try:
            assert theirs.recv(1, socket.MSG_PEEK), "the write sent nothing"

            backend.resize(40, 120)

            decoder = wire.FrameDecoder()
            received = bytearray()
            while len(received) < len(typed):
                data = theirs.recv(wire.OUTPUT_CHUNK_BYTES)
                assert data, "the agent cut the connection"
                for kind, payload in decoder.feed(data):
                    if kind == wire.FRAME_INPUT:
                        received += payload
            assert bytes(received) == typed
            theirs.sendall(
                wire.encode_frame(wire.FRAME_INPUT_ACK, wire.INPUT_ACK.pack(len(typed), 0))
            )
            writer.join(10.0)
            assert not writer.is_alive()
        finally:
            backend.detach()
            theirs.close()


class _AgentConnection:
    """What ``_PlayedHolder`` got from one connection of the agent."""

    def __init__(self, conn: socket.socket) -> None:
        self._conn = conn
        self._decoder = wire.FrameDecoder()
        self._frames: deque[tuple[int, bytes]] = deque()

    def _receive(self, timeout: float) -> bool:
        """Wait for more frames; False when none came within ``timeout``."""
        self._conn.settimeout(timeout)
        try:
            data = self._conn.recv(wire.OUTPUT_CHUNK_BYTES)
        except TimeoutError:
            return False
        assert data, "the agent closed the connection"
        self._frames.extend(self._decoder.feed(data))
        return True

    def read_input(self, count: int) -> bytes:
        """The next ``count`` bytes of input; fails when more arrive at once."""
        received = bytearray()
        while len(received) < count:
            while not self._frames:
                assert self._receive(10.0), "the agent sent no more input"
            kind, payload = self._frames.popleft()
            if kind == wire.FRAME_INPUT:
                received += payload
        assert len(received) == count
        return bytes(received)

    def sends_nothing_more(self) -> bool:
        return not self._frames and not self._receive(0.2)

    def acknowledge(self, received: int, waiting: int = 0) -> None:
        self._conn.sendall(
            wire.encode_frame(wire.FRAME_INPUT_ACK, wire.INPUT_ACK.pack(received, waiting))
        )

    def attach_offset(self) -> int:
        """The offset from which the agent asks for the session's output."""
        while True:
            while not self._frames:
                assert self._receive(10.0), "the agent did not ask for the output"
            kind, payload = self._frames.popleft()
            if kind == wire.FRAME_ATTACH:
                (offset,) = wire.OFFSET.unpack(payload)
                return offset

    def send_output(self, offset: int, data: bytes) -> None:
        self._conn.sendall(wire.encode_frame(wire.FRAME_OUTPUT, wire.OFFSET.pack(offset) + data))

    def close(self) -> None:
        self._conn.close()


class _PlayedHolder:
    """The holder's end of the socket, played by the test: it reads what the
    agent sends and decides itself when input counts as written to the PTY."""

    def __init__(self, runtime: HolderRuntime, session_id: str) -> None:
        self._runtime = runtime
        self._session_id = session_id
        self._listener = _silent_listener(runtime.socket_path(session_id))
        self._listener.settimeout(10.0)

    def accept(self, session_id: str | None = None) -> _AgentConnection:
        """Take the agent's next connection and answer it, by default as the
        holder of this session."""
        conn, _ = self._listener.accept()
        hello = {
            "protocol": wire.PROTOCOL_VERSION,
            "namespace": self._runtime.namespace,
            "session_id": session_id or self._session_id,
            "child_pid": os.getpid(),
            "ring_start": 0,
            "ring_end": 0,
            "exit_status": None,
            "meta": {},
        }
        conn.sendall(wire.encode_frame(wire.FRAME_HELLO, json.dumps(hello).encode()))
        return _AgentConnection(conn)

    def attached_backend(self) -> tuple[HeldPtyBackend, _AgentConnection]:
        """A backend on this holder, as after a take-over, and its connection."""
        path = str(self._runtime.socket_path(self._session_id))
        with ThreadPoolExecutor(max_workers=1) as pool:
            opening = pool.submit(HolderLink.open, path, 5.0)
            connection = self.accept()
            link, hello = opening.result()
        backend = HeldPtyBackend(
            self._runtime, self._session_id, no_fallback, link=link, hello=hello,
        )
        return backend, connection

    def turn_away(self) -> None:
        """Take the agent's next connection and close it with no HELLO, as a
        holder that is too busy to serve it."""
        conn, _ = self._listener.accept()
        conn.close()

    def close(self) -> None:
        self._listener.close()


class TestHolderThatStopsForAWhile:
    """A holder can stop answering and come back: the computer is loaded or
    was asleep. Its session must not end for that. A session whose holder
    does not come back must end, and must not return at the next agent start
    with a CLI that ran on unseen."""

    @pytest.fixture
    def holder(self, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(held_pty, "RECONNECT_FIRST_PAUSE_SECONDS", 0.01)
        monkeypatch.setattr(held_pty, "RECONNECT_MAX_PAUSE_SECONDS", 0.01)
        played = _PlayedHolder(runtime, "s1")
        yield played
        played.close()

    def test_a_session_goes_on_when_its_holder_answers_again(
        self, holder: _PlayedHolder, runtime: HolderRuntime,
    ) -> None:
        # The holder's process runs: this one stands for it.
        write_holder_record(runtime.socket_path("s1"), os.getpid())
        backend, first = holder.attached_backend()
        output = bytearray()

        def read_on() -> None:
            while data := backend.read(4096):
                output.extend(data)

        reader = threading.Thread(target=read_on, daemon=True)
        reader.start()
        second: _AgentConnection | None = None
        try:
            first.send_output(0, b"BEFORE")
            wait_until(lambda: output == b"BEFORE")

            first.close()
            for _ in range(6):
                holder.turn_away()
            assert backend.is_alive()

            second = holder.accept()
            # The output goes on where the lost connection left it.
            assert second.attach_offset() == len(b"BEFORE")
            second.send_output(len(b"BEFORE"), b"AFTER")
            wait_until(lambda: output == b"BEFOREAFTER")
            assert backend.is_alive()
        finally:
            backend.detach()
            first.close()
            if second is not None:
                second.close()
            reader.join(10.0)

    @pytest.mark.parametrize(
        "case",
        ["time_window_over", "holder_process_gone", "socket_file_gone", "another_session_answers"],
    )
    def test_a_session_whose_holder_does_not_come_back_ends_and_cannot_return(
        self,
        holder: _PlayedHolder,
        runtime: HolderRuntime,
        monkeypatch: pytest.MonkeyPatch,
        case: str,
    ) -> None:
        path = runtime.socket_path("s1")
        write_holder_record(path, ended_pid() if case == "holder_process_gone" else os.getpid())
        if case == "time_window_over":
            monkeypatch.setattr(held_pty, "RECONNECT_WINDOW_SECONDS", 0.0)
        backend, first = holder.attached_backend()
        reads: list[bytes] = []
        reader = threading.Thread(target=lambda: reads.append(backend.read(4096)), daemon=True)
        reader.start()
        other: _AgentConnection | None = None
        try:
            if case == "socket_file_gone":
                path.unlink()
            first.close()
            if case == "another_session_answers":
                other = holder.accept(session_id="s2")
            elif case != "socket_file_gone":
                holder.turn_away()
            reader.join(10.0)

            # At once, not after the time a holder gets to come back.
            assert reads == [b""]
            assert not backend.is_alive()
            # A holder that still runs ends its CLI when its socket file is
            # gone (see ``test_pty_holder.py``), and no later agent finds it.
            assert list(runtime.socket_dir.iterdir()) == []
        finally:
            backend.detach()
            first.close()
            if other is not None:
                other.close()
            reader.join(10.0)

    def test_an_agent_that_stops_meanwhile_leaves_the_session_to_the_next_one(
        self, holder: _PlayedHolder, runtime: HolderRuntime, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Long enough that only the agent's stop can end the wait.
        monkeypatch.setattr(held_pty, "RECONNECT_FIRST_PAUSE_SECONDS", 300.0)
        path = runtime.socket_path("s1")
        write_holder_record(path, os.getpid())
        backend, first = holder.attached_backend()
        reads: list[bytes] = []
        reader = threading.Thread(target=lambda: reads.append(backend.read(4096)), daemon=True)
        reader.start()
        try:
            first.close()
            holder.turn_away()

            backend.detach()
            reader.join(10.0)

            assert reads == [b""]
            # The holder may answer the next agent process.
            assert path.exists()
            assert Path(wire.record_path(str(path))).exists()
        finally:
            backend.detach()
            first.close()
            reader.join(10.0)


# Reads the number of bytes named on its command line from a raw terminal,
# then says what it got.
_COUNTER = """
import hashlib, os, sys, time, tty
tty.setraw(0)
os.write(1, b"READY")
left, digest = int(sys.argv[1]), hashlib.sha256()
while left:
    data = os.read(0, min(left, 65536))
    digest.update(data)
    left -= len(data)
os.write(1, b"SHA256:" + digest.hexdigest().encode() + b":END")
time.sleep(300)
"""


class TestInputFlowControl:
    """A write keeps at most ``INPUT_WINDOW_BYTES`` on the way to the PTY, and
    returns when the PTY has the bytes, as a write to a PTY in the agent
    does: callers time what they send next by it."""

    @pytest.fixture
    def holder(self, runtime: HolderRuntime):
        played = _PlayedHolder(runtime, "s1")
        yield played
        played.close()

    def test_a_write_waits_for_the_holder_window_by_window(
        self, holder: _PlayedHolder,
    ) -> None:
        backend, connection = holder.attached_backend()
        typed = bytes(range(256)) * (3 * INPUT_WINDOW_BYTES // 256)
        writer = threading.Thread(target=backend.write, args=(typed,), daemon=True)
        writer.start()
        try:
            received = connection.read_input(INPUT_WINDOW_BYTES)
            assert connection.sends_nothing_more()

            while len(received) < len(typed):
                connection.acknowledge(len(received))
                received += connection.read_input(
                    min(INPUT_WINDOW_BYTES, len(typed) - len(received))
                )
            assert received == typed

            # The last byte is not in the PTY yet.
            connection.acknowledge(len(typed), 1)
            writer.join(0.2)
            assert writer.is_alive()

            connection.acknowledge(len(typed))
            writer.join(10.0)
            assert not writer.is_alive()
        finally:
            backend.detach()
            connection.close()

    def test_a_write_gives_up_on_a_cli_that_takes_no_input(
        self, holder: _PlayedHolder, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(held_pty, "SEND_TIMEOUT_SECONDS", 0.2)
        backend, connection = holder.attached_backend()
        writer = threading.Thread(
            target=backend.write, args=(b"x" * (2 * INPUT_WINDOW_BYTES),), daemon=True,
        )
        writer.start()
        try:
            connection.read_input(INPUT_WINDOW_BYTES)

            writer.join(10.0)

            assert not writer.is_alive()
            assert connection.sends_nothing_more()
            # The CLI may only be busy: the session goes on.
            assert backend.is_alive()
        finally:
            backend.detach()
            connection.close()

    def test_a_write_goes_on_over_a_connection_that_was_opened_again(
        self, holder: _PlayedHolder,
    ) -> None:
        # A holder counts input per connection. Counts kept from the old one
        # would never be reached on the new one: the write would stall.
        backend, first = holder.attached_backend()
        typed = bytes(range(256)) * (2 * INPUT_WINDOW_BYTES // 256)
        reader = threading.Thread(target=backend.read, daemon=True)
        writer = threading.Thread(target=backend.write, args=(typed,), daemon=True)
        reader.start()
        writer.start()
        second: _AgentConnection | None = None
        try:
            received = first.read_input(INPUT_WINDOW_BYTES)

            first.close()
            second = holder.accept()
            received += second.read_input(INPUT_WINDOW_BYTES)

            assert received == typed
            second.acknowledge(INPUT_WINDOW_BYTES)
            writer.join(10.0)
            assert not writer.is_alive()
        finally:
            backend.detach()
            first.close()
            if second is not None:
                second.close()
            reader.join(10.0)

    def test_a_paste_larger_than_the_window_reaches_the_cli_whole(
        self, runtime: HolderRuntime,
    ) -> None:
        # Through a real holder, with no thread reading the session's
        # output: the write then reads the acknowledgements itself.
        typed = bytes(range(256)) * (4 * INPUT_WINDOW_BYTES // 256)
        backend = _spawn(runtime, "s1", [*python_child(_COUNTER), str(len(typed))])
        try:
            _read_until(backend, b"READY")

            backend.write(typed)

            output = _read_until(backend, b":END")
        finally:
            backend.close()

        assert b"SHA256:" + hashlib.sha256(typed).hexdigest().encode() + b":END" in output


class TestOneAgentPerHolderFolder:
    """A second agent process started by mistake on the same state folder and
    port fails only when it binds the port. Until then it must leave the
    sessions of the agent that runs alone."""

    def test_only_the_process_that_holds_the_folder_puts_sessions_in_holders(
        self, runtime: HolderRuntime,
    ) -> None:
        config = SessionConfig(session_id="s1", command=SLEEPER)
        running = HeldSessions(runtime=runtime, fallback_factory=no_fallback)
        beside = HeldSessions(runtime=runtime, fallback_factory=no_fallback)
        after = HeldSessions(runtime=runtime, fallback_factory=no_fallback)
        try:
            assert running.claim()

            # Its sessions stay in its own process, and end with it.
            assert not beside.claim()
            assert beside.backend_for(config) is None

            running.release()
            assert isinstance(after.backend_for(config), HeldPtyBackend)
        finally:
            running.release()
            after.release()


class TestFallback:
    """Creating a session never fails because of its holder."""

    @pytest.mark.parametrize(
        "breakage", ["socket_folder_is_a_symlink", "holder_does_not_start", "cli_not_found"],
    )
    def test_a_holder_that_cannot_start_leaves_a_working_session_in_the_agent(
        self, runtime: HolderRuntime, holder_home: Path, monkeypatch, breakage: str,
    ) -> None:
        sockets = runtime.socket_dir
        argv = ["does-not-run"]
        if breakage == "socket_folder_is_a_symlink":
            sockets = holder_home / "elsewhere"
            sockets.mkdir(mode=0o700)
            runtime.socket_dir.parent.mkdir(parents=True)
            runtime.socket_dir.symlink_to(sockets)
        elif breakage == "holder_does_not_start":
            monkeypatch.setattr(held_pty, "HOLDER_SCRIPT", str(holder_home / "missing.py"))
        else:
            argv = [str(holder_home / "no-such-cli")]
        backend = HeldPtyBackend(runtime, "s1", FakePtyBackend)

        backend.spawn(argv, cwd=None, env=None, rows=24, cols=80)

        try:
            assert backend.held is False
            assert backend.is_alive()
            backend.write(b"ping")
            assert backend.read(4096) == b"ping"
        finally:
            backend.close()
        # No half-started holder is left to run a second copy of the CLI.
        assert list(sockets.glob("*")) == []


def _build(home: Path, **overrides: object) -> HeldSessions | None:
    arguments: dict[str, object] = {
        "enabled": True,
        "prefix": home,
        "port": 8765,
        "test_mode": False,
        "test_opt_in": False,
        "orphan_hours": 24.0,
        "agent_version": "0.0.0-test",
        "fallback_factory": FakePtyBackend,
    }
    arguments.update(overrides)
    return held_pty.build_held_sessions(**arguments)  # type: ignore[arg-type]


class TestWhenHoldersAreUsed:
    @pytest.fixture(autouse=True)
    def _not_a_systemd_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("INVOCATION_ID", raising=False)

    @pytest.mark.parametrize(
        "overrides",
        [{}, {"test_mode": True, "test_opt_in": True}],
        ids=["normal_run", "test_mode_with_opt_in"],
    )
    def test_holders_live_in_a_private_folder_named_for_this_agent(
        self, holder_home: Path, overrides: dict[str, object],
    ) -> None:
        held = _build(holder_home, **overrides)

        assert held is not None
        namespace = holder_namespace(holder_home, 8765)
        assert held.runtime.namespace == namespace
        assert held.runtime.socket_dir == holder_home / "run" / f"pty-{namespace}"
        assert stat.S_IMODE(os.stat(held.runtime.socket_dir).st_mode) == 0o700
        assert held.runtime.orphan_seconds == 24 * 3600

    @pytest.mark.parametrize(
        "case",
        [
            "setting_off",
            "windows",
            "test_mode_without_opt_in",
            "systemd_service",
            "socket_path_too_long",
            "socket_folder_is_a_symlink",
        ],
    )
    def test_sessions_stay_in_the_agent_where_holders_cannot_be_used(
        self, holder_home: Path, monkeypatch: pytest.MonkeyPatch, case: str,
    ) -> None:
        prefix = holder_home
        overrides: dict[str, object] = {}
        if case == "setting_off":
            overrides["enabled"] = False
        elif case == "windows":
            monkeypatch.setattr(held_pty.sys, "platform", "win32")
        elif case == "test_mode_without_opt_in":
            overrides["test_mode"] = True
        elif case == "systemd_service":
            monkeypatch.setattr(held_pty, "under_systemd_service", lambda: True)
        elif case == "socket_path_too_long":
            prefix = holder_home / ("x" * 90)
        else:
            elsewhere = holder_home / "elsewhere"
            elsewhere.mkdir(mode=0o700)
            link = holder_home / "run" / f"pty-{holder_namespace(holder_home, 8765)}"
            link.parent.mkdir()
            link.symlink_to(elsewhere)

        held = _build(prefix, **overrides)

        assert held is None
        if case != "socket_folder_is_a_symlink":
            assert not (prefix / "run").exists()

    def test_another_port_or_state_folder_is_another_namespace(
        self, holder_home: Path,
    ) -> None:
        # A source run and an installed agent can share a state folder: they
        # must never take each other's sessions.
        link = holder_home.with_name(holder_home.name + "-link")
        link.symlink_to(holder_home)
        try:
            assert holder_namespace(holder_home, 8765) != holder_namespace(holder_home, 8766)
            assert holder_namespace(holder_home, 8765) != holder_namespace(
                holder_home / "other", 8765
            )
            assert holder_namespace(link, 8765) == holder_namespace(holder_home, 8765)
        finally:
            link.unlink()

    @pytest.mark.parametrize(
        ("invocation_id", "cgroup", "expected"),
        [
            (None, "0::/system.slice/mobaide-agent.service\n", False),
            ("5f0c", "0::/system.slice/mobaide-agent.service\n", True),
            ("5f0c", "0::/user.slice/user-1000.slice/session-3.scope\n", False),
            ("5f0c", None, True),
        ],
        ids=["no_invocation_id", "service_cgroup", "inherited_id_in_a_scope", "cgroup_unreadable"],
    )
    def test_a_systemd_service_is_told_from_a_plain_process(
        self,
        monkeypatch: pytest.MonkeyPatch,
        invocation_id: str | None,
        cgroup: str | None,
        expected: bool,
    ) -> None:
        # systemd ends every process in a service's cgroup, a holder too.
        monkeypatch.setattr(held_pty.sys, "platform", "linux")
        if invocation_id is None:
            monkeypatch.delenv("INVOCATION_ID", raising=False)
        else:
            monkeypatch.setenv("INVOCATION_ID", invocation_id)
        real_read_text = Path.read_text

        def read_text(self: Path, *args: object, **kwargs: object) -> str:
            if str(self) != "/proc/self/cgroup":
                return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]
            if cgroup is None:
                raise OSError("no /proc")
            return cgroup

        monkeypatch.setattr(Path, "read_text", read_text)

        assert held_pty.under_systemd_service() is expected


def _leave_stale_socket(path: Path) -> None:
    """A socket file nothing listens on, as a killed holder leaves it."""
    leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leftover.bind(str(path))
    leftover.close()


class TestEndingHolders:
    def test_every_holder_in_the_folder_is_ended_with_its_cli(
        self, runtime: HolderRuntime,
    ) -> None:
        pids = [detached_holder(runtime, session_id) for session_id in ("s1", "s2")]
        _leave_stale_socket(runtime.socket_dir / f"stale{wire.SOCKET_SUFFIX}")

        ended = end_all_holders(runtime.socket_dir)

        assert ended == 2
        wait_until(lambda: not any(pid_alive(pid) for pid in pids))
        assert list(runtime.socket_dir.iterdir()) == []

    def test_a_holder_is_ended_while_a_running_agent_reads_from_it(
        self, runtime: HolderRuntime,
    ) -> None:
        # ``mobaide-agent sessions stop-all`` beside a running agent: the
        # agent's backend opens its connection again when it is replaced.
        backend = _spawn(runtime, "s1", SLEEPER)
        pid = backend.get_pid()
        assert pid is not None
        reads: list[bytes] = []
        reader = threading.Thread(target=lambda: reads.append(backend.read(4096)), daemon=True)
        reader.start()

        try:
            ended = end_all_holders(runtime.socket_dir)

            assert ended == 1, "the holder of a session an agent still reads was not ended"
            wait_until(lambda: not pid_alive(pid))
            reader.join(10.0)
            assert reads == [b""]
            assert not backend.is_alive()
            wait_until(lambda: list(runtime.socket_dir.iterdir()) == [])
        finally:
            if pid_alive(pid):
                os.killpg(pid, signal.SIGKILL)

    def test_turning_the_setting_off_ends_only_this_agents_holders(
        self, holder_home: Path,
    ) -> None:
        mine = make_runtime(holder_home, namespace=holder_namespace(holder_home, 8765))
        other = make_runtime(holder_home, namespace=holder_namespace(holder_home, 9999))
        pids = {"mine": detached_holder(mine, "s1"), "other": detached_holder(other, "s1")}

        ended = end_leftover_holders(holder_home, 8765)

        assert ended == 1
        wait_until(lambda: not pid_alive(pids["mine"]))
        assert pid_alive(pids["other"])

    def test_turning_the_setting_off_ends_nothing_beside_an_agent_that_runs(
        self, holder_home: Path,
    ) -> None:
        runtime = make_runtime(holder_home, namespace=holder_namespace(holder_home, 8765))
        pid = detached_holder(runtime, "s1")
        # An agent that runs holds its holder folder.
        running_agent = held_pty.claim_holder_dir(runtime.socket_dir)
        assert running_agent is not None

        try:
            assert end_leftover_holders(holder_home, 8765) == 0
            assert holder_hello(runtime.socket_path("s1"))["exit_status"] is None
        finally:
            os.close(running_agent)

        # That agent has stopped: its sessions are leftovers now.
        assert end_leftover_holders(holder_home, 8765) == 1
        wait_until(lambda: not pid_alive(pid))

    @pytest.mark.parametrize(
        ("started_by", "turned_off_in", "ended"),
        [("0.9.0", None, 0), (None, "0.9.0", 0), ("0.9.0", "0.9.1", 1)],
        ids=[
            "source_run_and_installed_agents_holder",
            "installed_agent_and_source_runs_holder",
            "installed_agent_and_its_own_holder",
        ],
    )
    def test_turning_the_setting_off_ends_no_holder_of_the_other_kind_of_agent(
        self,
        holder_home: Path,
        monkeypatch: pytest.MonkeyPatch,
        started_by: str | None,
        turned_off_in: str | None,
        ended: int,
    ) -> None:
        # On macOS a source run shares the state folder and the default port
        # of the installed agent: each must leave the sessions the other keeps
        # for its next start.
        runtime = make_runtime(
            holder_home, namespace=holder_namespace(holder_home, 8765), release=started_by,
        )
        pid = detached_holder(runtime, "s1")
        monkeypatch.setattr(held_pty, "running_release", lambda _prefix: turned_off_in)

        assert end_leftover_holders(holder_home, 8765) == ended

        if ended:
            wait_until(lambda: not pid_alive(pid))
        else:
            assert holder_hello(runtime.socket_path("s1"))["exit_status"] is None


class TestSecrets:
    def test_the_environment_and_the_hook_token_reach_no_argv_and_no_file(
        self, runtime: HolderRuntime, holder_home: Path,
    ) -> None:
        code = (
            "import os, time\n"
            "print('ENV_' + os.environ.get('API_KEY', 'missing'), flush=True)\n"
            "time.sleep(300)\n"
        )
        backend = HeldPtyBackend(runtime, "s1", no_fallback)
        backend.set_meta({"session_id": "s1", "hook_token": "hook-token-SECRET"})
        backend.spawn(
            python_child(code), cwd=None, env={"API_KEY": "env-value-SECRET"}, rows=24, cols=80,
        )
        try:
            # The CLI itself did get its environment.
            _read_until(backend, b"ENV_env-value-SECRET")
            record = json.loads(
                Path(wire.record_path(str(runtime.socket_path("s1")))).read_text("utf-8")
            )
            holder_argv = subprocess.run(
                ["ps", "-ww", "-o", "args=", "-p", str(record["holder_pid"])],
                capture_output=True, check=True,
            ).stdout
            files = {
                path: path.read_bytes() for path in holder_home.rglob("*") if path.is_file()
            }
        finally:
            backend.close()

        assert b"pty_holder.py" in holder_argv
        assert record["child_pid"] == backend.get_pid()
        assert files[runtime.log_path]
        for secret in (b"env-value-SECRET", b"hook-token-SECRET"):
            assert secret not in holder_argv
            assert [path for path, content in files.items() if secret in content] == []
