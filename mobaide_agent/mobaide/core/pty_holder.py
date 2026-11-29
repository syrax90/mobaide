"""Hold one terminal session's PTY so the session outlives the agent process.

The agent starts one holder per terminal session as
``python -I -S pty_holder.py <session_id>``. The holder owns the PTY master and
the CLI in it, reads the CLI's output all the time into a ring, and serves one
agent connection over a Unix socket. When the agent process ends, the CLI keeps
running here; the next agent process finds the socket and takes the session
over (see :mod:`.held_pty`).

Stdlib only, and no import from the rest of ``mobaide``: the holder must stay
small, and it runs across agent updates.

Wire format, one frame: a 4-byte big-endian payload length, a 1-byte frame
type, then the payload.

=========  =========  =====================================================
Frame      Direction  Payload
=========  =========  =====================================================
HELLO      holder →   JSON object, sent first on every connection
ATTACH     agent →    8-byte offset: stream the output from this byte on
OUTPUT     holder →   8-byte offset of the first byte, then raw PTY bytes
INPUT      agent →    raw bytes for the PTY
RESIZE     agent →    2-byte rows, 2-byte columns
SIGNAL     agent →    ``TERM`` or ``KILL``, for the CLI's process group
META_SET   agent →    JSON object the holder keeps and returns in HELLO
EXIT       holder →   JSON object with the CLI's exit status
SHUTDOWN   agent →    empty: end the CLI if it still runs, then exit
INPUT_ACK  holder →   8-byte count of INPUT bytes received on this
                      connection, 8-byte count of bytes not yet in the PTY
=========  =========  =====================================================

The frame layout, the ``protocol`` key of HELLO, SIGNAL and SHUTDOWN never
change, so every agent version can end every holder. There is no frame that
starts a program: the command, its folder and its environment arrive once, on
the holder's stdin, and are never written to a file or put in an argv.
"""
from __future__ import annotations

import json
import os
import selectors
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable
from typing import Any

PROTOCOL_VERSION = 1

FRAME_HELLO = 1
FRAME_ATTACH = 2
FRAME_OUTPUT = 3
FRAME_INPUT = 4
FRAME_RESIZE = 5
FRAME_SIGNAL = 6
FRAME_META_SET = 7
FRAME_EXIT = 8
FRAME_SHUTDOWN = 9
FRAME_INPUT_ACK = 10

SIGNAL_TERM = b"TERM"
SIGNAL_KILL = b"KILL"

HEADER = struct.Struct("!IB")
OFFSET = struct.Struct("!Q")
WINSIZE = struct.Struct("!HH")
INPUT_ACK = struct.Struct("!QQ")

MAX_FRAME_BYTES = 1 << 20
OUTPUT_CHUNK_BYTES = 64 * 1024
# Input waiting for a CLI that does not read its terminal. More is dropped.
# The agent keeps far less in flight (it waits for INPUT_ACK); the cap only
# bounds what a peer that ignores the acks can make the holder keep.
MAX_PENDING_INPUT_BYTES = 8 << 20
# An attached agent that is a whole ring behind is waited for while it still
# reads. After this long with nothing sent to it, the CLI is read again.
CLIENT_STALL_SECONDS = 1.0

SOCKET_SUFFIX = ".sock"
# Beside each socket: which release the holder runs from, for the launcher.
RECORD_SUFFIX = ".json"

# Between SIGTERM and SIGKILL when the holder ends the CLI itself.
TERM_GRACE_SECONDS = 2.0
# How long the last output of an ended CLI may still arrive.
EXIT_DRAIN_SECONDS = 0.5
# How long an ended CLI's status waits for an agent to collect it.
COLLECT_SECONDS = 600.0
# An agent that started a holder connects at once; without it nobody knows
# the CLI runs.
FIRST_ATTACH_SECONDS = 30.0
PREFIX_CHECK_SECONDS = 30.0
IDLE_TICK_SECONDS = 1.0
FAST_TICK_SECONDS = 0.05
FAST_TICK_WINDOW_SECONDS = 3.0
LOG_MAX_BYTES = 1 << 20


def encode_frame(kind: int, payload: bytes = b"") -> bytes:
    return HEADER.pack(len(payload), kind) + payload


class FrameDecoder:
    """Reassembles frames from a byte stream. Raises ``ValueError`` for a
    frame longer than ``MAX_FRAME_BYTES``."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        self._buffer += data
        frames: list[tuple[int, bytes]] = []
        while len(self._buffer) >= HEADER.size:
            length, kind = HEADER.unpack_from(self._buffer)
            if length > MAX_FRAME_BYTES:
                raise ValueError(f"frame of {length} bytes")
            end = HEADER.size + length
            if len(self._buffer) < end:
                break
            frames.append((kind, bytes(self._buffer[HEADER.size:end])))
            del self._buffer[:end]
        return frames


def peer_uid(conn: socket.socket) -> int | None:
    """The user id of the process at the other end of a Unix socket."""
    try:
        if sys.platform.startswith("linux"):
            creds = conn.getsockopt(
                socket.SOL_SOCKET, getattr(socket, "SO_PEERCRED", 17), struct.calcsize("3i")
            )
            return struct.unpack("3i", creds)[1]
        # macOS and the BSDs: LOCAL_PEERCRED on SOL_LOCAL gives a struct
        # xucred, whose second field is the user id.
        creds = conn.getsockopt(0, 1, 76)
        return struct.unpack_from("=II", creds)[1]
    except (OSError, struct.error):
        return None


def check_private_directory(path: str) -> None:
    """Raise ``OSError`` unless ``path`` is a plain directory that only
    this user can enter. The sockets in it give control of the sessions."""
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"not a plain directory: {path}")
    if info.st_uid != os.getuid():
        raise OSError(f"directory belongs to another user: {path}")
    if info.st_mode & 0o077:
        raise OSError(f"directory is open to other users: {path}")


def record_path(socket_path: str) -> str:
    return socket_path[: -len(SOCKET_SUFFIX)] + RECORD_SUFFIX


class _Client:
    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.decoder = FrameDecoder()
        self.control: deque[bytes] = deque()
        self.outbuf = bytearray()
        # The offset of the next output byte to send; None before ATTACH.
        self.cursor: int | None = None
        self.exit_sent = False
        self.events = selectors.EVENT_READ | selectors.EVENT_WRITE
        self.input_received = 0
        self.ack_due = False
        # When bytes last went out to this agent.
        self.progress_at = 0.0


class PtyHolder:
    """One session's PTY, its output ring and its socket.

    ``spec`` keys: ``session_id``, ``namespace``, ``socket_path``, ``argv``, ``cwd``,
    ``env``, ``rows``, ``cols``, ``ring_bytes``, ``orphan_seconds``, ``prefix``,
    ``log_path``, ``release``, ``agent_version``, ``spawn_deadline``, ``meta``.
    """

    def __init__(
        self,
        spec: dict[str, Any],
        *,
        peer_uid: Callable[[socket.socket], int | None] = peer_uid,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._spec = spec
        self._session_id = str(spec["session_id"])
        self._socket_path = str(spec["socket_path"])
        self._ring_cap = max(int(spec.get("ring_bytes") or 0), 1)
        self._read_bytes = min(OUTPUT_CHUNK_BYTES, self._ring_cap)
        self._orphan_seconds = float(spec.get("orphan_seconds") or 0)
        self._prefix = spec.get("prefix")
        self._log_path = spec.get("log_path")
        self._meta: dict[str, Any] = dict(spec.get("meta") or {})
        self._peer_uid = peer_uid
        self._clock = clock
        self._selector = selectors.DefaultSelector()
        self._listener: socket.socket | None = None
        self._master: int | None = None
        self._process: subprocess.Popen | None = None  # type: ignore[type-arg]
        self._client: _Client | None = None
        self._ring = bytearray()
        self._ring_end = 0
        self._pending_input = bytearray()
        self._master_events = selectors.EVENT_READ
        self._exit_status: int | None = None
        self._exited_at = 0.0
        self._master_closed_at = 0.0
        self._started_wall = time.time()
        self._started_at = clock()
        self._detached_at = self._started_at
        self._ever_attached = False
        self._next_prefix_check = self._started_at + PREFIX_CHECK_SECONDS
        self._fast_until = 0.0
        self._terminate_requested = False
        self._wakeup_fds: tuple[int, int] | None = None
        self._done = False

    def start(self) -> dict[str, Any]:
        """Bind the socket and start the CLI. Raises on any failure."""
        spec = self._spec
        deadline = spec.get("spawn_deadline")
        if deadline is not None and time.time() > float(deadline):
            raise TimeoutError("the agent stopped waiting for this holder")
        check_private_directory(os.path.dirname(self._socket_path))
        try:
            os.unlink(self._socket_path)
        except FileNotFoundError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener = listener
        listener.bind(self._socket_path)
        os.chmod(self._socket_path, 0o600)
        # Room for an agent that tries again while the holder is busy: with
        # a full queue a connection is refused, which reads as "gone".
        listener.listen(16)
        listener.setblocking(False)

        master, process = _load_spawn_module().spawn_on_pty(
            list(spec["argv"]),
            spec.get("cwd"),
            dict(spec["env"]),
            int(spec["rows"]),
            int(spec["cols"]),
        )
        self._master, self._process = master, process
        os.set_blocking(master, False)
        self._selector.register(listener, selectors.EVENT_READ, self._on_listener)
        self._selector.register(master, selectors.EVENT_READ, self._on_master)
        self._write_record()
        # The command line and the environment are the CLI's from here on:
        # the holder keeps no copy.
        self._spec = {k: v for k, v in spec.items() if k not in ("argv", "env")}
        self._log("start", child_pid=process.pid)
        return {"holder_pid": os.getpid(), "child_pid": process.pid}

    def install_signal_handlers(self) -> None:
        """Wake the loop when the CLI ends or the holder is asked to stop.
        Main thread only; without it the loop notices on its next tick."""
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        os.set_blocking(write_fd, False)
        self._wakeup_fds = (read_fd, write_fd)
        self._selector.register(read_fd, selectors.EVENT_READ, self._on_wakeup)
        signal.set_wakeup_fd(write_fd, warn_on_full_buffer=False)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, self._on_terminate_signal)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    def run(self) -> int:
        try:
            while not self._done:
                for key, mask in self._selector.select(self._tick_seconds()):
                    key.data(mask)
                    if self._done:
                        break
                if not self._done:
                    self._tick()
        except BaseException:
            # A fault here must not leave a CLI that nothing can reach.
            self._log("crash")
            self._end_child()
            raise
        finally:
            self._cleanup()
        return 0

    def abort(self) -> None:
        """Undo a start that the agent will not use."""
        if self._process is not None:
            self._end_child()
        self._cleanup()

    def _tick_seconds(self) -> float:
        return FAST_TICK_SECONDS if self._clock() < self._fast_until else IDLE_TICK_SECONDS

    def _tick(self) -> None:
        now = self._clock()
        if self._terminate_requested:
            self._finish("signal", end_child=True)
            return
        assert self._process is not None
        if self._exit_status is None:
            status = self._process.poll()
            if status is not None:
                self._exit_status = status
                self._exited_at = now
                self._fast_until = now + FAST_TICK_WINDOW_SECONDS
                self._log("child_exit", status=status)
        if self._exit_status is not None and self._master is not None:
            if now - self._exited_at >= EXIT_DRAIN_SECONDS:
                # A program the CLI left behind can keep the terminal open.
                self._close_master()
        if self._exit_status is None and self._master is None:
            # The CLI closed its terminal but still runs: nobody can use it.
            if now - self._master_closed_at >= TERM_GRACE_SECONDS:
                self._end_child()
        if self._exit_status is not None and self._master is None:
            if now - self._exited_at >= COLLECT_SECONDS:
                self._finish("status_not_collected", end_child=False)
                return
            self._update_client_interest()
        self._update_master_interest()
        if self._client is None:
            if not self._ever_attached and now - self._started_at >= FIRST_ATTACH_SECONDS:
                self._finish("never_attached", end_child=True)
                return
            if self._orphan_seconds > 0 and now - self._detached_at >= self._orphan_seconds:
                self._finish("orphan_timeout", end_child=True)
                return
        if now >= self._next_prefix_check:
            self._next_prefix_check = now + PREFIX_CHECK_SECONDS
            if (self._prefix and not os.path.isdir(self._prefix)) or not os.path.lexists(
                self._socket_path
            ):
                self._finish("install_gone", end_child=True)

    def _finish(self, reason: str, *, end_child: bool) -> None:
        if end_child:
            self._end_child()
        self._log("exit", reason=reason)
        self._done = True

    def _on_terminate_signal(self, *_: object) -> None:
        self._terminate_requested = True

    def _on_wakeup(self, _mask: int) -> None:
        assert self._wakeup_fds is not None
        try:
            os.read(self._wakeup_fds[0], 4096)
        except OSError:
            pass

    def _on_listener(self, _mask: int) -> None:
        assert self._listener is not None
        try:
            conn, _ = self._listener.accept()
        except OSError:
            return
        if self._peer_uid(conn) != os.getuid():
            self._log("refused", reason="other_user")
            conn.close()
            return
        if self._client is not None:
            # A frame the old connection already sent (SHUTDOWN from a
            # command-line tool) must not be lost to the new one.
            self._read_client()
            if self._done:
                conn.close()
                return
            if self._client is not None:
                self._drop_client("replaced")
        conn.setblocking(False)
        client = _Client(conn)
        client.progress_at = self._clock()
        client.control.append(
            encode_frame(FRAME_HELLO, json.dumps(self._hello()).encode("utf-8"))
        )
        self._client = client
        self._ever_attached = True
        self._selector.register(
            conn, selectors.EVENT_READ | selectors.EVENT_WRITE, self._on_client
        )
        self._log("attach")

    def _hello(self) -> dict[str, Any]:
        assert self._process is not None
        return {
            "protocol": PROTOCOL_VERSION,
            "holder_version": self._spec.get("agent_version"),
            "namespace": self._spec.get("namespace"),
            "session_id": self._session_id,
            "holder_pid": os.getpid(),
            "child_pid": self._process.pid,
            "started_at": self._started_wall,
            "ring_start": self._ring_end - len(self._ring),
            "ring_end": self._ring_end,
            "exit_status": self._exit_status,
            "meta": self._meta,
        }

    def _on_master(self, mask: int) -> None:
        if mask & selectors.EVENT_READ and self._master is not None:
            try:
                data: bytes | None = os.read(self._master, self._read_bytes)
            except BlockingIOError:
                data = None
            except OSError:
                data = b""
            if data == b"":
                self._close_master()
                return
            if data:
                self._append_output(data)
        if mask & selectors.EVENT_WRITE and self._master is not None:
            self._flush_input()

    def _append_output(self, data: bytes) -> None:
        self._ring += data
        self._ring_end += len(data)
        overflow = len(self._ring) - self._ring_cap
        if overflow > 0:
            del self._ring[:overflow]
        self._update_client_interest()
        self._update_master_interest()

    def _reads_master(self) -> bool:
        """Whether to take more output from the CLI now.

        With no agent attached, always: the ring drops its oldest bytes. An
        attached agent that is a whole ring behind but still reads is waited
        for, the way a terminal holds a program back, so it gets every byte.
        An agent that stopped reading is not waited for: the CLI must never
        hang on it.
        """
        client = self._client
        if client is None or client.cursor is None or self._exit_status is not None:
            return True
        if self._ring_end - client.cursor + self._read_bytes <= self._ring_cap:
            return True
        return self._clock() - client.progress_at >= CLIENT_STALL_SECONDS

    def _update_master_interest(self) -> None:
        if self._master is None:
            return
        events = selectors.EVENT_READ if self._reads_master() else 0
        if self._pending_input:
            events |= selectors.EVENT_WRITE
        if events == self._master_events:
            return
        if self._master_events == 0:
            self._selector.register(self._master, events, self._on_master)
        elif events == 0:
            self._selector.unregister(self._master)
        else:
            self._selector.modify(self._master, events, self._on_master)
        self._master_events = events

    def _close_master(self) -> None:
        if self._master is None:
            return
        if self._master_events:
            self._selector.unregister(self._master)
        try:
            os.close(self._master)
        except OSError:
            pass
        self._master = None
        self._master_events = 0
        self._pending_input.clear()
        if self._client is not None:
            self._client.ack_due = True
        now = self._clock()
        self._master_closed_at = now
        self._fast_until = now + FAST_TICK_WINDOW_SECONDS
        self._update_client_interest()

    def _flush_input(self) -> None:
        assert self._master is not None
        while self._pending_input:
            try:
                written = os.write(self._master, self._pending_input[:OUTPUT_CHUNK_BYTES])
            except BlockingIOError:
                break
            except OSError:
                self._pending_input.clear()
                break
            del self._pending_input[:written]
        if self._client is not None:
            self._client.ack_due = True
            self._update_client_interest()
        self._update_master_interest()

    def _on_client(self, mask: int) -> None:
        client = self._client
        if client is None:
            return
        if mask & selectors.EVENT_READ:
            self._read_client()
        if self._client is client and not self._done and mask & selectors.EVENT_WRITE:
            self._write_client(client)
        if self._client is client and not self._done:
            self._update_client_interest()

    def _read_client(self) -> None:
        client = self._client
        assert client is not None
        try:
            data = client.conn.recv(OUTPUT_CHUNK_BYTES)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._drop_client("detach")
            return
        try:
            frames = client.decoder.feed(data)
        except ValueError:
            self._drop_client("bad_frame")
            return
        for kind, payload in frames:
            try:
                self._handle_frame(client, kind, payload)
            except (ValueError, struct.error, OSError):
                self._log("bad_frame", kind=kind)
            if self._done or self._client is not client:
                return

    def _handle_frame(self, client: _Client, kind: int, payload: bytes) -> None:
        if kind == FRAME_ATTACH:
            (offset,) = OFFSET.unpack(payload)
            start = self._ring_end - len(self._ring)
            client.cursor = min(max(offset, start), self._ring_end)
            client.exit_sent = False
            client.progress_at = self._clock()
            self._update_master_interest()
        elif kind == FRAME_INPUT:
            client.input_received += len(payload)
            client.ack_due = True
            if self._master is None:
                return
            if len(self._pending_input) + len(payload) > MAX_PENDING_INPUT_BYTES:
                self._log("input_dropped", bytes=len(payload))
                return
            self._pending_input += payload
            self._flush_input()
        elif kind == FRAME_RESIZE:
            rows, cols = WINSIZE.unpack(payload)
            if self._master is not None:
                import fcntl
                import termios

                fcntl.ioctl(
                    self._master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0)
                )
        elif kind == FRAME_SIGNAL:
            self._fast_until = self._clock() + FAST_TICK_WINDOW_SECONDS
            self._signal_group(signal.SIGKILL if payload == SIGNAL_KILL else signal.SIGTERM)
        elif kind == FRAME_META_SET:
            meta = json.loads(payload)
            if isinstance(meta, dict):
                self._meta = meta
        elif kind == FRAME_SHUTDOWN:
            self._finish("shutdown", end_child=True)

    def _write_client(self, client: _Client) -> None:
        if not client.outbuf:
            self._fill_outbuf(client)
        if not client.outbuf:
            return
        try:
            sent = client.conn.send(client.outbuf)
        except BlockingIOError:
            return
        except OSError:
            self._drop_client("detach")
            return
        del client.outbuf[:sent]
        if sent:
            client.progress_at = self._clock()
            self._update_master_interest()

    def _fill_outbuf(self, client: _Client) -> None:
        """Queue the next frame. Output is read straight from the ring, so a
        slow agent costs no memory and never holds the CLI back."""
        if client.control:
            client.outbuf += client.control.popleft()
            return
        if client.ack_due:
            client.ack_due = False
            client.outbuf += encode_frame(
                FRAME_INPUT_ACK,
                INPUT_ACK.pack(client.input_received, len(self._pending_input)),
            )
            return
        if client.cursor is None:
            return
        start = self._ring_end - len(self._ring)
        if client.cursor < start:
            client.cursor = start
        if client.cursor < self._ring_end:
            at = client.cursor - start
            chunk = bytes(self._ring[at : at + OUTPUT_CHUNK_BYTES])
            client.outbuf += encode_frame(FRAME_OUTPUT, OFFSET.pack(client.cursor) + chunk)
            client.cursor += len(chunk)
        elif self._exit_due(client):
            client.outbuf += encode_frame(
                FRAME_EXIT, json.dumps({"status": self._exit_status}).encode("utf-8")
            )
            client.exit_sent = True

    def _exit_due(self, client: _Client) -> bool:
        return self._exit_status is not None and self._master is None and not client.exit_sent

    def _update_client_interest(self) -> None:
        client = self._client
        if client is None:
            return
        pending = bool(client.outbuf or client.control or client.ack_due) or (
            client.cursor is not None
            and (client.cursor < self._ring_end or self._exit_due(client))
        )
        events = selectors.EVENT_READ | (selectors.EVENT_WRITE if pending else 0)
        if events != client.events:
            client.events = events
            self._selector.modify(client.conn, events, self._on_client)

    def _drop_client(self, reason: str) -> None:
        client = self._client
        if client is None:
            return
        self._client = None
        try:
            self._selector.unregister(client.conn)
        except (KeyError, ValueError):
            pass
        client.conn.close()
        self._detached_at = self._clock()
        self._update_master_interest()
        self._log("detach", reason=reason)

    def _signal_group(self, signum: int) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(self._process.pid), signum)
        except (ProcessLookupError, PermissionError):
            pass

    def _end_child(self) -> None:
        """SIGTERM, a short wait, then SIGKILL, for the CLI's whole group."""
        if self._process is None or self._process.poll() is not None:
            return
        for signum in (signal.SIGTERM, signal.SIGKILL):
            self._signal_group(signum)
            deadline = self._clock() + TERM_GRACE_SECONDS
            while self._process.poll() is None and self._clock() < deadline:
                # Keep reading: a CLI that prints while it stops must not
                # block on a full terminal.
                self._discard_output(FAST_TICK_SECONDS)
            if self._process.poll() is not None:
                break
        if self._exit_status is None and self._process.poll() is not None:
            self._exit_status = self._process.returncode
            self._exited_at = self._clock()

    def _discard_output(self, wait: float) -> None:
        if self._master is None:
            time.sleep(wait)
            return
        import select

        try:
            readable, _, _ = select.select([self._master], [], [], wait)
            if readable:
                os.read(self._master, OUTPUT_CHUNK_BYTES)
        except (OSError, ValueError):
            time.sleep(wait)

    def _write_record(self) -> None:
        """Raises ``OSError``: an agent takes a holder over only by its
        record, so a holder without one would run unseen."""
        assert self._process is not None
        record = {
            "session_id": self._session_id,
            "holder_pid": os.getpid(),
            "child_pid": self._process.pid,
            "release": self._spec.get("release"),
            "started_at": self._started_wall,
        }
        fd = os.open(
            record_path(self._socket_path),
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            os.write(fd, json.dumps(record).encode("utf-8"))
        finally:
            os.close(fd)

    def _cleanup(self) -> None:
        if self._client is not None:
            self._client.conn.close()
            self._client = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        if self._master is not None:
            try:
                os.close(self._master)
            except OSError:
                pass
            self._master = None
        for path in (self._socket_path, record_path(self._socket_path)):
            try:
                os.unlink(path)
            except OSError:
                pass
        if self._wakeup_fds is not None:
            try:
                signal.set_wakeup_fd(-1)
            except ValueError:
                pass
            for fd in self._wakeup_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._wakeup_fds = None
        self._selector.close()

    def _log(self, event: str, **fields: object) -> None:
        """Append one life-cycle line. Never terminal content, the
        environment or a token."""
        if not self._log_path:
            return
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        extra = "".join(f" {key}={value}" for key, value in fields.items())
        line = f"{stamp} pty_holder.{event} session_id={self._session_id} pid={os.getpid()}{extra}\n"
        try:
            try:
                if os.path.getsize(self._log_path) > LOG_MAX_BYTES:
                    os.replace(self._log_path, f"{self._log_path}.1")
            except OSError:
                pass
            fd = os.open(self._log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass


def _load_spawn_module() -> Any:
    """The spawn code the in-process backend uses, loaded from the file beside
    this one: the holder runs as a script, outside the package."""
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pty_spawn.py")
    spec = importlib.util.spec_from_file_location("_mobaide_pty_spawn", path)
    if spec is None or spec.loader is None:
        raise ImportError(path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _daemonize() -> None:
    """Leave the agent's process group and session.

    Two forks around ``setsid``: the holder gets a session and a process group
    of its own, so a supervisor that ends the agent's group does not end it,
    and it is not a session leader, so it can never take the CLI's terminal as
    its own.
    """
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)
    # No umask change: the CLI inherits the holder's, which must be the
    # agent's, as for a session in the agent process. The holder's own files
    # are created with an explicit owner-only mode.
    os.chdir("/")


def _report(result: dict[str, Any]) -> bool:
    """Tell the waiting agent how the start went; False when it has gone."""
    try:
        os.write(1, json.dumps(result).encode("utf-8") + b"\n")
        return True
    except OSError:
        return False


def _detach_stdio() -> None:
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    os.close(devnull)


def main() -> int:
    try:
        spec = json.loads(sys.stdin.buffer.read())
    except ValueError:
        return 2
    # Before the holder exists: its selector does not survive a fork.
    _daemonize()
    try:
        holder = PtyHolder(spec)
    except (KeyError, TypeError, ValueError) as exc:
        _report({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    # The holder drops the command and the environment once the CLI runs;
    # this name must not keep them for the holder's whole life.
    del spec
    try:
        ready = holder.start()
    except Exception as exc:
        _report({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        holder.abort()
        return 1
    if not _report({"ok": True, **ready}):
        holder.abort()
        return 1
    _detach_stdio()
    holder.install_signal_handlers()
    return holder.run()


if __name__ == "__main__":
    sys.exit(main())
