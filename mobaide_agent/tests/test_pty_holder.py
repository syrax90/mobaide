"""Tests for the PTY holder: the process that keeps one terminal session's CLI
running while no agent process runs (``mobaide/core/pty_holder.py``).

A break here loses a session at the next agent restart, leaves a CLI running
that nothing can stop, or hands a session's terminal to another local user.

``PtyHolder`` runs here in a thread of the test process, on a real PTY, with a
small stdlib program as the CLI. The end-of-life rules run on ``_ManualClock``,
so no test waits out a real time limit. The agent's side of the socket is
covered in ``test_held_pty.py``.
"""
from __future__ import annotations

import json
import os
import signal
import struct
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mobaide.core import pty_holder as wire
from mobaide.launcher import __main__ as launcher

from .conftest import skip_if_not_linux
from .held_pty_support import SLEEPER, RawClient, pid_alive, python_child, wait_until

pytestmark = [skip_if_not_linux, pytest.mark.timeout(60)]

_SESSION_ID = "held-session"


class _ManualClock:
    """A monotonic clock that a test moves by hand.

    The holder reads it in every turn of its loop. ``wait_for_loop`` returns
    after enough reads that one full turn ran at the current time: the loop
    then saw every connection change and applied every time limit.
    """

    def __init__(self) -> None:
        self._now = 1000.0
        self._reads = 0
        self._changed = threading.Condition()

    def __call__(self) -> float:
        with self._changed:
            self._reads += 1
            self._changed.notify_all()
            return self._now

    def advance(self, seconds: float) -> None:
        with self._changed:
            self._now += seconds

    def wait_for_loop(self, timeout: float = 10.0) -> None:
        with self._changed:
            target = self._reads + 4
            assert self._changed.wait_for(
                lambda: self._reads >= target, timeout
            ), "the holder's loop does not run"


class _FailingClock:
    """A clock that raises once when a test sets ``fail_next``: a fault in the
    middle of the holder's loop."""

    def __init__(self) -> None:
        self.fail_next = False

    def __call__(self) -> float:
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("fault in the holder's loop")
        return time.monotonic()


class _Holder:
    """A ``PtyHolder`` whose loop runs in a thread."""

    def __init__(self, holder: wire.PtyHolder, socket_path: Path) -> None:
        ready = holder.start()
        self.socket_path = socket_path
        self.child_pid: int = ready["child_pid"]
        self._thread = threading.Thread(
            target=holder.run, name="pty-holder-under-test", daemon=True,
        )
        self._thread.start()

    def connect(self) -> RawClient:
        return RawClient(self.socket_path)

    def hello(self) -> dict[str, Any]:
        with self.connect() as client:
            return client.hello()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def ended(self, timeout: float = 10.0) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def files(self) -> list[str]:
        """The socket and the record, when they exist."""
        paths = (str(self.socket_path), wire.record_path(str(self.socket_path)))
        return [path for path in paths if os.path.lexists(path)]

    def stop(self) -> None:
        if self._thread.is_alive():
            try:
                with RawClient(self.socket_path, timeout=5.0) as client:
                    client.send(wire.FRAME_SHUTDOWN)
                    while client.next_frame() is not None:
                        pass
            except OSError:
                pass
            self._thread.join(10.0)
        if pid_alive(self.child_pid):
            try:
                os.killpg(self.child_pid, signal.SIGKILL)
            except OSError:
                pass


def _spec(home: Path, socket_dir: Path, argv: list[str], **overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "session_id": _SESSION_ID,
        "namespace": "ns-under-test",
        "socket_path": str(socket_dir / f"{_SESSION_ID}{wire.SOCKET_SUFFIX}"),
        "argv": argv,
        "cwd": None,
        "env": {**os.environ, "TERM": "xterm-256color"},
        "rows": 24,
        "cols": 80,
        "ring_bytes": 1 << 20,
        "orphan_seconds": 3600.0,
        "prefix": str(home),
        "log_path": str(home / "pty-holder.log"),
        "release": None,
        "agent_version": "0.0.0-test",
        "meta": {},
    }
    spec.update(overrides)
    return spec


@pytest.fixture
def socket_dir(holder_home: Path) -> Path:
    directory = holder_home / "run" / "pty-ns-under-test"
    directory.mkdir(parents=True, mode=0o700)
    return directory


@pytest.fixture
def start_holder(
    holder_home: Path, socket_dir: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Callable[..., _Holder]]:
    # A holder thread gets no SIGCHLD: it sees its child's exit on the next
    # turn of the loop, so the turns are short here.
    monkeypatch.setattr(wire, "IDLE_TICK_SECONDS", 0.02)
    started: list[_Holder] = []

    def start(
        argv: list[str],
        *,
        clock: Callable[[], float] = time.monotonic,
        peer_uid: Callable[[Any], int | None] = wire.peer_uid,
        **overrides: Any,
    ) -> _Holder:
        spec = _spec(holder_home, socket_dir, argv, **overrides)
        holder = _Holder(
            wire.PtyHolder(spec, peer_uid=peer_uid, clock=clock),
            Path(spec["socket_path"]),
        )
        started.append(holder)
        return holder

    yield start
    for holder in started:
        holder.stop()


class TestFrames:
    def test_a_stream_cut_at_every_byte_gives_the_same_frames(self) -> None:
        frames = [
            (wire.FRAME_INPUT, b"ls -la\r"),
            (wire.FRAME_SHUTDOWN, b""),
            (wire.FRAME_OUTPUT, wire.OFFSET.pack(1 << 40) + b"\x1b[2Jdone"),
        ]
        stream = b"".join(wire.encode_frame(kind, payload) for kind, payload in frames)
        decoder = wire.FrameDecoder()

        decoded = [
            frame for byte in stream for frame in decoder.feed(bytes([byte]))
        ]

        assert decoded == frames

    def test_a_frame_over_the_size_cap_is_refused(self) -> None:
        header = wire.HEADER.pack(wire.MAX_FRAME_BYTES + 1, wire.FRAME_INPUT)

        with pytest.raises(ValueError):
            wire.FrameDecoder().feed(header)

    def test_the_frames_that_end_a_holder_keep_their_bytes(self) -> None:
        # Every agent version and the launcher end a holder of any version
        # with these, so their bytes are fixed for good.
        assert wire.encode_frame(wire.FRAME_SHUTDOWN) == b"\x00\x00\x00\x00\x09"
        assert wire.encode_frame(wire.FRAME_SIGNAL, wire.SIGNAL_TERM) == (
            b"\x00\x00\x00\x04\x06TERM"
        )
        assert wire.encode_frame(wire.FRAME_SIGNAL, wire.SIGNAL_KILL) == (
            b"\x00\x00\x00\x04\x06KILL"
        )
        # The launcher imports nothing from the package and keeps a copy.
        assert launcher._HOLDER_SHUTDOWN_FRAME == wire.encode_frame(wire.FRAME_SHUTDOWN)


def _symlink_to_a_private_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "real"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target)
    return link


def _folder_open_to_the_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "open"
    directory.mkdir()
    directory.chmod(0o750)
    return directory


def _folder_of_another_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "foreign"
    directory.mkdir(mode=0o700)
    other_uid = os.getuid() + 1
    monkeypatch.setattr(wire.os, "getuid", lambda: other_uid)
    return directory


def _plain_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "file"
    path.write_bytes(b"")
    path.chmod(0o600)
    return path


class TestSocketFolder:
    """The sockets in the folder give control of the sessions, so the folder
    must be this user's alone."""

    @pytest.mark.parametrize(
        "make",
        [
            _symlink_to_a_private_folder,
            _folder_open_to_the_group,
            _folder_of_another_user,
            _plain_file,
        ],
    )
    def test_a_folder_another_user_could_control_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make,
    ) -> None:
        path = make(tmp_path, monkeypatch)

        with pytest.raises(OSError):
            wire.check_private_directory(str(path))

    def test_the_holder_does_not_listen_in_a_folder_it_cannot_trust(
        self, holder_home: Path,
    ) -> None:
        real = holder_home / "real"
        real.mkdir(mode=0o700)
        link = holder_home / "link"
        link.symlink_to(real)
        holder = wire.PtyHolder(_spec(holder_home, link, SLEEPER))

        try:
            with pytest.raises(OSError):
                holder.start()
        finally:
            holder.abort()

        assert list(real.iterdir()) == []


class TestStart:
    def test_a_holder_the_agent_stopped_waiting_for_starts_nothing(
        self, holder_home: Path, socket_dir: Path,
    ) -> None:
        # The agent then runs the session itself: a late holder would run a
        # second copy of the CLI.
        spec = _spec(holder_home, socket_dir, SLEEPER, spawn_deadline=time.time() - 1)
        holder = wire.PtyHolder(spec)

        try:
            with pytest.raises(TimeoutError):
                holder.start()
        finally:
            holder.abort()

        assert list(socket_dir.iterdir()) == []


_BLOCK = b"%015d."
_READY = b"READY"


def _stream(blocks: int) -> bytes:
    return b"".join(_BLOCK % index for index in range(blocks))


def _stream_child(
    blocks: int, done_file: Path | None = None, *, on_signal: bool = False,
) -> list[str]:
    """Writes ``_stream(blocks)``, then makes ``done_file`` and exits.

    With ``on_signal`` it first writes ``_READY`` and waits for SIGUSR1.
    """
    code = (
        "import sys\n"
        "write = sys.stdout.buffer.write\n"
        f"for index in range({blocks}):\n"
        "    write(b'%015d.' % index)\n"
        "sys.stdout.flush()\n"
    )
    if on_signal:
        code = (
            "import os, signal\n"
            "signal.signal(signal.SIGUSR1, lambda *_: None)\n"
            f"os.write(1, {_READY!r})\n"
            "signal.pause()\n"
        ) + code
    if done_file is not None:
        code += f"open({str(done_file)!r}, 'w').close()\n"
    return python_child(code, unbuffered=False)


class TestOutputRing:
    def test_a_cli_nobody_reads_runs_to_its_end_and_the_ring_keeps_its_tail(
        self, start_holder, holder_home: Path,
    ) -> None:
        ring = 4 * 1024 * 1024
        total = 10 * 1024 * 1024
        expected = _stream(total // len(_BLOCK % 0))
        done_file = holder_home / "child-done"
        holder = start_holder(
            _stream_child(total // len(_BLOCK % 0), done_file), ring_bytes=ring,
        )

        # No agent is connected. A holder that did not read the terminal would
        # leave the child blocked on a full one for good.
        wait_until(done_file.exists, timeout=45.0)
        hello = wait_until(
            lambda: (h := holder.hello())["ring_end"] == total
            and h["exit_status"] == 0
            and h
        )
        assert hello["protocol"] == 1
        assert hello["ring_start"] == total - ring

        with holder.connect() as client:
            client.hello()
            client.attach(0)
            first, output, exit_frame = client.read_output()

        assert first == total - ring
        assert output == expected[total - ring:]
        assert exit_frame == {"status": 0}

    @pytest.mark.parametrize("offset", [0, 12_345, 64_000])
    def test_attach_streams_exactly_the_bytes_from_its_offset(
        self, start_holder, offset: int,
    ) -> None:
        blocks = 4_000
        expected = _stream(blocks)
        holder = start_holder(_stream_child(blocks))
        wait_until(lambda: holder.hello()["ring_end"] == len(expected))

        with holder.connect() as client:
            client.hello()
            client.attach(offset)
            first, output, exit_frame = client.read_output()

        assert first == (offset if offset < len(expected) else None)
        assert output == expected[offset:]
        assert exit_frame == {"status": 0}


def _wait_for_a_holder_that_reads_on(done_file: Path) -> None:
    """Give a holder that does not wait for its agent the time to read the
    CLI to its end. One that waits never gets there, however long this is."""
    try:
        wait_until(done_file.exists, timeout=0.5)
    except AssertionError:
        pass


class TestAgentThatFallsBehind:
    """An attached agent that is a whole ring behind is waited for, as a
    terminal holds a program back, but only while it still reads.

    The clock stands still unless a test moves it, so an agent never counts
    as stuck by accident. The stream is larger than everything between the
    CLI and the agent can buffer.
    """

    _RING = 256 * 1024
    _BLOCKS = 2 * 1024 * 1024 // len(_BLOCK % 0)

    def _start_stream_to_an_attached_agent(
        self, start_holder, clock: _ManualClock, done_file: Path,
    ) -> tuple[_Holder, RawClient]:
        """A holder whose CLI has started its stream, and an agent that is
        attached and has read nothing of the stream."""
        holder = start_holder(
            _stream_child(self._BLOCKS, done_file, on_signal=True),
            clock=clock,
            ring_bytes=self._RING,
        )
        client = holder.connect()
        try:
            client.hello()
            client.attach(0)
            client.read_output(lambda seen: seen == _READY)
            os.kill(holder.child_pid, signal.SIGUSR1)
        except BaseException:
            client.close()
            raise
        return holder, client

    def test_an_agent_that_reads_late_still_gets_every_byte(
        self, start_holder, holder_home: Path,
    ) -> None:
        done_file = holder_home / "child-done"
        _holder, client = self._start_stream_to_an_attached_agent(
            start_holder, _ManualClock(), done_file,
        )
        with client:
            # A holder that read on would be many rings ahead by now, and
            # the agent's stream would go on behind a gap.
            _wait_for_a_holder_that_reads_on(done_file)

            first, output, exit_frame = client.read_output()

        assert first == len(_READY)
        assert output == _stream(self._BLOCKS)
        assert exit_frame == {"status": 0}

    @pytest.mark.parametrize("agent", ["stops_reading", "disconnects"])
    def test_a_cli_is_held_back_only_for_an_agent_that_still_reads(
        self, start_holder, holder_home: Path, agent: str,
    ) -> None:
        clock = _ManualClock()
        done_file = holder_home / "child-done"
        holder, client = self._start_stream_to_an_attached_agent(
            start_holder, clock, done_file,
        )
        with client:
            _wait_for_a_holder_that_reads_on(done_file)
            assert not done_file.exists()

            # An agent process that hangs, or one that ends (a restart): the
            # CLI must never hang on it.
            if agent == "stops_reading":
                clock.advance(wire.CLIENT_STALL_SECONDS)
            else:
                client.close()

            wait_until(done_file.exists)
            total = len(_READY) + len(_stream(self._BLOCKS))
            hello = wait_until(
                lambda: (h := holder.hello())["ring_end"] == total
                and h["exit_status"] == 0
                and h
            )
            assert hello["ring_start"] == total - self._RING


# Reads nothing from its terminal until SIGUSR1; from then on says how many
# bytes it has read, after each read.
_LATE_READER = """
import os, signal, tty
tty.setraw(0)
signal.signal(signal.SIGUSR1, lambda *_: None)
os.write(1, b"READY")
signal.pause()
total = 0
while True:
    data = os.read(0, 65536)
    if not data:
        break
    total += len(data)
    os.write(1, b"<%d>" % total)
"""


def _input_acks_until(
    client: RawClient, done: Callable[[tuple[int, int]], bool],
) -> list[tuple[int, int]]:
    """The INPUT_ACK frames up to the first one that makes ``done`` true, as
    (bytes received on this connection, bytes not yet in the PTY).

    Frame type and layout are written out here: a holder outlives the agent
    process that started it, so a later agent release reads these bytes too.
    """
    acks: list[tuple[int, int]] = []
    while not acks or not done(acks[-1]):
        frame = client.next_frame()
        assert frame is not None, "the holder closed the connection"
        kind, payload = frame
        if kind == 10:
            acks.append(struct.unpack("!QQ", payload))
    return acks


class TestInput:
    def test_input_is_acknowledged_with_what_the_terminal_has_not_taken_yet(
        self, start_holder,
    ) -> None:
        # The agent sends on only as fast as the acknowledgements say the
        # CLI reads: a count that is wrong stalls a paste, or lets the holder
        # drop a part of it.
        holder = start_holder(python_child(_LATE_READER))
        typed = bytes(range(256)) * 800
        with holder.connect() as client:
            client.hello()
            client.attach(0)
            client.read_output(lambda seen: seen == b"READY")

            client.send(wire.FRAME_INPUT, typed)

            # More than a terminal takes from a program that does not read.
            [*_, (received, waiting)] = _input_acks_until(
                client, lambda ack: ack[0] == len(typed)
            )
            assert 0 < waiting < received

            os.kill(holder.child_pid, signal.SIGUSR1)

            _input_acks_until(client, lambda ack: ack == (len(typed), 0))
            client.read_output(lambda seen: b"<%d>" % len(typed) in seen)

        # Each connection is counted on its own.
        with holder.connect() as newer:
            newer.hello()
            newer.send(wire.FRAME_INPUT, b"later")

            assert _input_acks_until(newer, lambda ack: ack[1] == 0)[-1] == (5, 0)


class TestConnections:
    def test_a_newer_connection_replaces_the_older_one(
        self, start_holder,
    ) -> None:
        holder = start_holder(SLEEPER)
        older = holder.connect()
        older.hello()
        older.send(wire.FRAME_META_SET, json.dumps({"title": "kept"}).encode())

        newer = holder.connect()
        try:
            hello = newer.hello()
            assert older.next_frame() is None
            assert hello["meta"] == {"title": "kept"}
            assert hello["session_id"] == _SESSION_ID
            assert hello["child_pid"] == holder.child_pid
        finally:
            older.close()
            newer.close()

    def test_a_connection_of_another_user_gets_nothing(self, start_holder) -> None:
        peer = {"uid": os.getuid() + 1}
        holder = start_holder(SLEEPER, peer_uid=lambda _conn: peer["uid"])

        with holder.connect() as stranger:
            assert stranger.next_frame() is None

        assert pid_alive(holder.child_pid)
        peer["uid"] = os.getuid()
        assert holder.hello()["session_id"] == _SESSION_ID


# A CLI and a program it started. The program ignores the hang-up that the
# terminal sends when the CLI dies, as a tool started with ``nohup`` does: only
# a signal for the whole process group reaches it.
_GROUP_CHILD = """
import os, signal, subprocess, sys, time
helper = subprocess.Popen([sys.executable, "-c", (
    "import signal, time\\n"
    "signal.signal(signal.SIGHUP, signal.SIG_IGN)\\n"
    "signal.signal(signal.SIGTERM, lambda *_: print('HELPER_GOT_TERM', flush=True))\\n"
    "print('HELPER_READY', flush=True)\\n"
    "while True:\\n"
    "    time.sleep(0.05)\\n"
)])
signal.signal(signal.SIGTERM, lambda *_: print("CLI_GOT_TERM", flush=True))
print(f"PIDS {os.getpid()} {helper.pid} END", flush=True)
while True:
    time.sleep(0.05)
"""


class TestEndingTheCli:
    def test_signals_reach_the_whole_process_group_then_shutdown_removes_the_holder(
        self, start_holder,
    ) -> None:
        holder = start_holder(python_child(_GROUP_CHILD))
        with holder.connect() as client:
            client.hello()
            client.attach(0)
            _first, output, _exit = client.read_output(
                lambda seen: b"END" in seen and b"HELPER_READY" in seen
            )
            child_pid, helper_pid = (
                int(pid) for pid in output.split(b"PIDS ")[1].split(b" END")[0].split()
            )
            assert child_pid == holder.child_pid

            client.send(wire.FRAME_SIGNAL, wire.SIGNAL_TERM)
            client.read_output(
                lambda seen: b"CLI_GOT_TERM" in seen and b"HELPER_GOT_TERM" in seen
            )

            client.send(wire.FRAME_SIGNAL, wire.SIGNAL_KILL)
            _first, _output, exit_frame = client.read_output()

            assert exit_frame == {"status": -signal.SIGKILL}
            wait_until(lambda: not pid_alive(child_pid) and not pid_alive(helper_pid))
            # The status stays until an agent has it; then the holder goes.
            assert holder.files() != []
            client.send(wire.FRAME_SHUTDOWN)
            assert client.next_frame() is None

        assert holder.ended()
        assert holder.files() == []


class TestEndOfLife:
    """A holder that nobody can use any more must not leave its CLI running."""

    def test_a_holder_no_agent_ever_connected_to_ends_its_cli(self, start_holder) -> None:
        clock = _ManualClock()
        holder = start_holder(SLEEPER, clock=clock)

        clock.advance(wire.FIRST_ATTACH_SECONDS - 1)
        clock.wait_for_loop()
        assert holder.running and pid_alive(holder.child_pid)

        clock.advance(2)
        assert holder.ended()
        assert not pid_alive(holder.child_pid)
        assert holder.files() == []

    def test_the_orphan_limit_counts_only_the_time_without_an_agent(
        self, start_holder,
    ) -> None:
        clock = _ManualClock()
        holder = start_holder(SLEEPER, clock=clock, orphan_seconds=100.0)
        client = holder.connect()
        client.hello()

        clock.advance(1000)
        clock.wait_for_loop()
        assert holder.running and pid_alive(holder.child_pid)

        client.close()
        clock.wait_for_loop()
        clock.advance(99)
        clock.wait_for_loop()
        assert holder.running and pid_alive(holder.child_pid)

        clock.advance(2)
        assert holder.ended()
        assert not pid_alive(holder.child_pid)
        assert holder.files() == []

    @pytest.mark.parametrize("gone", ["state_folder", "socket_file"])
    def test_a_holder_whose_install_is_gone_ends_its_cli(
        self, start_holder, holder_home: Path, gone: str,
    ) -> None:
        clock = _ManualClock()
        prefix = holder_home / "install"
        prefix.mkdir()
        holder = start_holder(SLEEPER, clock=clock, prefix=str(prefix))
        # An agent stays connected: this is not the orphan limit.
        client = holder.connect()
        try:
            client.hello()
            if gone == "state_folder":
                prefix.rmdir()
            else:
                os.unlink(holder.socket_path)

            clock.advance(wire.PREFIX_CHECK_SECONDS + 1)

            assert holder.ended()
            assert not pid_alive(holder.child_pid)
            assert holder.files() == []
        finally:
            client.close()

    def test_an_ended_cli_keeps_its_status_for_a_while_then_the_holder_goes(
        self, start_holder,
    ) -> None:
        clock = _ManualClock()
        holder = start_holder(python_child("raise SystemExit(3)"), clock=clock)
        wait_until(lambda: holder.hello()["exit_status"] == 3)

        clock.advance(wire.COLLECT_SECONDS - 1)
        clock.wait_for_loop()
        assert holder.hello()["exit_status"] == 3

        clock.advance(2)
        assert holder.ended()
        assert holder.files() == []

    def test_a_fault_in_the_holders_loop_ends_the_cli(
        self, holder_home: Path, socket_dir: Path,
    ) -> None:
        # Ignores the hang-up that the end of the holder sends, as a tool
        # started with ``nohup`` does: left alone, it would run on with
        # nothing that can reach it.
        ready_file = holder_home / "child-ready"
        code = (
            "import signal, time\n"
            "signal.signal(signal.SIGHUP, signal.SIG_IGN)\n"
            f"open({str(ready_file)!r}, 'w').close()\n"
            "time.sleep(300)\n"
        )
        clock = _FailingClock()
        holder = wire.PtyHolder(_spec(holder_home, socket_dir, python_child(code)), clock=clock)
        pid = holder.start()["child_pid"]
        try:
            wait_until(ready_file.exists)
            clock.fail_next = True

            with pytest.raises(RuntimeError):
                holder.run()

            assert not pid_alive(pid)
            assert list(socket_dir.iterdir()) == []
        finally:
            if pid_alive(pid):
                os.killpg(pid, signal.SIGKILL)
