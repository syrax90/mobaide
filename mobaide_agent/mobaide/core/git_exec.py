"""Hardened ``git`` runner for the session git API (status/diff reads, the
stage/unstage/discard/commit mutations and the fetch/pull/push jobs).

:func:`mobaide.linear.worktree._run_git` reuses :func:`run_capped` and
:data:`NO_PROMPT_ENV` without the argv prefix. This runner is the one the
Changes viewer relies on, so it is bounded on every axis:

* bytes only — text mode would rewrite CRLF inside diff content;
* an optional ``stdin`` payload is fed by its own writer thread, so a
  ``--pathspec-from-file=-`` list or a ``commit -F -`` message larger than
  the pipe buffer cannot deadlock against the readers;
* two reader threads drain stdout/stderr concurrently (a bare ``read()``
  deadlocks once the other pipe fills);
* ``max_bytes`` and ``timeout`` are enforced by killing the whole process
  tree — on Windows ``shutil.which("git")`` usually resolves to the
  ``cmd\\git.exe`` wrapper, which spawns the real ``git.exe`` and waits, so
  ``Popen.kill()`` alone would orphan a child that keeps the pipes open;
* a git command first gets ``SIGTERM`` (on Windows Ctrl+C) and
  ``TERM_GRACE`` seconds to remove its lock files;
* the environment is copied from the agent with every inherited ``GIT_*``
  variable removed;
* a long-running job can watch stderr as it arrives (``on_stderr``) and be
  killed from the event loop through a :class:`ProcessHandle`.

``asyncio.create_subprocess_exec`` is never used: it raises under the
``WindowsSelectorEventLoop`` the agent runs on.
"""
from __future__ import annotations

import asyncio
import ctypes
import functools
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .host_path import which_first

# Suppress the transient ``git`` console window the Scheduled-Task-spawned
# agent (no parent console under ``pythonw.exe``) would otherwise pop.
_WINDOWS_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

MIN_GIT_VERSION: tuple[int, int, int] = (2, 15, 0)

_CHUNK = 65536
_STDERR_CAP = 64 * 1024
_REAP_TIMEOUT = 10.0
TERM_GRACE = 2.0
_TERM_POLL = 0.01
_CONSOLE_INTERRUPT = os.path.join(os.path.dirname(__file__), "console_interrupt.py")

# Every inherited ``GIT_*`` variable is dropped: ``GIT_DIR``/``GIT_WORK_TREE``/
# ``GIT_COMMON_DIR``/``GIT_OBJECT_DIRECTORY`` redirect the repository,
# ``GIT_CONFIG_PARAMETERS`` and ``GIT_CONFIG_COUNT``/``KEY_n``/``VALUE_n`` inject
# config, ``GIT_EXTERNAL_DIFF``/``GIT_PAGER`` run programs and ``GIT_TRACE*``
# write files. Neither the reads nor the mutations need them; a commit takes
# its identity from repo/global config (``GIT_AUTHOR_*`` is scrubbed too).
_SCRUBBED_ENV_PREFIX = "GIT_"
_FORCED_ENV = {
    "LC_ALL": "C",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
# Credential helpers and ssh-agent keep working; everything that would wait
# on a person at the host is switched off, so a network command can only
# succeed or fail fast — never hang on a prompt nobody can see from the phone.
NO_PROMPT_ENV: Mapping[str, str] = {
    "GIT_ASKPASS": "",
    "SSH_ASKPASS_REQUIRE": "never",
    "GCM_INTERACTIVE": "never",
}
GIT_ARGV_PREFIX: tuple[str, ...] = (
    "--no-optional-locks",
    "--literal-pathspecs",
    "-c",
    "core.quotePath=false",
    "-c",
    "core.pager=cat",
)

_VERSION_RE = re.compile(rb"(\d+)\.(\d+)(?:\.(\d+))?")


class GitUnavailableError(Exception):
    """No ``git`` binary could be found or executed."""


class GitCwdMissingError(Exception):
    """The requested working directory vanished before ``git`` could start."""


@dataclass(frozen=True)
class CmdResult:
    rc: int
    stdout: bytes
    stderr: bytes
    truncated: bool = False
    timed_out: bool = False


def git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(_SCRUBBED_ENV_PREFIX)
    }
    env.update(_FORCED_ENV)
    if extra:
        env.update(extra)
    return env


_cache_lock = threading.Lock()
_binary_cache: str | None = None
_version_cache: tuple[int, int, int] | None = None


def git_binary() -> str | None:
    """Resolve ``git`` on PATH; only a hit is cached so a later install is seen."""
    global _binary_cache
    with _cache_lock:
        if _binary_cache is not None:
            return _binary_cache
    found = which_first(("git",))
    if found:
        with _cache_lock:
            _binary_cache = found
    return found


def reset_caches() -> None:
    global _binary_cache, _version_cache
    with _cache_lock:
        _binary_cache = None
        _version_cache = None


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_WINDOWS_NO_WINDOW,
                timeout=_REAP_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


@functools.cache
def _accept_ctrl_c() -> None:
    """Stop ignoring Ctrl+C: a process started in a new process group ignores
    it, and so does every process that one starts."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)


def _interrupt_console(proc: subprocess.Popen[bytes], grace: float) -> bool:
    """Ctrl+C for the hidden console of ``proc``, which only ``proc`` and its
    children are on. ``True`` when all of them have ended."""
    try:
        return subprocess.run(
            [sys.executable, "-I", "-S", _CONSOLE_INTERRUPT, str(proc.pid), str(grace)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_WINDOWS_NO_WINDOW,
            timeout=grace + _REAP_TIMEOUT,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _stop_tree(proc: subprocess.Popen[bytes], term_grace: float) -> None:
    """Kill the process tree, after up to ``term_grace`` seconds of ``SIGTERM``
    (on Windows Ctrl+C).

    git removes ``index.lock`` in its handler of these signals. A kill leaves
    the file, and then every later write in that checkout fails. The wait is
    for the whole group, not for ``proc``: under ``git pull`` the lock belongs
    to a child, and ``git pull`` itself exits first.
    """
    if term_grace > 0 and sys.platform == "win32":
        if _interrupt_console(proc, term_grace):
            return
    elif term_grace > 0:
        deadline = time.monotonic() + term_grace
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            while time.monotonic() < deadline:
                time.sleep(_TERM_POLL)
                # Reaps ``proc``: as a zombie it would keep the group alive.
                proc.poll()
                os.killpg(proc.pid, 0)
        except (ProcessLookupError, PermissionError):
            pass
    _kill_tree(proc)


class ProcessHandle:
    """Cancellation seam for a background git job.

    ``cancel()`` may arrive before the process exists (the job is still
    waiting for its repository lock) or after it exited; both are safe. It
    blocks for the ``term_grace`` given to ``run_capped``, and on Windows in
    ``taskkill`` for up to ``_REAP_TIMEOUT``, so event-loop callers run it in
    a thread.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._term_grace = 0.0
        self.cancelled = False

    def attach(self, proc: subprocess.Popen[bytes], term_grace: float = 0.0) -> None:
        with self._lock:
            self._proc = proc
            self._term_grace = term_grace
            kill_now = self.cancelled
        if kill_now:
            _stop_tree(proc, term_grace)

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            proc = self._proc
            term_grace = self._term_grace
        if proc is not None:
            _stop_tree(proc, term_grace)


def run_capped(
    argv: Sequence[str],
    *,
    cwd: str | None,
    timeout: float,
    max_bytes: int,
    env: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
    on_stderr: Callable[[bytes], None] | None = None,
    handle: ProcessHandle | None = None,
    term_grace: float = 0.0,
) -> CmdResult:
    """Run ``argv`` with bounded runtime and bounded stdout (blocking).

    ``on_stderr`` sees every stderr chunk on the reader thread, including
    the ones past the retained cap — progress output easily exceeds it and
    the lines that explain a failure come last. ``handle`` receives the
    process as soon as it exists so a caller can kill it. A process stopped
    early gets ``SIGTERM`` (on Windows Ctrl+C) and up to ``term_grace`` seconds
    before the kill; 0 kills it at once.

    Raises ``OSError`` when the process cannot be spawned (missing binary,
    missing cwd) — callers translate that into their own error vocabulary.
    """
    popen_kwargs: dict[str, object] = {
        "cwd": cwd,
        "stdin": subprocess.DEVNULL if stdin is None else subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": dict(env) if env is not None else None,
        "creationflags": _WINDOWS_NO_WINDOW,
    }
    if sys.platform != "win32":
        popen_kwargs["start_new_session"] = True
    elif term_grace > 0:
        _accept_ctrl_c()
    proc = subprocess.Popen(list(argv), **popen_kwargs)  # type: ignore[call-overload]
    assert proc.stdout is not None and proc.stderr is not None
    if handle is not None:
        handle.attach(proc, term_grace)

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    state = {"out": 0, "err": 0, "truncated": False}

    def read_out() -> None:
        try:
            while True:
                chunk = proc.stdout.read1(_CHUNK)  # type: ignore[union-attr]
                if not chunk:
                    return
                out_chunks.append(chunk)
                state["out"] += len(chunk)
                if state["out"] > max_bytes:
                    state["truncated"] = True
                    return
        except (OSError, ValueError):
            return

    def read_err() -> None:
        try:
            while True:
                chunk = proc.stderr.read1(_CHUNK)  # type: ignore[union-attr]
                if not chunk:
                    return
                if on_stderr is not None:
                    try:
                        on_stderr(chunk)
                    except Exception:
                        pass
                if state["err"] < _STDERR_CAP:
                    err_chunks.append(chunk)
                    state["err"] += len(chunk)
        except (OSError, ValueError):
            return

    def write_in() -> None:
        try:
            proc.stdin.write(stdin)  # type: ignore[union-attr, arg-type]
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()  # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

    t_out = threading.Thread(target=read_out, name="git-stdout", daemon=True)
    t_err = threading.Thread(target=read_err, name="git-stderr", daemon=True)
    t_in = (
        threading.Thread(target=write_in, name="git-stdin", daemon=True)
        if stdin is not None
        else None
    )
    deadline = time.monotonic() + timeout
    if t_in is not None:
        t_in.start()
    t_out.start()
    t_err.start()

    t_out.join(timeout)
    timed_out = t_out.is_alive()
    if timed_out or state["truncated"]:
        _stop_tree(proc, term_grace)
    try:
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        timed_out = True
        _stop_tree(proc, term_grace)
        try:
            proc.wait(timeout=_REAP_TIMEOUT)
        except subprocess.TimeoutExpired:
            pass
    t_out.join(_REAP_TIMEOUT)
    t_err.join(_REAP_TIMEOUT)
    if t_in is not None:
        t_in.join(_REAP_TIMEOUT)
    for stream in (proc.stdout, proc.stderr):
        try:
            stream.close()
        except OSError:
            pass

    stdout = b"".join(out_chunks)
    if state["truncated"]:
        stdout = stdout[:max_bytes]
    rc = proc.returncode if proc.returncode is not None else -1
    return CmdResult(
        rc=rc,
        stdout=stdout,
        stderr=b"".join(err_chunks)[:_STDERR_CAP],
        truncated=bool(state["truncated"]),
        timed_out=timed_out,
    )


async def run_git(
    args: Sequence[str],
    *,
    cwd: str,
    timeout: float,
    max_bytes: int,
    env_extra: Mapping[str, str] | None = None,
    stdin: bytes | None = None,
    on_stderr: Callable[[bytes], None] | None = None,
    handle: ProcessHandle | None = None,
) -> CmdResult:
    """Run ``git <prefix> *args`` in ``cwd``; callers put paths after ``--``
    (or feed them NUL-separated through ``stdin`` with ``--pathspec-from-file=-``)."""
    binary = git_binary()
    if binary is None:
        raise GitUnavailableError("git binary not on PATH")
    argv = [binary, *GIT_ARGV_PREFIX, *args]
    try:
        return await asyncio.to_thread(
            run_capped,
            argv,
            cwd=cwd,
            timeout=timeout,
            max_bytes=max_bytes,
            env=git_env(env_extra),
            stdin=stdin,
            on_stderr=on_stderr,
            handle=handle,
            term_grace=TERM_GRACE,
        )
    except OSError as exc:
        if not os.path.isdir(cwd):
            raise GitCwdMissingError(cwd) from exc
        raise GitUnavailableError(str(exc)) from exc


async def git_version() -> tuple[int, int, int] | None:
    """``git --version`` parsed to a tuple, cached once it parses."""
    global _version_cache
    with _cache_lock:
        if _version_cache is not None:
            return _version_cache
    binary = git_binary()
    if binary is None:
        raise GitUnavailableError("git binary not on PATH")
    try:
        result = await asyncio.to_thread(
            run_capped,
            [binary, "--version"],
            cwd=None,
            timeout=10.0,
            max_bytes=4096,
            env=git_env(),
        )
    except OSError as exc:
        raise GitUnavailableError(str(exc)) from exc
    match = _VERSION_RE.search(result.stdout)
    if result.rc != 0 or match is None:
        return None
    parsed = (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3) or 0),
    )
    with _cache_lock:
        _version_cache = parsed
    return parsed
