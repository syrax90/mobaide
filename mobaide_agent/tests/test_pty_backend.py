from __future__ import annotations

import errno
import logging
import os
import signal
import sys
import time
from unittest.mock import Mock, patch

import pytest

from mobaide.core.pty_backend import (
    LinuxPtyBackend,
    WindowsPtyBackend,
    _terminal_env,
)
from tests.conftest import IS_WINDOWS, default_shell, skip_if_not_linux


@pytest.mark.timeout(15)
class TestPtyBackendLifecycle:
    """Test the PTY backend on the current platform."""

    def _make_backend(self) -> WindowsPtyBackend | LinuxPtyBackend:
        if IS_WINDOWS:
            return WindowsPtyBackend()
        return LinuxPtyBackend()

    def test_spawn_and_is_alive(self) -> None:
        backend = self._make_backend()
        backend.spawn(default_shell(), cwd=None, env=None, rows=24, cols=80)
        try:
            assert backend.is_alive()
            assert backend.get_pid() is not None
        finally:
            backend.terminate(force=True)
            backend.close()

    def test_write_and_read(self) -> None:
        backend = self._make_backend()
        backend.spawn(default_shell(), cwd=None, env=None, rows=24, cols=80)
        try:
            # Give the shell time to initialize
            time.sleep(0.5)

            if IS_WINDOWS:
                backend.write(b"echo PTYTEST123\r\n")
            else:
                backend.write(b"echo PTYTEST123\n")

            # Read output until we see our marker or timeout
            output = b""
            deadline = time.time() + 5.0
            while time.time() < deadline:
                data = backend.read(4096)
                if data:
                    output += data
                if b"PTYTEST123" in output:
                    break
                time.sleep(0.1)

            assert b"PTYTEST123" in output
        finally:
            backend.terminate(force=True)
            backend.close()

    def test_terminate_kills_process(self) -> None:
        backend = self._make_backend()
        backend.spawn(default_shell(), cwd=None, env=None, rows=24, cols=80)

        assert backend.is_alive()
        backend.terminate(force=True)

        # Wait for termination
        deadline = time.time() + 5.0
        while time.time() < deadline and backend.is_alive():
            time.sleep(0.1)

        assert not backend.is_alive()
        backend.close()

    def test_wait_exit_returns_the_exit_code(self) -> None:
        backend = self._make_backend()
        backend.spawn(
            [sys.executable, "-c", "import sys; sys.exit(7)"], cwd=None, env=None, rows=24, cols=80
        )
        try:
            assert backend.wait_exit(10.0) == 7
        finally:
            backend.close()

    def test_wait_exit_is_none_while_the_process_runs(self) -> None:
        backend = self._make_backend()
        backend.spawn(default_shell(), cwd=None, env=None, rows=24, cols=80)
        try:
            assert backend.wait_exit(0.1) is None
            assert backend.is_alive()
        finally:
            backend.terminate(force=True)
            backend.close()

    def test_wait_exit_before_spawn_is_none(self) -> None:
        assert self._make_backend().wait_exit(0.1) is None

    def test_wait_exit_survives_a_close_from_another_thread(self) -> None:
        """A cancelled sign-in closes the PTY while its exit waiter polls."""
        backend = WindowsPtyBackend()
        process = Mock(exitstatus=3)

        def isalive() -> bool:
            backend._process = None
            return process.isalive.call_count < 2

        process.isalive.side_effect = isalive
        backend._process = process
        assert backend.wait_exit(5.0) == 3


@skip_if_not_linux
class TestLinuxPtyBackendWrite:
    """Unit tests for ``LinuxPtyBackend.write``'s partial-write loop.

    These mock ``os.write`` at the module boundary rather than spawning a real
    PTY, because the bug under test (silently dropped bytes when ``os.write``
    returns < ``len(data)``) only manifests when the master pipe buffer fills
    up — hard to provoke deterministically against a live PTY in CI. We use
    ``Mock(side_effect=...)`` so each call returns a different value; a stub
    that always returns ``len(data)`` would silently pass the buggy single-call
    implementation too.
    """

    def _make_backend(self) -> LinuxPtyBackend:
        backend = LinuxPtyBackend()
        # Bypass spawn(): we never touch the real fd, but `write()` asserts
        # `self._master_fd is not None`, so any sentinel int works.
        backend._master_fd = 999
        return backend

    def test_linux_write_loops_on_partial_writes(self) -> None:
        backend = self._make_backend()
        data = b"x" * 5000  # > typical 4 KB PIPE_BUF
        # First os.write accepts 4096 bytes, second accepts the remainder.
        # Using side_effect=[...] forces the implementation to call os.write
        # twice — a single-call implementation would only consume 4096 bytes
        # and drop the rest.
        write_mock = Mock(side_effect=[4096, 904])

        with patch("mobaide.core.pty_backend.os.write", write_mock):
            backend.write(data)

        assert write_mock.call_count == 2, (
            "write() must loop on short returns — got "
            f"{write_mock.call_count} call(s)"
        )
        # The two calls together must cover all 5000 bytes exactly once.
        # Call 1: offered the full buffer (5000 bytes). os.write returns 4096.
        # Call 2: offered the remainder slice (904 bytes). os.write returns 904.
        # A buggy implementation that always re-offers the full buffer would
        # send the first 4096 bytes twice and silently drop the rest.
        assert len(write_mock.call_args_list[0].args[1]) == 5000, (
            "first os.write call must be offered the full buffer (5000 bytes)"
        )
        assert len(write_mock.call_args_list[1].args[1]) == 904, (
            "second os.write call must be offered ONLY the unwritten tail "
            "(904 bytes) — a fresh full buffer here means the loop is using "
            "the wrong slice and would drop bytes"
        )

    def test_linux_write_tolerates_blocking_io_error(self) -> None:
        backend = self._make_backend()
        data = b"hello world"
        # First call raises EAGAIN-style BlockingIOError, second call succeeds
        # with the full payload. The loop must NOT propagate the exception.
        write_mock = Mock(side_effect=[BlockingIOError(), len(data)])
        # The production code routes EAGAIN through `select.select(...)` to
        # wait for writability instead of busy-spinning. We patch select to a
        # no-op so it doesn't EBADF on the sentinel fd 999 used by
        # `_make_backend()`; the contract under test is "retry after EAGAIN",
        # which is observable via the os.write call count.
        select_mock = Mock(return_value=([], [999], []))

        with (
            patch("mobaide.core.pty_backend.os.write", write_mock),
            patch("select.select", select_mock),
        ):
            backend.write(data)

        assert write_mock.call_count == 2, (
            "write() must retry after BlockingIOError, not bail out"
        )
        assert select_mock.call_count == 1, (
            "write() must wait for writability via select.select between "
            "EAGAIN and the retry — busy-spin would saturate a thread on a "
            "non-blocking fd"
        )

    def test_linux_write_breaks_on_zero_return(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        backend = self._make_backend()
        data = b"hello"
        # os.write returning 0 indicates slave-side EOF — the loop must break
        # rather than spin forever. The WARN log surfaces the silent-loss case.
        write_mock = Mock(return_value=0)

        with (
            caplog.at_level(logging.WARNING, logger="mobaide.core.pty_backend"),
            patch("mobaide.core.pty_backend.os.write", write_mock),
        ):
            backend.write(data)

        assert write_mock.call_count == 1, (
            "write() must break on n<=0; saw "
            f"{write_mock.call_count} calls (would spin forever)"
        )
        warnings = [
            r for r in caplog.records
            if r.levelno == logging.WARNING and "pty.write_short" in r.getMessage()
        ]
        assert warnings, (
            "expected a pty.write_short WARN log when bytes are lost; "
            f"saw: {[r.getMessage() for r in caplog.records]}"
        )
        # Spot-check the structured fields are emitted as expected.
        msg = warnings[0].getMessage()
        assert "bytes_written=0" in msg
        assert f"expected={len(data)}" in msg


class TestTerminalEnv:
    def test_strips_columns_and_lines_from_inherited_and_explicit_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A static COLUMNS/LINES pins ncurses/readline TUIs at the spawn size
        # (they prefer env over the live winsize), so the spawn env must not
        # carry them from ANY source — agent-inherited or caller-supplied —
        # the PTY winsize is the single size authority.
        monkeypatch.setenv("COLUMNS", "80")
        monkeypatch.setenv("LINES", "24")

        spawn_env = _terminal_env({"COLUMNS": "132", "LINES": "43"})

        assert "COLUMNS" not in spawn_env
        assert "LINES" not in spawn_env

    def test_explicit_env_overrides_inherited_and_term_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MOBAIDE_TEST_INHERITED", "parent")

        spawn_env = _terminal_env(
            {"TERM": "screen-256color", "MOBAIDE_TEST_INHERITED": "explicit"}
        )

        assert spawn_env["TERM"] == "screen-256color"
        assert spawn_env["MOBAIDE_TEST_INHERITED"] == "explicit"

    def test_forces_utf8_io_encoding(self) -> None:
        assert _terminal_env({"PYTHONIOENCODING": "latin-1"})["PYTHONIOENCODING"] == "utf-8"


@skip_if_not_linux
@pytest.mark.timeout(15)
class TestLinuxPtyControllingTerminal:
    """The spawned child must own the PTY slave as its controlling terminal.

    ``start_new_session=True`` alone detaches the child from any tty; without
    the ``TIOCSCTTY`` preexec_fn the tty has no foreground process group, so
    ``resize()``'s ``TIOCSWINSZ`` updates the winsize but SIGWINCH is never
    delivered and TUIs keep rendering at their spawn size forever.
    """

    def _spawn_python(self, code: str) -> LinuxPtyBackend:
        backend = LinuxPtyBackend()
        backend.spawn(
            [sys.executable, "-u", "-c", code], cwd=None, env=None, rows=24, cols=80
        )
        return backend

    def _read_until(
        self, backend: LinuxPtyBackend, marker: bytes, timeout: float = 10.0
    ) -> bytes:
        output = b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            data = backend.read(4096)
            if data:
                output += data
            if marker in output:
                break
            time.sleep(0.05)
        return output

    def test_child_acquires_controlling_tty(self) -> None:
        # /dev/tty resolves only through a controlling terminal — the open
        # fails with ENXIO for a session leader that never took one.
        code = (
            "import os\n"
            "try:\n"
            "    os.close(os.open('/dev/tty', os.O_RDWR))\n"
            "    print('CTTY_OK')\n"
            "except OSError as exc:\n"
            "    print(f'CTTY_FAIL {exc}')\n"
        )
        backend = self._spawn_python(code)
        try:
            output = self._read_until(backend, b"CTTY_")
            assert b"CTTY_OK" in output, (
                f"child has no controlling terminal; output: {output!r}"
            )
        finally:
            backend.terminate(force=True)
            backend.close()

    def test_resize_delivers_sigwinch(self) -> None:
        code = (
            "import signal, time\n"
            "signal.signal(\n"
            "    signal.SIGWINCH, lambda *_: print('GOT_WINCH', flush=True)\n"
            ")\n"
            "print('READY', flush=True)\n"
            "time.sleep(30)\n"
        )
        backend = self._spawn_python(code)
        try:
            ready = self._read_until(backend, b"READY")
            assert b"READY" in ready, f"child never signalled readiness: {ready!r}"

            backend.resize(40, 132)

            output = self._read_until(backend, b"GOT_WINCH")
            assert b"GOT_WINCH" in output, (
                "TIOCSWINSZ did not deliver SIGWINCH to the child — the PTY "
                f"slave is not its controlling terminal; output: {output!r}"
            )
        finally:
            backend.terminate(force=True)
            backend.close()


CMD_PATH = "C:\\Windows\\System32\\cmd.exe"


@pytest.mark.parametrize(
    ("argv", "child", "expected"),
    [
        pytest.param(["cmd.exe"], False, b"\x1b", id="cmd-at-its-prompt"),
        pytest.param(["cmd.exe"], True, b"", id="cmd-running-a-program"),
        pytest.param(["cmd.exe"], OSError("no snapshot"), b"", id="cmd-unknown"),
        pytest.param(["cmd.exe", "/c", "aider"], False, None, id="custom-agent-command"),
    ],
)
def test_windows_line_clear_follows_who_reads_the_line(
    argv: list[str], child: bool | OSError, expected: bytes | None,
) -> None:
    """cmd.exe's own prompt has no Ctrl+A/Ctrl+K but clears with Esc. A
    program cmd runs owns the line and may read Esc as a key of its own, and
    ``cmd /c`` runs a custom agent command that keeps the clients' keys."""
    winpty = Mock()
    winpty.PtyProcess.spawn.return_value = Mock(pid=4242)
    has_child = Mock(side_effect=[child]) if isinstance(child, OSError) else Mock(return_value=child)
    backend = WindowsPtyBackend()
    with (
        patch.dict(sys.modules, {"winpty": winpty}),
        patch("mobaide.agent.windows_processes.has_child_process", has_child),
        patch("mobaide.core.pty_backend.shutil.which", return_value=CMD_PATH),
    ):
        backend.spawn(argv, cwd=None, env=None, rows=24, cols=80)
        assert backend.line_clear_keys() == expected


@pytest.mark.parametrize(
    ("argv", "arguments"),
    [
        pytest.param(
            ["cmd.exe", "/c", '"C:\\Program Files\\Tool\\tool.exe" --name "a b" & echo done'],
            ' /s /c ""C:\\Program Files\\Tool\\tool.exe" --name "a b" & echo done"',
            id="custom-agent-command",
        ),
        pytest.param(["cmd.exe"], None, id="cmd-prompt"),
        pytest.param(["cmd", "/c", "@", "C:\\npm\\claude.cmd", "--resume"], None, id="cmd-shim"),
    ],
)
def test_windows_cmd_gets_a_custom_command_as_typed(
    argv: list[str], arguments: str | None,
) -> None:
    """pywinpty writes each ``"`` of an argument as ``\\"``, which cmd.exe
    keeps: a custom agent command with a quoted program path did not start.
    Every other argv keeps pywinpty's quoting."""
    winpty = Mock()
    backend = WindowsPtyBackend()
    with (
        patch.dict(sys.modules, {"winpty": winpty}),
        patch("mobaide.core.pty_backend.shutil.which", return_value=CMD_PATH),
    ):
        backend.spawn(argv, cwd="C:\\work", env=None, rows=24, cols=80)
    if arguments is None:
        winpty.PtyProcess.spawn.assert_called_once()
        winpty.PTY.assert_not_called()
        return
    winpty.PtyProcess.spawn.assert_not_called()
    winpty.PTY.assert_called_once_with(80, 24, backend=None)
    spawn = winpty.PTY.return_value.spawn
    spawn.assert_called_once()
    assert spawn.call_args.args == (CMD_PATH,)
    assert spawn.call_args.kwargs["cmdline"] == arguments
    assert spawn.call_args.kwargs["cwd"] == "C:\\work"
    winpty.PtyProcess.assert_called_once_with(winpty.PTY.return_value)


@skip_if_not_linux
@pytest.mark.timeout(15)
def test_posix_line_clear_is_the_kill_char_in_canonical_mode() -> None:
    """dash and password prompts read in canonical mode, where Ctrl+A and
    Ctrl+K become text; readline and the TUIs turn canonical mode off."""
    import termios

    backend = LinuxPtyBackend()
    backend.spawn(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=None, env=None, rows=24, cols=80,
    )
    try:
        fd = backend._master_fd
        assert fd is not None
        assert backend.line_clear_keys() == b"\x15"

        attrs = termios.tcgetattr(fd)
        attrs[3] &= ~termios.ICANON
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        assert backend.line_clear_keys() is None
    finally:
        backend.terminate(force=True)
        backend.close()


@skip_if_not_linux
@pytest.mark.timeout(15)
@pytest.mark.parametrize(
    ("force", "hangup", "expected"),
    [
        # Names, not signals: Windows has no SIGHUP or SIGKILL, and this list
        # is built when the module is collected there too.
        pytest.param(False, False, "SIGTERM", id="graceful"),
        pytest.param(False, True, "SIGHUP", id="hangup"),
        pytest.param(True, True, "SIGKILL", id="force-wins-over-hangup"),
    ],
)
def test_terminate_sends_the_signal_its_flags_ask_for(
    force: bool, hangup: bool, expected: str,
) -> None:
    """A shell session stops with SIGHUP, every other kind with SIGTERM, and a
    child that outlives the grace period gets SIGKILL even from a shell
    session, which asks for the hangup on that call too."""
    backend = LinuxPtyBackend()
    backend.spawn(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        cwd=None, env=None, rows=24, cols=80,
    )
    try:
        backend.terminate(force=force, hangup=hangup)
        assert backend.wait_exit(10.0) == -getattr(signal, expected)
    finally:
        backend.terminate(force=True)
        backend.close()



@skip_if_not_linux
@pytest.mark.parametrize(
    "missing", ["cwd", "binary"], ids=["moved-workspace-folder", "missing-binary"],
)
def test_a_process_that_cannot_start_closes_both_pty_ends(
    missing: str, tmp_path, monkeypatch,
) -> None:
    """Each failed start used to leave the master and the slave open for the
    life of the agent."""
    import pty

    opened: list[int] = []
    real_openpty = pty.openpty

    def recording_openpty() -> tuple[int, int]:
        fds = real_openpty()
        opened.extend(fds)
        return fds

    monkeypatch.setattr(pty, "openpty", recording_openpty)
    gone = str(tmp_path / "gone")
    cmd = [gone] if missing == "binary" else [sys.executable, "-c", "pass"]
    cwd = gone if missing == "cwd" else None
    backend = LinuxPtyBackend()

    with pytest.raises(FileNotFoundError):
        backend.spawn(cmd, cwd=cwd, env=None, rows=24, cols=80)

    assert len(opened) == 2
    for fd in opened:
        with pytest.raises(OSError) as closed:
            os.fstat(fd)
        assert closed.value.errno == errno.EBADF
