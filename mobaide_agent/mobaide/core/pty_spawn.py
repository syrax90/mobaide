"""Start a command on a new pseudo-terminal (POSIX).

Shared by the in-process backend and the PTY holder (:mod:`.pty_holder`).
Stdlib only, with no import from the rest of ``mobaide``: the holder loads this
file by path.
"""
from __future__ import annotations

import os
import subprocess


def spawn_on_pty(
    cmd: list[str],
    cwd: str | None,
    env: dict[str, str],
    rows: int,
    cols: int,
) -> tuple[int, subprocess.Popen]:  # type: ignore[type-arg]
    """Run ``cmd`` as the leader of a new session on a new PTY.

    Returns the master fd and the child process. ``env`` is the complete
    environment of the child.
    """
    import fcntl
    import pty
    import struct
    import termios

    master_fd, slave_fd = pty.openpty()
    try:
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(master_fd, termios.TIOCSWINSZ, winsize)

        # Runs in the forked child after the slave fd is dup'd onto stdin and
        # after setsid() (start_new_session): adopt the PTY slave as the
        # controlling terminal. Without TIOCSCTTY the tty has no foreground
        # process group, so TIOCSWINSZ resizes never deliver SIGWINCH and
        # TUIs (Claude Code, vim, htop) keep rendering at the spawn size, and
        # the line discipline cannot generate SIGINT for ^C.
        def _acquire_controlling_tty() -> None:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        process = subprocess.Popen(
            cmd,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            cwd=cwd,
            env=env,
            start_new_session=True,
            preexec_fn=_acquire_controlling_tty,
            close_fds=True,
        )
    except BaseException:
        os.close(master_fd)
        os.close(slave_fd)
        raise
    # The child owns the slave now.
    os.close(slave_fd)
    return master_fd, process
