"""The agent's side of the PTY holders (:mod:`.pty_holder`).

A holder keeps one terminal session's PTY and CLI outside the agent process.
This module starts a holder for a new session, speaks its socket protocol as a
:class:`~.pty_backend.PtyBackend`, and finds the holders that an earlier agent
process left running so the session manager can take their sessions over.

Used only when ``PERSIST_TERMINAL_SESSIONS`` is on; see
``docs/persistent-terminal-sessions.md``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import select
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import pty_holder as wire
from .hook_settings import remove_session_hooks
from .models import SessionConfig
from .pty_backend import PtyBackend, _terminal_env

logger = logging.getLogger(__name__)

HOLDER_SCRIPT = str(Path(__file__).with_name("pty_holder.py"))

# The holder protocol versions this agent can run a session on. A holder of
# any other version is ended with the frames that never change.
SUPPORTED_PROTOCOLS = frozenset({wire.PROTOCOL_VERSION})

SPAWN_TIMEOUT_SECONDS = 10.0
# Per holder, so one that does not answer cannot hold up the agent's start.
HELLO_TIMEOUT_SECONDS = 2.0
HISTORY_TIMEOUT_SECONDS = 10.0
SEND_TIMEOUT_SECONDS = 5.0
# Small frames the event loop sends itself (resize, metadata).
CONTROL_SEND_TIMEOUT_SECONDS = 1.0
# A holder ends its CLI with SIGTERM, a 2 s wait, then SIGKILL.
END_TIMEOUT_SECONDS = 6.0
INPUT_FRAME_BYTES = 32 * 1024
# Input sent to a holder but not yet written to the PTY (see INPUT_ACK).
INPUT_WINDOW_BYTES = 256 * 1024
# How long the reader thread keeps trying to reach a holder whose process
# still runs before it gives the session up, and its pauses between tries. A
# holder can stop for a while (a loaded computer, a debugger) and come back.
RECONNECT_WINDOW_SECONDS = 60.0
RECONNECT_FIRST_PAUSE_SECONDS = 0.5
RECONNECT_MAX_PAUSE_SECONDS = 5.0
EXIT_POLL_SECONDS = 0.05
_PROBE_WORKERS = 16
# An agent that still runs connects to its holder again, replacing the
# connection that tries to end the holder.
_END_ATTEMPTS = 5
# Beside a holder folder: held, with flock, by the one agent process that
# serves the folder.
_OWNER_LOCK_SUFFIX = ".lock"

# sizeof(sockaddr_un.sun_path), which must also hold the closing NUL.
_SUN_PATH_BYTES = 104 if sys.platform == "darwin" else 108
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SAMPLE_SESSION_ID = "0" * 12

# For the blocking holder jobs of the session layer (start, take-over, end,
# detach). All of them have time limits. The default executor is not used:
# every running session parks one of its threads in a PTY read, so with many
# quiet sessions these jobs would wait there for output that never comes.
HOLDER_POOL = ThreadPoolExecutor(max_workers=_PROBE_WORKERS, thread_name_prefix="pty-holder")
# For the reader of each held session, which waits there for output. Kept
# sessions are back before the agent start has finished: on the default
# executor, enough quiet ones would take every thread the rest of the start
# needs (the update check, the relay's name lookup), and no restart would
# clear that. Threads start on demand, one per held session.
HELD_READER_POOL = ThreadPoolExecutor(max_workers=256, thread_name_prefix="pty-holder-read")

_logged_fallbacks: set[str] = set()


def log_fallback_once(reason: str) -> None:
    """One ``session.held_fallback`` line per reason that holds for every
    session of this process."""
    if reason in _logged_fallbacks:
        return
    _logged_fallbacks.add(reason)
    logger.warning(
        "session.held_fallback reason=%s — terminal sessions of this kind "
        "end when the agent restarts",
        reason,
    )


def holder_namespace(prefix: Path, port: int) -> str:
    """Names the holders of one agent: a dev agent and an installed agent
    that share a state folder never take each other's sessions."""
    real = os.path.realpath(prefix)
    return hashlib.sha256(f"{real}:{port}".encode("utf-8")).hexdigest()[:12]


def holder_socket_dir(prefix: Path, namespace: str) -> Path:
    return Path(prefix) / "run" / f"pty-{namespace}"


def valid_session_id(session_id: str) -> bool:
    """Whether ``session_id`` can name a socket and a hook file."""
    return _SESSION_ID_RE.fullmatch(session_id) is not None


def socket_path_fits(path: Path) -> bool:
    return len(os.fsencode(str(path))) < _SUN_PATH_BYTES


def prepare_socket_dir(directory: Path) -> None:
    """Create the socket folder for this user only. Raises ``OSError`` when
    another user could control it."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = os.lstat(directory)
    if info.st_uid == os.getuid() and not os.path.islink(directory):
        os.chmod(directory, 0o700)
    wire.check_private_directory(str(directory))


def under_systemd_service() -> bool:
    """Whether this process runs in the cgroup of a systemd service.

    systemd ends every process of that cgroup when the unit stops, a holder
    included, so such an install needs holder units of its own.
    """
    if not sys.platform.startswith("linux") or not os.environ.get("INVOCATION_ID"):
        return False
    try:
        lines = Path("/proc/self/cgroup").read_text(encoding="utf-8").split()
    except OSError:
        return True
    return any(line.rsplit("/", 1)[-1].endswith(".service") for line in lines)


@dataclass(frozen=True)
class HolderRuntime:
    """Where this agent's holders live and what each one is told."""

    prefix: Path
    namespace: str
    socket_dir: Path
    log_path: Path
    orphan_seconds: float
    release: str | None
    agent_version: str

    def socket_path(self, session_id: str) -> Path:
        if not valid_session_id(session_id):
            raise ValueError("session id cannot name a socket")
        return self.socket_dir / f"{session_id}{wire.SOCKET_SUFFIX}"


@dataclass(frozen=True)
class HolderHello:
    protocol: int
    namespace: str | None
    session_id: str
    child_pid: int | None
    holder_pid: int | None
    ring_start: int
    ring_end: int
    exit_status: int | None
    meta: dict[str, Any]

    @classmethod
    def parse(cls, raw: object) -> HolderHello:
        if not isinstance(raw, dict):
            raise ValueError("HELLO is not an object")
        protocol = raw.get("protocol")
        if not isinstance(protocol, int):
            raise ValueError("HELLO has no protocol version")
        meta = raw.get("meta")
        child_pid = raw.get("child_pid")
        holder_pid = raw.get("holder_pid")
        exit_status = raw.get("exit_status")
        return cls(
            protocol=protocol,
            namespace=raw.get("namespace") if isinstance(raw.get("namespace"), str) else None,
            session_id=str(raw.get("session_id") or ""),
            child_pid=child_pid if isinstance(child_pid, int) else None,
            holder_pid=holder_pid if isinstance(holder_pid, int) else None,
            ring_start=_as_offset(raw.get("ring_start")),
            ring_end=_as_offset(raw.get("ring_end")),
            exit_status=exit_status if isinstance(exit_status, int) else None,
            meta=meta if isinstance(meta, dict) else {},
        )


def _as_offset(value: object) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _wait(sock: socket.socket, event: int, timeout: float | None) -> bool:
    """Wait for ``sock`` to be readable or writable; ``None`` waits with no
    limit. ``poll``, not ``select``: the agent can hold more than 1024 open
    files."""
    poller = select.poll()
    poller.register(sock.fileno(), event)
    return bool(poller.poll(None if timeout is None else max(timeout, 0.0) * 1000))


class SendBusy(TimeoutError):
    """Another sender held the connection for the whole time limit. Nothing
    of this frame went out, so the connection is still whole."""


class HolderLink:
    """One connection to a holder. Receiving blocks; sending never blocks
    longer than its timeout, also when the holder has stopped reading.

    The socket is non-blocking and every wait is a ``poll``: on a blocking
    Unix socket, macOS ignores ``MSG_DONTWAIT`` for a send, so a holder that
    stopped reading would hold a sender (the event loop, for a resize) for
    good.
    """

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._decoder = wire.FrameDecoder()
        self._tx_lock = threading.Lock()
        # Frames that arrived in one read with the HELLO.
        self._early: list[tuple[int, bytes]] = []

    @classmethod
    def connect(cls, path: str, timeout: float) -> HolderLink:
        """Connect without reading the HELLO. Raises ``OSError``."""
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            sock.connect(path)
            sock.setblocking(False)
        except BaseException:
            sock.close()
            raise
        return cls(sock)

    @classmethod
    def open(cls, path: str, timeout: float) -> tuple[HolderLink, HolderHello]:
        """Connect and read the HELLO. Raises ``OSError`` or ``ValueError``."""
        link = cls.connect(path, timeout)
        sock = link._sock
        try:
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not _wait(sock, select.POLLIN, remaining):
                    raise TimeoutError("the holder sent no HELLO")
                frames = link.recv_frames(block=True)
                if frames is None:
                    raise ConnectionError("the holder closed the connection")
                at = next(
                    (i for i, (kind, _) in enumerate(frames) if kind == wire.FRAME_HELLO), None
                )
                if at is not None:
                    parsed = HolderHello.parse(json.loads(frames[at][1]))
                    link._early = frames[at + 1:]
                    break
        except BaseException:
            sock.close()
            raise
        return link, parsed

    def recv_frames(self, *, block: bool) -> list[tuple[int, bytes]] | None:
        """The frames that arrived; ``None`` when the connection ended."""
        if self._early:
            early, self._early = self._early, []
            return early
        try:
            if not _wait(self._sock, select.POLLIN, None if block else 0):
                return []
            data = self._sock.recv(wire.OUTPUT_CHUNK_BYTES + 64)
        except (BlockingIOError, InterruptedError):
            return []
        except (OSError, ValueError):
            return None
        if not data:
            return None
        try:
            return self._decoder.feed(data)
        except ValueError:
            return None

    def wait_readable(self, timeout: float) -> bool:
        try:
            return _wait(self._sock, select.POLLIN, timeout)
        except (OSError, ValueError):
            return True

    def send(self, kind: int, payload: bytes = b"", timeout: float = SEND_TIMEOUT_SECONDS) -> None:
        """Raises ``OSError`` when the frame did not go out whole; the
        connection is then unusable."""
        data = memoryview(wire.encode_frame(kind, payload))
        deadline = time.monotonic() + timeout
        if not self._tx_lock.acquire(timeout=max(timeout, 0.0)):
            raise SendBusy("another send to the holder does not finish")
        try:
            while data:
                try:
                    sent = self._sock.send(data)
                except (BlockingIOError, InterruptedError):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not _wait(self._sock, select.POLLOUT, remaining):
                        raise TimeoutError("the holder does not read") from None
                    continue
                except ValueError as exc:
                    raise OSError("the connection is closed") from exc
                data = data[sent:]
        finally:
            self._tx_lock.release()

    def wait_closed(self, timeout: float) -> bool:
        """Whether the holder closed the connection, which it does when it exits."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                if not _wait(self._sock, select.POLLIN, remaining):
                    return False
            except (OSError, ValueError):
                return True
            if self.recv_frames(block=True) is None:
                return True

    def interrupt(self) -> None:
        """Wake a thread that waits in ``recv`` on this connection."""
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def remove_holder_files(socket_path: Path) -> None:
    for path in (str(socket_path), wire.record_path(str(socket_path))):
        try:
            os.unlink(path)
        except OSError:
            pass


def end_holder(socket_path: Path, timeout: float = END_TIMEOUT_SECONDS) -> bool:
    """End the CLI of the holder at ``socket_path``, and the holder.

    Sends the one frame no holder version changes, and does not wait for the
    HELLO first: an agent that still runs takes the holder's one connection
    back at once, and the holder reads what the replaced connection already
    sent. Returns whether a running holder was ended; the files of one that
    is gone, or that does not answer, are removed, which also makes a holder
    that still runs exit.
    """
    asked = False
    for _ in range(_END_ATTEMPTS):
        try:
            link = HolderLink.connect(str(socket_path), HELLO_TIMEOUT_SECONDS)
        except (ConnectionRefusedError, FileNotFoundError):
            # Nothing listens: it ended after the frame, or the file was a
            # leftover from the start.
            remove_holder_files(socket_path)
            return asked
        except OSError:
            break
        try:
            link.send(wire.FRAME_SHUTDOWN, timeout=CONTROL_SEND_TIMEOUT_SECONDS)
            asked = True
            if not link.wait_closed(timeout):
                break
        except OSError:
            pass
        finally:
            link.close()
    remove_holder_files(socket_path)
    return False


def holder_sockets(socket_dir: Path) -> list[Path]:
    """The sockets in ``socket_dir``; none when another user could have put
    them there."""
    try:
        wire.check_private_directory(str(socket_dir))
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("session.holder_dir_refused dir=%s error=%s", socket_dir, exc)
        return []
    return sorted(socket_dir.glob(f"*{wire.SOCKET_SUFFIX}"))


def holder_session_ids(socket_dir: Path) -> frozenset[str]:
    """The session ids that have a holder socket in ``socket_dir``."""
    return frozenset(
        path.name[: -len(wire.SOCKET_SUFFIX)] for path in holder_sockets(socket_dir)
    )


def _end_holders(paths: list[Path], timeout: float) -> int:
    if not paths:
        return 0
    with ThreadPoolExecutor(max_workers=min(_PROBE_WORKERS, len(paths))) as pool:
        return sum(pool.map(lambda path: end_holder(path, timeout), paths))


def end_all_holders(socket_dir: Path, timeout: float = END_TIMEOUT_SECONDS) -> int:
    """End every holder in ``socket_dir``. Returns how many were running."""
    return _end_holders(holder_sockets(socket_dir), timeout)


def _holder_process_runs(socket_path: Path) -> bool:
    """Whether the holder that made ``socket_path`` still runs, by the pid in
    its record. A holder under load can refuse a connection (its accept queue
    is full) or miss a time limit without being gone."""
    try:
        record = json.loads(Path(wire.record_path(str(socket_path))).read_text("utf-8"))
        pid = record["holder_pid"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False
    if not isinstance(pid, int) or not 0 < pid < 2**31:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _started_by_installed_release(socket_path: Path) -> bool | None:
    """Whether an installed release started the holder (a source run names
    no release in the record); ``None`` when the record cannot be read."""
    try:
        record = json.loads(Path(wire.record_path(str(socket_path))).read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    return bool(record.get("release"))


def _own_holder_sockets(socket_dir: Path, installed: bool) -> list[Path]:
    """The holders that the same kind of agent started: an installed release,
    or a source run.

    On macOS a source run shares the state folder and the default port, and
    so the holder folder, with the installed agent. The two have different
    pairings, so neither may take over or end the other's sessions.
    """
    return [
        path
        for path in holder_sockets(socket_dir)
        if _started_by_installed_release(path) is installed
    ]


def claim_holder_dir(socket_dir: Path) -> int | None:
    """Become the one agent process that serves ``socket_dir``.

    Returns a file descriptor to keep open for as long as the claim must
    hold, or ``None`` when another running process has it. A second agent
    started by mistake with the same state folder and port fails later, when
    it binds its port; until then it must neither take over nor end the
    sessions of the agent that runs. The kernel drops the lock when the
    owner exits, however it exits.
    """
    import fcntl

    fd = os.open(
        socket_dir.with_name(socket_dir.name + _OWNER_LOCK_SUFFIX),
        os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def end_leftover_holders(prefix: Path, port: int) -> int:
    """End the holders of an agent that no longer keeps sessions (the setting
    was turned off): nothing would show their sessions any more.

    Only holders that the same kind of agent started: a source run shares the
    state folder and the default port of an installed agent on macOS, and
    must not end the sessions an installed agent left for its next start (nor
    the other way round).
    """
    socket_dir = holder_socket_dir(prefix, holder_namespace(prefix, port))
    paths = _own_holder_sockets(socket_dir, running_release(prefix) is not None)
    if not paths:
        return 0
    try:
        claim = claim_holder_dir(socket_dir)
    except OSError:
        return 0
    if claim is None:
        # They belong to an agent that runs right now.
        return 0
    try:
        ended = _end_holders(paths, END_TIMEOUT_SECONDS)
    finally:
        os.close(claim)
    if ended:
        logger.warning("session.leftover_holders_ended count=%d dir=%s", ended, socket_dir)
    return ended


@dataclass
class HolderProbe:
    """What one socket in the holder folder answered at agent start."""

    path: Path
    link: HolderLink | None = None
    hello: HolderHello | None = None
    # ``stale``: nothing listens. ``no_hello``: no valid HELLO in time.
    error: str | None = None


def _probe(path: Path) -> HolderProbe:
    try:
        link, hello = HolderLink.open(str(path), HELLO_TIMEOUT_SECONDS)
    except (ConnectionRefusedError, FileNotFoundError):
        # A holder that runs but refuses is busy, not gone: leave its files.
        return HolderProbe(path, error="no_hello" if _holder_process_runs(path) else "stale")
    except Exception:  # whatever a holder sends must not stop the agent's start
        return HolderProbe(path, error="no_hello")
    return HolderProbe(path, link=link, hello=hello)


class HolderSpawnError(RuntimeError):
    pass


class HeldPtyBackend:
    """A ``PtyBackend`` whose PTY lives in a holder process.

    A holder that cannot be started is replaced by the in-process backend of
    ``fallback_factory``, so creating a session never fails because of the
    holder; :attr:`held` then reads False.
    """

    def __init__(
        self,
        runtime: HolderRuntime,
        session_id: str,
        fallback_factory: Callable[[], PtyBackend],
        *,
        link: HolderLink | None = None,
        hello: HolderHello | None = None,
    ) -> None:
        self._runtime = runtime
        self._session_id = session_id
        self._fallback_factory = fallback_factory
        self._inner: PtyBackend | None = None
        self._link = link
        self._child_pid = hello.child_pid if hello is not None else None
        self._meta: dict[str, Any] = dict(hello.meta) if hello is not None else {}
        # Output before this offset was produced before this agent attached.
        self._history_start = hello.ring_start if hello is not None else 0
        self._history_end = hello.ring_end if hello is not None else 0
        self._history: bytearray | None = None
        self._next_offset = 0
        self._chunks: deque[memoryview] = deque()
        # Held by the one thread that reads the socket.
        self._rx_lock = threading.Lock()
        self._exit_status: int | None = None
        self._lost = False
        self._closed = False
        # Set by close() and detach(): ends the reader thread's wait between
        # two tries to reach the holder.
        self._closing = threading.Event()
        # Input bytes sent on this connection, and how many of them the
        # holder has written to the PTY. The holder counts per connection.
        self._input_cond = threading.Condition()
        self._input_sent = 0
        self._input_acked = 0
        self._connection_number = 0

    @property
    def held(self) -> bool:
        return self._inner is None

    def spawn(
        self,
        cmd: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
    ) -> None:
        try:
            self._start_holder(cmd, cwd, env, rows, cols)
        except Exception as exc:
            logger.warning(
                "session.held_fallback reason=spawn_failed session_id=%s error=%s: %s",
                self._session_id, type(exc).__name__, exc,
            )
            self._discard_holder()
            self._inner = self._fallback_factory()
            self._inner.spawn(cmd, cwd, env, rows, cols)

    def _start_holder(
        self,
        cmd: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
    ) -> None:
        runtime = self._runtime
        path = runtime.socket_path(self._session_id)
        if not socket_path_fits(path):
            raise HolderSpawnError("socket path too long")
        prepare_socket_dir(runtime.socket_dir)
        spec = {
            "session_id": self._session_id,
            "namespace": runtime.namespace,
            "socket_path": str(path),
            "argv": list(cmd),
            # The holder runs in "/": a session with no folder of its own
            # starts where the agent runs, as a session in the agent does.
            "cwd": cwd if cwd is not None else _agent_cwd(),
            "env": _terminal_env(env),
            "rows": rows,
            "cols": cols,
            "ring_bytes": int(self._meta.get("ring_buffer_bytes") or 4 * 1024 * 1024),
            "orphan_seconds": runtime.orphan_seconds,
            "prefix": str(runtime.prefix),
            "log_path": str(runtime.log_path),
            "release": runtime.release,
            "agent_version": runtime.agent_version,
            "spawn_deadline": time.time() + SPAWN_TIMEOUT_SECONDS,
            "meta": self._meta,
        }
        # The command, its environment and the hook token go through the
        # pipe only: an argv is readable by every local user.
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", HOLDER_SCRIPT, self._session_id],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.environ.get("PATH", os.defpath)},
            cwd="/",
            close_fds=True,
        )
        try:
            out, _ = process.communicate(
                json.dumps(spec).encode("utf-8"), timeout=SPAWN_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
            raise HolderSpawnError("the holder did not start in time") from None
        finally:
            for pipe in (process.stdin, process.stdout):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        try:
            ready = json.loads(out.split(b"\n", 1)[0])
        except ValueError:
            raise HolderSpawnError("the holder exited before it was ready") from None
        if not isinstance(ready, dict) or not ready.get("ok"):
            error = ready.get("error") if isinstance(ready, dict) else None
            raise HolderSpawnError(str(error or "the holder could not start"))
        link, hello = HolderLink.open(str(path), HELLO_TIMEOUT_SECONDS)
        self._link = link
        self._check_hello(hello)
        link.send(wire.FRAME_ATTACH, wire.OFFSET.pack(0))
        self._child_pid = hello.child_pid
        logger.info(
            "Held PTY spawned pid=%s holder_pid=%s session_id=%s",
            hello.child_pid, ready.get("holder_pid"), self._session_id,
        )

    def _check_hello(self, hello: HolderHello) -> None:
        if hello.protocol not in SUPPORTED_PROTOCOLS:
            raise HolderSpawnError(f"holder protocol {hello.protocol}")
        if hello.namespace != self._runtime.namespace or hello.session_id != self._session_id:
            raise HolderSpawnError("the socket belongs to another session")

    def _discard_holder(self) -> None:
        """End a holder whose start failed half-way, so that its CLI cannot
        run beside the one the fallback starts."""
        link, self._link = self._link, None
        if link is not None:
            link.close()
        try:
            end_holder(self._runtime.socket_path(self._session_id))
        except (OSError, ValueError):
            pass

    def read_history(self, timeout: float = HISTORY_TIMEOUT_SECONDS) -> bytes:
        """Take-over only: start the output stream at the oldest byte the
        holder kept, and return the part produced before this agent attached.
        The rest arrives through :meth:`read`."""
        link = self._link
        if link is None:
            raise RuntimeError("no holder connection")
        self._next_offset = self._history_start
        self._history = bytearray()
        link.send(wire.FRAME_ATTACH, wire.OFFSET.pack(self._history_start))
        deadline = time.monotonic() + timeout
        try:
            with self._rx_lock:
                while self._next_offset < self._history_end and not self._ended():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not link.wait_readable(remaining):
                        raise TimeoutError("the holder did not send its history")
                    self._pump(block=True)
            return bytes(self._history)
        finally:
            self._history = None

    def read(self, size: int = 4096) -> bytes:
        if self._inner is not None:
            return self._inner.read(size)
        while True:
            chunk = self._take(size)
            if chunk:
                return chunk
            if self._ended():
                # Once more: the last output and the EXIT can arrive
                # together, between the two checks above.
                return self._take(size)
            with self._rx_lock:
                if not self._chunks and not self._ended():
                    self._pump(block=True)

    def _take(self, size: int) -> bytes:
        try:
            chunk = self._chunks.popleft()
        except IndexError:
            return b""
        if len(chunk) > size:
            self._chunks.appendleft(chunk[size:])
            chunk = chunk[:size]
        return bytes(chunk)

    def _ended(self) -> bool:
        return (
            self._exit_status is not None or self._lost or self._closed or self._link is None
        )

    def _pump(self, *, block: bool) -> None:
        """Read what the holder sent. The caller holds ``_rx_lock``."""
        link = self._link
        if link is None:
            return
        frames = link.recv_frames(block=block)
        if frames is None:
            # A new connection can take seconds, so only the reader thread
            # makes one. The end of the old one stays readable for it.
            if block:
                self._on_disconnect()
            return
        for kind, payload in frames:
            self._on_frame(kind, payload)

    def _pump_if_idle(self) -> None:
        """Read pending frames unless the reader thread is already waiting
        for them: it then sees an EXIT itself."""
        if self._ended() or not self._rx_lock.acquire(blocking=False):
            return
        try:
            if not self._ended():
                self._pump(block=False)
        finally:
            self._rx_lock.release()

    def _on_frame(self, kind: int, payload: bytes) -> None:
        if kind == wire.FRAME_OUTPUT:
            (offset,) = wire.OFFSET.unpack_from(payload)
            data = memoryview(payload)[wire.OFFSET.size:]
            end = offset + len(data)
            if end <= self._next_offset:
                return
            if offset < self._next_offset:
                # Sent again after a reconnect.
                data = data[self._next_offset - offset:]
                offset = self._next_offset
            elif offset > self._next_offset:
                # The holder waits for an agent that reads; this agent
                # stopped reading for a while, and the ring went past it.
                # At a take-over that is normal: the ring moved on between
                # the HELLO and the ATTACH.
                logger.log(
                    logging.DEBUG if self._history is not None else logging.WARNING,
                    "session.holder_output_gap session_id=%s bytes=%d",
                    self._session_id, offset - self._next_offset,
                )
            self._next_offset = end
            if self._history is not None and offset < self._history_end:
                cut = min(len(data), self._history_end - offset)
                self._history += data[:cut]
                data = data[cut:]
            if len(data):
                self._chunks.append(data)
        elif kind == wire.FRAME_EXIT:
            try:
                status = json.loads(payload).get("status")
            except (ValueError, AttributeError):
                status = None
            self._exit_status = status if isinstance(status, int) else -1
            # The status is collected: the holder has nothing left to keep.
            self._send(wire.FRAME_SHUTDOWN, timeout=CONTROL_SEND_TIMEOUT_SECONDS)
        elif kind == wire.FRAME_INPUT_ACK:
            received, pending = wire.INPUT_ACK.unpack(payload)
            with self._input_cond:
                self._input_acked = max(self._input_acked, received - pending)
                self._input_cond.notify_all()

    def _on_disconnect(self) -> None:
        """The connection ended with no EXIT. Runs in the reader thread.

        Another connection replaced this one, or the holder is gone, or it
        stopped for a while. A holder whose process still runs is tried again
        for ``RECONNECT_WINDOW_SECONDS``: a slow computer must not end a
        session.
        """
        if self._closed or self._exit_status is not None:
            return
        path = self._runtime.socket_path(self._session_id)
        deadline = time.monotonic() + RECONNECT_WINDOW_SECONDS
        pause = RECONNECT_FIRST_PAUSE_SECONDS
        while not self._closed:
            try:
                self._reconnect()
                return
            except (OSError, ValueError, HolderSpawnError) as exc:
                logger.warning(
                    "session.holder_reconnect_failed session_id=%s error=%s: %s",
                    self._session_id, type(exc).__name__, exc,
                )
                if isinstance(exc, (FileNotFoundError, HolderSpawnError)):
                    break
                if not _holder_process_runs(path) or time.monotonic() >= deadline:
                    break
            self._closing.wait(pause)
            pause = min(pause * 2, RECONNECT_MAX_PAUSE_SECONDS)
        if self._closed:
            return
        self._lost = True
        logger.warning("session.holder_lost session_id=%s", self._session_id)
        # The session now shows as ended. If its holder still runs, the CLI
        # must not run on unseen and come back at the next agent start: a
        # holder whose socket file is gone ends its CLI and exits.
        try:
            remove_holder_files(self._runtime.socket_path(self._session_id))
        except ValueError:
            pass

    def _reconnect(self) -> None:
        """Another connection replaced this one. Offsets make the stream go on
        with no gap and no repeat."""
        link, hello = HolderLink.open(
            str(self._runtime.socket_path(self._session_id)), HELLO_TIMEOUT_SECONDS
        )
        try:
            self._check_hello(hello)
            if self._closed:
                # close() or detach() ran meanwhile: they own what happens to
                # the holder now.
                raise ConnectionAbortedError("the session is closing")
            link.send(wire.FRAME_ATTACH, wire.OFFSET.pack(self._next_offset))
        except BaseException:
            link.close()
            raise
        old, self._link = self._link, link
        if old is not None:
            old.close()
        with self._input_cond:
            self._connection_number += 1
            self._input_sent = self._input_acked = 0
            self._input_cond.notify_all()
        logger.info("session.holder_reconnected session_id=%s", self._session_id)

    def _send(
        self, kind: int, payload: bytes = b"", timeout: float = SEND_TIMEOUT_SECONDS
    ) -> bool:
        link = self._link
        if link is None or self._lost:
            return False
        try:
            link.send(kind, payload, timeout)
            return True
        except SendBusy:
            # The frame is dropped, the connection stays.
            logger.warning(
                "session.holder_send_busy session_id=%s frame=%d", self._session_id, kind,
            )
            return False
        except OSError as exc:
            if not self._closed and self._exit_status is None:
                logger.warning(
                    "session.holder_send_failed session_id=%s frame=%d error=%s: %s",
                    self._session_id, kind, type(exc).__name__, exc,
                )
            # A frame may be half sent: the reader thread starts a new
            # connection, or gives the session up.
            link.interrupt()
            return False

    def write(self, data: bytes) -> None:
        if self._inner is not None:
            self._inner.write(data)
            return
        # Like a write to a PTY, this returns when the bytes are in the PTY:
        # callers time what they send next by it (a submit sends its Enter
        # after a pause). It gives up when the CLI takes no input at all.
        view = memoryview(data)
        for start in range(0, len(view), INPUT_FRAME_BYTES):
            chunk = bytes(view[start:start + INPUT_FRAME_BYTES])
            if not self._await_input_room(INPUT_WINDOW_BYTES - len(chunk)):
                if not self._ended():
                    logger.warning(
                        "pty.write_short session_id=%s bytes_written=%d expected=%d",
                        self._session_id, start, len(view),
                    )
                return
            with self._input_cond:
                connection = self._connection_number
                self._input_sent += len(chunk)
            if not self._send(wire.FRAME_INPUT, chunk):
                with self._input_cond:
                    if self._connection_number == connection:
                        self._input_sent = max(self._input_sent - len(chunk), 0)
                return
        if not self._await_input_room(0) and not self._ended():
            # Not the end of the session: a holder can stop for a while.
            logger.warning(
                "session.holder_input_pending session_id=%s — the holder did not "
                "confirm the last input", self._session_id,
            )

    def _await_input_room(self, limit: int) -> bool:
        """Wait until at most ``limit`` sent bytes are not yet in the PTY.
        False when the session ended, or when the holder wrote nothing for
        ``SEND_TIMEOUT_SECONDS``."""
        seen = self._input_acked
        deadline = time.monotonic() + SEND_TIMEOUT_SECONDS
        while True:
            # The reader thread delivers the acks; with none waiting for
            # frames right now, read them here.
            self._pump_if_idle()
            with self._input_cond:
                if self._input_sent - self._input_acked <= limit:
                    return True
                if self._ended():
                    return False
                now = time.monotonic()
                if self._input_acked != seen:
                    seen = self._input_acked
                    deadline = now + SEND_TIMEOUT_SECONDS
                if now >= deadline:
                    return False
                self._input_cond.wait(min(deadline - now, EXIT_POLL_SECONDS))

    def resize(self, rows: int, cols: int) -> None:
        if self._inner is not None:
            self._inner.resize(rows, cols)
            return
        self._send(
            wire.FRAME_RESIZE,
            wire.WINSIZE.pack(min(max(rows, 0), 0xFFFF), min(max(cols, 0), 0xFFFF)),
            timeout=CONTROL_SEND_TIMEOUT_SECONDS,
        )

    def set_meta(self, meta: dict[str, Any]) -> None:
        """Store what a later agent process needs to show this session again.
        Before :meth:`spawn` it only records the first value."""
        self._meta = meta
        if self._inner is not None or self._link is None:
            return
        payload = json.dumps(meta).encode("utf-8")
        if len(payload) > wire.MAX_FRAME_BYTES // 2:
            logger.warning("session.holder_meta_too_large session_id=%s", self._session_id)
            return
        self._send(wire.FRAME_META_SET, payload, timeout=CONTROL_SEND_TIMEOUT_SECONDS)

    def is_alive(self) -> bool:
        if self._inner is not None:
            return self._inner.is_alive()
        self._pump_if_idle()
        return not self._ended()

    def get_pid(self) -> int | None:
        if self._inner is not None:
            return self._inner.get_pid()
        return self._child_pid

    def wait_exit(self, timeout: float) -> int | None:
        if self._inner is not None:
            return self._inner.wait_exit(timeout)
        deadline = time.monotonic() + timeout
        while True:
            self._pump_if_idle()
            if self._exit_status is not None or self._ended():
                return self._exit_status
            if time.monotonic() >= deadline:
                return None
            time.sleep(EXIT_POLL_SECONDS)

    def terminate(self, force: bool = False) -> None:
        if self._inner is not None:
            self._inner.terminate(force)
            return
        self._send(
            wire.FRAME_SIGNAL,
            wire.SIGNAL_KILL if force else wire.SIGNAL_TERM,
            timeout=CONTROL_SEND_TIMEOUT_SECONDS,
        )

    def close(self) -> None:
        """End the session for good: the CLI, then the holder."""
        if self._inner is not None:
            self._inner.close()
            return
        if self._closed:
            return
        self._closed = True
        self._closing.set()
        link = self._link
        if link is None:
            return
        try:
            link.send(wire.FRAME_SHUTDOWN, timeout=CONTROL_SEND_TIMEOUT_SECONDS)
        except OSError:
            # This connection is dead. The holder may still run (it stopped
            # for a while): end it through a new connection, or take its
            # socket file away so that it ends its CLI itself.
            try:
                end_holder(self._runtime.socket_path(self._session_id))
            except (OSError, ValueError):
                pass
        if self._rx_lock.acquire(timeout=0.5):
            try:
                link.wait_closed(END_TIMEOUT_SECONDS)
            finally:
                self._rx_lock.release()
        self._release_link(link)

    def detach(self) -> None:
        """Leave the CLI running in its holder: this agent process is ending."""
        if self._inner is not None or self._closed:
            return
        self._closed = True
        self._closing.set()
        link = self._link
        if link is not None:
            self._release_link(link)

    def _release_link(self, link: HolderLink) -> None:
        link.interrupt()
        # Let a reader that waits in recv leave before the file is closed.
        if self._rx_lock.acquire(timeout=1.0):
            self._rx_lock.release()
        link.close()


@dataclass
class HeldSessions:
    """What the session manager needs to keep terminal sessions in holders."""

    runtime: HolderRuntime
    fallback_factory: Callable[[], PtyBackend]
    # The hook token of this agent process; a session keeps the one it was
    # started with for its whole life.
    hook_token: str | None = None
    hook_port: int | None = None
    hooks_dir: Path | None = None
    # The lock that makes this process the one agent serving the holder
    # folder, and why it is missing when :meth:`claim` failed.
    _claim_fd: int | None = None
    _claim_refusal: str | None = None

    def claim(self) -> bool:
        """Whether this process is the one agent that serves the holder
        folder (see :func:`claim_holder_dir`). Asked once; the answer then
        stands until :meth:`release` or the end of the process."""
        if self._claim_fd is None and self._claim_refusal is None:
            try:
                prepare_socket_dir(self.runtime.socket_dir)
                self._claim_fd = claim_holder_dir(self.runtime.socket_dir)
            except OSError as exc:
                logger.warning(
                    "session.holder_dir_unusable dir=%s error=%s", self.runtime.socket_dir, exc,
                )
                self._claim_refusal = "socket_dir_unusable"
            else:
                if self._claim_fd is None:
                    self._claim_refusal = "another_agent_runs"
        return self._claim_fd is not None

    def release(self) -> None:
        """Give the holder folder up: this agent process has let its
        sessions go and is ending."""
        fd, self._claim_fd = self._claim_fd, None
        self._claim_refusal = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def backend_for(self, config: SessionConfig) -> HeldPtyBackend | None:
        """The backend of a new session, or ``None`` for one that stays in
        the agent process."""
        if not self.claim():
            log_fallback_once(self._claim_refusal or "socket_dir_unusable")
            return None
        if config.exits_when_done:
            log_fallback_once("exits_when_done")
            return None
        if not socket_path_fits(self.runtime.socket_dir / f"{config.session_id}{wire.SOCKET_SUFFIX}"):
            log_fallback_once("socket_path_too_long")
            return None
        return HeldPtyBackend(self.runtime, config.session_id, self.fallback_factory)

    def adopted_backend(self, probe: HolderProbe) -> HeldPtyBackend:
        assert probe.link is not None and probe.hello is not None
        return HeldPtyBackend(
            self.runtime,
            probe.hello.session_id,
            self.fallback_factory,
            link=probe.link,
            hello=probe.hello,
        )

    def _own_sockets(self) -> list[Path]:
        return _own_holder_sockets(self.runtime.socket_dir, self.runtime.release is not None)

    def _remove_abandoned_sockets(self) -> None:
        """Remove the socket files that have no readable record and that
        nothing listens on: a holder that was killed can leave them, and
        without a record they belong to no kind of agent."""
        for path in holder_sockets(self.runtime.socket_dir):
            if _started_by_installed_release(path) is not None:
                continue
            try:
                HolderLink.connect(str(path), CONTROL_SEND_TIMEOUT_SECONDS).close()
            except (ConnectionRefusedError, FileNotFoundError):
                remove_holder_files(path)
            except OSError:
                pass

    def probe(self) -> list[HolderProbe]:
        """Ask every holder of this agent for its HELLO, all at once. Blocking.

        Holders that the other kind of agent started (see
        :func:`_own_holder_sockets`) are left alone.
        """
        self._remove_abandoned_sockets()
        paths = self._own_sockets()
        others = len(holder_sockets(self.runtime.socket_dir)) - len(paths)
        if others:
            logger.info("session.adopt_skipped reason=other_kind_of_agent count=%d", others)
        if not paths:
            return []
        with ThreadPoolExecutor(max_workers=min(_PROBE_WORKERS, len(paths))) as pool:
            return list(pool.map(_probe, paths))

    def end_own(self) -> int:
        """End the holders that this kind of agent started. Blocking."""
        return _end_holders(self._own_sockets(), END_TIMEOUT_SECONDS)

    def end(self, probe: HolderProbe) -> None:
        """End one holder found at start, and its CLI. Blocking."""
        if probe.link is not None:
            probe.link.close()
            probe.link = None
        end_holder(probe.path)

    def end_all(self) -> int:
        return end_all_holders(self.runtime.socket_dir)

    def discard_hooks(self, session_id: str) -> None:
        if self.hook_port is not None:
            remove_session_hooks(session_id, self.hook_port, hooks_dir=self.hooks_dir)


def _agent_cwd() -> str | None:
    try:
        return os.getcwd()
    except OSError:
        return None


def running_release(prefix: Path) -> str | None:
    """The release folder this interpreter runs from, when it is an installed one."""
    try:
        relative = Path(sys.prefix).resolve().relative_to((prefix / "releases").resolve())
    except (OSError, ValueError):
        return None
    return relative.parts[0] if relative.parts else None


def build_held_sessions(
    *,
    enabled: bool,
    prefix: Path,
    port: int,
    test_mode: bool,
    test_opt_in: bool,
    orphan_hours: float,
    agent_version: str,
    fallback_factory: Callable[[], PtyBackend],
    hook_token: str | None = None,
    hooks_dir: Path | None = None,
) -> HeldSessions | None:
    """The holder set-up of this agent, or ``None`` when its terminal sessions
    stay in the agent process: the setting is off, or holders cannot outlive
    the agent here (one ``session.held_fallback`` line says why)."""
    if not enabled:
        return None
    namespace = holder_namespace(prefix, port)
    socket_dir = holder_socket_dir(prefix, namespace)
    reason: str | None = None
    if sys.platform == "win32":
        reason = "windows"
    elif test_mode and not test_opt_in:
        reason = "test_mode"
    elif under_systemd_service():
        reason = "systemd_units_missing"
    elif not socket_path_fits(socket_dir / f"{_SAMPLE_SESSION_ID}{wire.SOCKET_SUFFIX}"):
        reason = "socket_path_too_long"
    else:
        try:
            prepare_socket_dir(socket_dir)
        except OSError as exc:
            logger.warning("session.holder_dir_unusable dir=%s error=%s", socket_dir, exc)
            reason = "socket_dir_unusable"
    if reason is not None:
        log_fallback_once(reason)
        return None
    runtime = HolderRuntime(
        prefix=prefix,
        namespace=namespace,
        socket_dir=socket_dir,
        log_path=prefix / "logs" / "pty-holder.log",
        orphan_seconds=max(orphan_hours, 0.0) * 3600.0,
        release=running_release(prefix),
        agent_version=agent_version,
    )
    try:
        runtime.log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return HeldSessions(
        runtime=runtime,
        fallback_factory=fallback_factory,
        hook_token=hook_token,
        hook_port=port,
        hooks_dir=hooks_dir,
    )
