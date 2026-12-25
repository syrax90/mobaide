from __future__ import annotations

import contextlib
import errno
import logging
import ntpath
import os
import queue
import shutil
import subprocess
import sys
from typing import Protocol

logger = logging.getLogger(__name__)

# _POSIX_VDISABLE: a tty special character set to this is turned off (NUL on
# Linux, 0xFF on macOS).
_DISABLED_TTY_CHARS = (b"\x00", b"\xff")

_CMD_NAMES = frozenset({"cmd", "cmd.exe"})


def _terminal_env(env: dict[str, str] | None) -> dict[str, str]:
    """Build the spawn environment with TERM set for TUI rendering.

    COLUMNS/LINES are deliberately stripped — including values inherited from
    the agent's own environment or supplied by the caller: ncurses (and
    readline) prefer them over the live TIOCGWINSZ size, so any static value
    pins every TUI at the spawn dimensions and later client resizes are
    ignored. The PTY winsize — set before spawn and updated via ``resize()`` —
    is the single size authority."""
    spawn_env = os.environ.copy()
    if env:
        spawn_env.update(env)
    spawn_env.pop("COLUMNS", None)
    spawn_env.pop("LINES", None)
    spawn_env["PYTHONIOENCODING"] = "utf-8"
    spawn_env.setdefault("TERM", "xterm-256color")
    return spawn_env


class PtyBackend(Protocol):
    """Cross-platform PTY backend protocol. All I/O is in raw bytes."""

    def spawn(
        self,
        cmd: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
    ) -> None: ...

    def read(self, size: int = 4096) -> bytes: ...

    def write(self, data: bytes) -> None: ...

    def resize(self, rows: int, cols: int) -> None: ...

    def is_alive(self) -> bool: ...

    def get_pid(self) -> int | None: ...

    def wait_exit(self, timeout: float) -> int | None:
        """The exit code once the process has ended, or None if it is still
        running after ``timeout`` seconds."""
        ...

    def line_clear_keys(self) -> bytes | None:
        """Keys that clear the input line of the program reading the PTY now.

        ``None`` when the keys the clients send for that (Ctrl+A, Ctrl+K)
        apply, as in readline, zle and the CLI TUIs. ``b""`` when no key
        clears the line safely.
        """
        ...

    def terminate(self, force: bool = False, *, hangup: bool = False) -> None:
        """Signal the child: SIGKILL with ``force``, else SIGHUP with
        ``hangup`` (what a closed terminal window sends), else SIGTERM."""
        ...

    def close(self) -> None: ...


class PollablePtyBackend(PtyBackend, Protocol):
    """A backend whose master fd the event loop can watch (POSIX only).

    Only ``TerminalSession`` uses these methods, on the readiness path in
    ``core/pty_io.py``. Sign-in reads with the blocking ``read()``, so
    nothing here runs at spawn time.
    """

    def reader_fd(self) -> int: ...

    def set_nonblocking(self) -> None: ...

    def read_nonblocking(self, size: int = 4096) -> bytes | None: ...

    def write_nonblocking(self, data: bytes | memoryview) -> int: ...

    def close_master(self) -> None: ...


class WindowsPtyBackend:
    """PTY backend for Windows using pywinpty (ConPTY).

    pywinpty's ``PtyProcess`` exposes a ``str``-based read/write API. We
    encode/decode at the boundary so the public surface stays bytes — every
    consumer above the backend now sees raw bytes regardless of platform.
    """

    def __init__(self) -> None:
        self._process: object | None = None  # winpty.PtyProcess at runtime
        self._cmd_prompt = False

    def spawn(
        self,
        cmd: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
    ) -> None:
        from winpty import PtyProcess  # type: ignore[import-untyped]

        spawn_env = _terminal_env(env)

        arguments = _cmd_line_arguments(cmd)
        if arguments is None:
            self._process = PtyProcess.spawn(
                cmd,
                cwd=cwd,
                env=spawn_env,
                dimensions=(rows, cols),
            )
        else:
            self._process = _spawn_as_written(cmd[0], arguments, cwd, spawn_env, rows, cols)
        self._cmd_prompt = _runs_cmd_prompt(cmd)
        logger.info("Windows PTY spawned pid=%s cmd=%s", self.get_pid(), cmd)

    def read(self, size: int = 4096) -> bytes:
        assert self._process is not None, "PTY not spawned"
        try:
            chunk = self._process.read(size)  # type: ignore[union-attr]
        except EOFError:
            return b""
        except Exception:
            if not self.is_alive():
                return b""
            raise
        if not chunk:
            return b""
        if isinstance(chunk, bytes):
            return chunk
        return chunk.encode("utf-8", errors="replace")

    def write(self, data: bytes) -> None:
        assert self._process is not None, "PTY not spawned"
        # pywinpty's write expects str — decode permissively. Control bytes
        # like 0x03 (Ctrl-C) and 0x1b (Esc) round-trip cleanly through latin-1
        # / utf-8 since they are below 0x80.
        text = data.decode("utf-8", errors="replace")
        self._process.write(text)  # type: ignore[union-attr]

    def resize(self, rows: int, cols: int) -> None:
        assert self._process is not None, "PTY not spawned"
        self._process.setwinsize(rows, cols)  # type: ignore[union-attr]

    def is_alive(self) -> bool:
        if self._process is None:
            return False
        return self._process.isalive()  # type: ignore[union-attr]

    def get_pid(self) -> int | None:
        if self._process is None:
            return None
        return self._process.pid  # type: ignore[union-attr]

    def wait_exit(self, timeout: float) -> int | None:
        import time

        # Another thread can call close() meanwhile, which clears the attribute.
        process = self._process
        if process is None:
            return None
        deadline = time.monotonic() + timeout
        while process.isalive():  # type: ignore[attr-defined]
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)
        return process.exitstatus  # type: ignore[attr-defined]

    def line_clear_keys(self) -> bytes | None:
        # cmd.exe edits its prompt with the console's line input, which has no
        # Ctrl+A or Ctrl+K: they would stay in the command line as text. Esc
        # clears that line. While cmd runs a program, the line is that
        # program's, and Esc may mean something else there (a key prefix in
        # bash, an interrupt in a TUI), so no key is sent.
        if not self._cmd_prompt or self._process is None:
            return None
        from mobaide.agent.windows_processes import has_child_process

        try:
            busy = has_child_process(self._process.pid)  # type: ignore[union-attr]
        except OSError:
            busy = True
        return b"" if busy else b"\x1b"

    def terminate(self, force: bool = False, *, hangup: bool = False) -> None:
        # ConPTY has no hangup signal, so ``hangup`` changes nothing here.
        del hangup
        if self._process is None:
            return
        try:
            self._process.terminate(force=force)  # type: ignore[union-attr]
        except Exception:
            logger.debug("terminate raised (process may already be dead)", exc_info=True)

    def close(self) -> None:
        if self._process is None:
            return
        try:
            self._process.close(force=True)  # type: ignore[union-attr]
        except Exception:
            logger.debug("close raised (process may already be dead)", exc_info=True)
        self._process = None


class LinuxPtyBackend:
    """PTY backend for Linux/macOS using stdlib pty module."""

    def __init__(self) -> None:
        self._master_fd: int | None = None
        self._slave_fd: int | None = None
        self._process: subprocess.Popen | None = None  # type: ignore[type-arg]

    def spawn(
        self,
        cmd: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
    ) -> None:
        import fcntl
        import pty
        import struct
        import termios

        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        spawn_env = _terminal_env(env)

        # Runs in the forked child after the slave fd is dup'd onto stdin and
        # after setsid() (start_new_session): adopt the PTY slave as the
        # controlling terminal. Without TIOCSCTTY the tty has no foreground
        # process group, so TIOCSWINSZ resizes never deliver SIGWINCH and
        # TUIs (Claude Code, vim, htop) keep rendering at the spawn size, and
        # the line discipline cannot generate SIGINT for ^C.
        def _acquire_controlling_tty() -> None:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        master_fd, slave_fd = pty.openpty()
        try:
            fcntl.ioctl(master_fd, termios.TIOCSWINSZ, winsize)
            self._process = subprocess.Popen(
                cmd,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=cwd,
                env=spawn_env,
                start_new_session=True,
                preexec_fn=_acquire_controlling_tty,
                close_fds=True,
            )
        except BaseException:
            # A process that never started (a missing cwd or binary) must not
            # leave both PTY ends open for the life of the agent.
            for fd in (master_fd, slave_fd):
                with contextlib.suppress(OSError):
                    os.close(fd)
            raise

        # Close slave fd in parent — child owns it now
        os.close(slave_fd)
        self._slave_fd = None
        self._master_fd = master_fd

        logger.info("Linux PTY spawned pid=%s cmd=%s", self.get_pid(), cmd)

    def reader_fd(self) -> int:
        assert self._master_fd is not None, "PTY not spawned"
        return self._master_fd

    def set_nonblocking(self) -> None:
        """Switch the master to ``O_NONBLOCK`` for the event-loop path.

        Never called from ``spawn()``: sign-in reads this master in blocking
        mode from its own thread.
        """
        assert self._master_fd is not None, "PTY not spawned"
        os.set_blocking(self._master_fd, False)

    def read_nonblocking(self, size: int = 4096) -> bytes | None:
        """One read from the non-blocking master.

        ``None`` when nothing is ready. ``b""`` at EOF: macOS returns 0 bytes
        once the slave side is closed, Linux raises ``EIO``. Any other error
        also ends the output.
        """
        assert self._master_fd is not None, "PTY not spawned"
        try:
            return os.read(self._master_fd, size)
        except BlockingIOError:
            return None
        except OSError as exc:
            if exc.errno != errno.EIO:
                logger.debug("pty.read_failed errno=%s", exc.errno)
            return b""

    def write_nonblocking(self, data: bytes | memoryview) -> int:
        """One write to the non-blocking master: the bytes it took, or 0 when
        the PTY input buffer is full."""
        assert self._master_fd is not None, "PTY not spawned"
        try:
            return os.write(self._master_fd, data)
        except BlockingIOError:
            return 0

    def read(self, size: int = 4096) -> bytes:
        assert self._master_fd is not None, "PTY not spawned"
        try:
            data = os.read(self._master_fd, size)
            if not data:
                return b""
            return data
        except OSError:
            return b""

    def write(self, data: bytes) -> None:
        import select

        assert self._master_fd is not None, "PTY not spawned"
        view = memoryview(data)
        total = 0
        while total < len(view):
            try:
                n = os.write(self._master_fd, view[total:])
            except BlockingIOError:
                # Defensive: only the readiness path sets O_NONBLOCK, and it uses
                # write_nonblocking(). If this write meets a non-blocking fd,
                # wait for writability via select() instead of busy-spinning;
                # releases the GIL.
                select.select([], [self._master_fd], [])
                continue
            if n <= 0:
                break
            total += n
        if total < len(view):
            logger.warning(
                "pty.write_short bytes_written=%d expected=%d session_master=%d",
                total, len(view), self._master_fd,
            )

    def resize(self, rows: int, cols: int) -> None:
        import fcntl
        import struct
        import termios

        assert self._master_fd is not None, "PTY not spawned"
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(self._master_fd, termios.TIOCSWINSZ, winsize)

    def is_alive(self) -> bool:
        if self._process is None:
            return False
        return self._process.poll() is None

    def get_pid(self) -> int | None:
        if self._process is None:
            return None
        return self._process.pid

    def wait_exit(self, timeout: float) -> int | None:
        if self._process is None:
            return None
        try:
            return self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def line_clear_keys(self) -> bytes | None:
        # In canonical mode the tty itself edits the line (dash, ``read``, a
        # password prompt): Ctrl+A and Ctrl+K would become part of the text,
        # and the tty's kill character erases the line. Readline, zle and the
        # TUIs turn canonical mode off while they read.
        import termios

        if self._master_fd is None:
            return None
        try:
            attrs = termios.tcgetattr(self._master_fd)
        except termios.error:
            return None
        if not attrs[3] & termios.ICANON:
            return None
        kill = attrs[6][termios.VKILL]
        return b"" if kill in _DISABLED_TTY_CHARS else kill

    def terminate(self, force: bool = False, *, hangup: bool = False) -> None:
        import signal

        if self._process is None:
            return
        if force:
            sig = signal.SIGKILL
        elif hangup:
            sig = signal.SIGHUP
        else:
            sig = signal.SIGTERM
        try:
            os.killpg(os.getpgid(self._process.pid), sig)
        except (ProcessLookupError, PermissionError):
            logger.debug("terminate raised (process may already be dead)", exc_info=True)

    def close_master(self) -> None:
        """Close the master fd only. Never waits for the child."""
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None

    def close(self) -> None:
        self.close_master()
        if self._process is not None:
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=3)
            self._process = None


# Sentinel enqueued by FakePtyBackend.terminate()/close() to wake a blocked
# read() with EOF. A dedicated object (not None) keeps the queue element type
# unambiguous — write() only ever enqueues bytes.
_FAKE_PTY_EOF = object()


class FakePtyBackend:
    """In-process echo PTY backend for ``MOBAIDE_ENV=test`` — spawns no shell.

    Implements the :class:`PtyBackend` Protocol with deterministic echo
    semantics: bytes passed to :meth:`write` are queued straight back to
    :meth:`read`. There is **no** ``winpty``/``pty`` import, so the Windows
    ``WinptyError`` busy-loop hang the real backend can trigger is impossible.

    The load-bearing invariant: :meth:`read` **blocks** while the session is
    alive and nothing is queued — exactly like a real PTY's ``os.read``. The
    session reader loop treats an empty read as EOF (``if not data: break``)
    and relies on the blocking read to avoid busy-spinning (the real
    ``is_alive()`` is non-blocking, so a non-blocking read returning ``b""``
    while alive would spin the loop or instantly mark the session CRASHED).
    :meth:`terminate` / :meth:`close` flip ``_alive`` and enqueue an EOF
    sentinel so a blocked reader wakes promptly and teardown never hangs.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue[object] = queue.Queue()
        self._leftover = b""
        self._alive = False
        self._closed = False

    def spawn(
        self,
        cmd: list[str],
        cwd: str | None,
        env: dict[str, str] | None,
        rows: int,
        cols: int,
    ) -> None:
        # Pure echo: no banner / no unsolicited output. Readiness is signalled
        # by the session's "started" event; emitting bytes here would race into
        # the reconnect ring before a client attaches.
        self._alive = True

    def read(self, size: int = 4096) -> bytes:
        # Drain any stashed remainder first; then short-circuit to EOF when
        # dead-and-drained (never block on a terminated PTY); then block
        # waiting for echoed input.
        if self._leftover:
            chunk, self._leftover = self._leftover[:size], self._leftover[size:]
            return chunk
        if (self._closed or not self._alive) and self._queue.empty():
            return b""
        item = self._queue.get()
        if item is _FAKE_PTY_EOF:
            return b""
        assert isinstance(item, bytes)
        if len(item) > size:
            self._leftover = item[size:]
            return item[:size]
        return item

    def write(self, data: bytes) -> None:
        self._queue.put(bytes(data))

    def resize(self, rows: int, cols: int) -> None:
        return None

    def is_alive(self) -> bool:
        return self._alive

    def get_pid(self) -> int | None:
        return None

    def wait_exit(self, timeout: float) -> int | None:
        return None if self._alive else 0

    def line_clear_keys(self) -> bytes | None:
        return None

    def terminate(self, force: bool = False, *, hangup: bool = False) -> None:
        # Flip _alive so the session's is_alive()-gated teardown skips the
        # graceful-kill grace wait, and wake any blocked read() with EOF.
        self._alive = False
        self._queue.put(_FAKE_PTY_EOF)

    def close(self) -> None:
        self._alive = False
        self._closed = True
        self._queue.put(_FAKE_PTY_EOF)


def _cmd_line_arguments(cmd: list[str]) -> str | None:
    """cmd.exe's arguments for ``[cmd, "/c", line]``, with ``line`` as typed.

    pywinpty quotes each argument for the C runtime and writes ``"`` as
    ``\\"``, which cmd.exe keeps: a custom agent command such as
    ``"C:\\Program Files\\Tool\\tool.exe" --flag`` did not start. With ``/s``,
    cmd.exe drops only the outer pair of quotes.
    """
    if (
        len(cmd) == 3
        and ntpath.basename(cmd[0]).lower() in _CMD_NAMES
        and cmd[1].lower() == "/c"
    ):
        return f'/s /c "{cmd[2]}"'
    return None


def _spawn_as_written(
    program: str, arguments: str, cwd: str | None, env: dict[str, str], rows: int, cols: int,
) -> object:
    """``PtyProcess.spawn`` without its quoting of ``arguments``."""
    from winpty import PTY, PtyProcess  # type: ignore[import-untyped]

    path = shutil.which(program, path=env.get("PATH"))
    if path is None:
        raise FileNotFoundError(f"The command was not found: {program}")
    backend = os.environ.get("PYWINPTY_BACKEND")
    pty = PTY(cols, rows, backend=int(backend) if backend is not None else None)
    pty.spawn(
        path,
        cmdline=" " + arguments,
        cwd=cwd or os.getcwd(),
        env="\0".join(f"{key}={value}" for key, value in env.items()) + "\0",
    )
    return PtyProcess(pty)


def _runs_cmd_prompt(cmd: list[str]) -> bool:
    """Whether ``cmd`` starts cmd.exe at its own prompt (not ``cmd /c``)."""
    return (
        bool(cmd)
        and ntpath.basename(cmd[0]).lower() in _CMD_NAMES
        and not any(arg.lower() == "/c" for arg in cmd[1:])
    )


def create_pty_backend() -> PtyBackend:
    """Create the appropriate PTY backend for the current platform."""
    if sys.platform == "win32":
        return WindowsPtyBackend()  # type: ignore[return-value]
    return LinuxPtyBackend()  # type: ignore[return-value]
