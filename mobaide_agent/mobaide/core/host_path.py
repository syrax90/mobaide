"""Find commands installed after the agent started.

A process keeps the PATH it was started with. On Windows the agent runs as a
logon task, so a CLI installed later (its installer adds a folder to the
user's or the machine's PATH in the registry) stays invisible until the agent
restarts. :func:`which_first` re-reads the saved PATH on a miss and adds the
new folders to this process's PATH, so the lookup, and every session spawned
afterwards, sees them.

On macOS and Linux the service manager gives the agent a fixed PATH and there
is no saved PATH to re-read; the per-CLI fallback folders, checked on every
lookup, cover installs made later there. A coding agent needs the user's own
tools too (SDKs, version managers), and only the login shell knows where they
are: :func:`refresh_login_path` asks it, and :func:`session_env` gives the
answer to the sessions. The agent's own PATH does not change.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterable
from concurrent.futures import Future
from contextlib import suppress

from .shell import login_shell_path

logger = logging.getLogger(__name__)

_MACHINE_ENV_KEY = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
_USER_ENV_KEY = "Environment"

_path_lock = threading.Lock()

# The longest a new session waits for the login shell.
_LOGIN_SHELL_WAIT = 5.0
# The shell itself may take longer: nvm and conda need 10 s and more on a cold
# disk, and the sessions after that use the answer.
_LOGIN_SHELL_TIMEOUT = 60.0
# Sessions started together share one read; a later one sees new folders.
_LOGIN_PATH_TTL = 30.0
# A profile that hangs must not delay every new session.
_LOGIN_PATH_RETRY = 300.0
_LOGIN_OUTPUT_MAX = 256 * 1024
_PATH_MARK = b"__MOBAIDE_PATH__"

_login_lock = threading.Lock()
_login_path: list[str] = []
_login_path_due = 0.0
_login_read: Future[None] | None = None
# When the sessions stop waiting for that read; set by the first one that waits.
_login_wait_until: float | None = None


def _saved_windows_path() -> list[str]:
    """The machine PATH, then the user PATH, as saved in the registry."""
    import winreg

    entries: list[str] = []
    for root, key in (
        (winreg.HKEY_LOCAL_MACHINE, _MACHINE_ENV_KEY),
        (winreg.HKEY_CURRENT_USER, _USER_ENV_KEY),
    ):
        try:
            with winreg.OpenKey(root, key) as handle:
                value, kind = winreg.QueryValueEx(handle, "Path")
        except OSError:
            continue
        if not isinstance(value, str):
            continue
        if kind == winreg.REG_EXPAND_SZ:
            value = winreg.ExpandEnvironmentStrings(value)
        entries.extend(part.strip() for part in value.split(";") if part.strip())
    return entries


def _path_key(entry: str) -> str:
    return os.path.normcase(os.path.normpath(entry))


def refresh_process_path() -> bool:
    """Add to this process's PATH the saved PATH folders it lacks.

    Appends, so a folder already on PATH keeps deciding which ``node`` or
    ``git`` runs. Returns whether anything was added; always False outside
    Windows.
    """
    if sys.platform != "win32":
        return False
    try:
        saved = _saved_windows_path()
    except Exception:
        logger.debug("could not read the saved PATH", exc_info=True)
        return False
    with _path_lock:
        current = os.environ.get("PATH", "")
        parts = [part for part in current.split(os.pathsep) if part]
        known = {_path_key(part) for part in parts}
        added: list[str] = []
        for entry in saved:
            key = _path_key(entry)
            if key not in known:
                known.add(key)
                added.append(entry)
        if not added:
            return False
        try:
            os.environ["PATH"] = os.pathsep.join([*parts, *added])
        except (ValueError, OSError):
            # Windows caps an environment value at 32767 characters.
            logger.warning("could not extend PATH", exc_info=True)
            return False
    logger.info("Picked up new PATH folders: %s", os.pathsep.join(added))
    return True


def which_first(names: Iterable[str]) -> str | None:
    """Absolute path of the first of ``names`` on PATH, or None.

    On a miss the saved PATH is re-read once and the lookup repeated, so a
    command installed after the agent started is found without a restart.
    """
    names = tuple(names)
    for attempt in range(2):
        for name in names:
            hit = shutil.which(name)
            if hit:
                return os.path.abspath(hit)
        if attempt == 0 and not refresh_process_path():
            return None
    return None


def _read_login_shell_path() -> list[str] | None:
    """The absolute PATH folders of the user's login shell; None when it does
    not answer in time or prints no PATH. Blocking."""
    mark = _PATH_MARK.decode()
    script = f"printf '%s' '{mark}' \"$PATH\" '{mark}'"
    # A file, not a pipe: a daemon that the profile starts keeps a pipe open
    # after the shell ends.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(
            # Interactive like a terminal: most installers add their folder in
            # ``.zshrc`` or ``.bashrc``, which other shells do not read.
            [login_shell_path(), "-l", "-i", "-c", script],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            cwd=os.path.expanduser("~"),
            env={**os.environ, "DISABLE_AUTO_UPDATE": "true"},
            # No terminal to take over from an agent run in the foreground.
            start_new_session=True,
        )
        try:
            proc.wait(timeout=_LOGIN_SHELL_TIMEOUT)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return None
        size = output.seek(0, os.SEEK_END)
        output.seek(max(0, size - _LOGIN_OUTPUT_MAX))
        parts = output.read().split(_PATH_MARK)
    if len(parts) < 3:
        return None
    entries = os.fsdecode(parts[-2]).split(os.pathsep)
    return [entry for entry in entries if os.path.isabs(entry)] or None


def _refresh_login_path(done: Future[None]) -> None:
    global _login_path, _login_path_due
    entries = None
    try:
        entries = _read_login_shell_path()
    except Exception:
        logger.debug("could not ask the login shell", exc_info=True)
    if entries is None:
        logger.warning("The login shell gave no PATH; new sessions keep the last known one")
        _login_path_due = time.monotonic() + _LOGIN_PATH_RETRY
    else:
        _login_path = entries
        _login_path_due = time.monotonic() + _LOGIN_PATH_TTL
    done.set_result(None)


def start_login_path_read() -> Future[None] | None:
    """Ask the login shell for its PATH in the background, unless the last
    answer is still fresh. Returns the running read. Does nothing on Windows,
    where the agent already has the user's PATH, or in test mode."""
    from mobaide.agent.install_paths import is_test_mode

    global _login_read, _login_wait_until
    if sys.platform == "win32" or is_test_mode():
        return None
    with _login_lock:
        if _login_read is None or _login_read.done():
            if time.monotonic() < _login_path_due:
                return None
            done: Future[None] = Future()
            _login_wait_until = None
            # Not a pool thread: the agent's stop waits for those.
            threading.Thread(
                target=_refresh_login_path, args=(done,), name="login-path", daemon=True
            ).start()
            _login_read = done
        return _login_read


async def refresh_login_path() -> None:
    """Read the login shell's PATH for the next :func:`session_env`. Await it
    before a session's environment is built. The first session that waits for
    a read gives it ``_LOGIN_SHELL_WAIT`` seconds, and the sessions after it
    get what is left of them; a slower answer serves later sessions."""
    global _login_wait_until
    read = start_login_path_read()
    if read is None:
        return
    if _login_wait_until is None:
        _login_wait_until = time.monotonic() + _LOGIN_SHELL_WAIT
    wait = max(0.0, _login_wait_until - time.monotonic())
    _, pending = await asyncio.wait([asyncio.wrap_future(read)], timeout=wait)
    if pending:
        logger.warning(
            "The login shell is slow; new sessions keep the last known PATH until it answers"
        )


def login_path_pending() -> bool:
    """Whether the login shell still has to answer: an environment built now
    can lack the user's own folders."""
    read = _login_read
    return read is not None and not read.done()


async def login_path_settled() -> None:
    """Wait until the login shell answered or its time ran out."""
    read = _login_read
    if read is not None and not read.done():
        # Not awaited itself: a cancelled wait would cancel the shared read.
        await asyncio.wait([asyncio.wrap_future(read)])


def session_env() -> dict[str, str]:
    """A copy of the agent's environment for a coding agent's session, with
    the login shell's PATH folders first and the agent's own after them. Only
    PATH is taken from the shell: its other variables could switch a CLI to
    another account or to API billing."""
    env = os.environ.copy()
    if not _login_path:
        return env
    own = [part for part in env.get("PATH", "").split(os.pathsep) if part]
    folders: dict[str, str] = {}
    for entry in (*_login_path, *own):
        folders.setdefault(_path_key(entry), entry)
    env["PATH"] = os.pathsep.join(folders.values())
    return env
