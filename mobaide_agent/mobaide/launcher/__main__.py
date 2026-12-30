"""Resolve the current release dir and exec into its venv's Python.

Beyond the bare exec, the launcher tracks supervisor restart frequency
in a small boot journal and rolls back to the previous good release if
the active version crashes 3 times within 60 seconds. Supervisor units
(systemd, launchd, Windows Service) keep restarting; the launcher is
the persistent entry point that observes the loop and breaks it by
rewriting ``current_version`` to a sibling release. The next supervisor
restart then boots the rolled-back version.

It also garbage-collects superseded release dirs on each boot, keeping
the current version plus the rollback target (see ``_prune_old_releases``),
so updates don't leak a full venv per version forever, and then the agent
Pythons under ``<prefix>/python`` that no venv uses any more
(``_prune_managed_pythons``). On Windows it first points the supervisor's
venv at the Python of the release it starts (``_sync_supervisor_python``).

Stdlib-only on purpose — this module imports nothing from the rest of
``mobaide`` so it keeps working across release boundaries (GC'ing a
half-staged sibling, rolling back a crash-looping release). It is invoked
as ``releases/<current>/venv/bin/python -m mobaide.launcher`` (by the POSIX
launcher wrapper / systemd ExecStart / the Windows supervisor), so it ships
inside each release venv rather than standalone. A *missing* current-release
interpreter is therefore handled one level up: the supervisor wrapper
self-heals to a sibling release before this module would run — it cannot run
without its own interpreter.

POSIX vs Windows hand-off
-------------------------
On Linux/macOS the launcher ``os.execv``-s into the release venv's
Python — the kernel replaces the current process image in place, so
the supervisor's PID watch still tracks the same PID as before.

On Windows ``os.execv`` is not what the docs claim. CPython delegates
to MSVC ``_wexecv``, which is implemented as ``CreateProcess`` +
``ExitProcess``: the new process gets a *different* PID, and the
calling process exits immediately (Python issue #9148). A Windows
service supervising the launcher via ``subprocess.Popen.poll()`` then
sees the launcher die and marks the service STOPPED — even though
the agent is running fine under a new orphan PID. To preserve the
supervisor's PID watch, the Windows branch spawns the agent as a
subprocess and waits for it, holding a Job Object with
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` so the agent dies cleanly when
the launcher itself is terminated.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import NoReturn

# Crash-loop window. A version that is exec'd this many times within
# this many seconds is considered failing, and the launcher reverts to
# the highest-versioned sibling release (if any) on the next boot.
ROLLBACK_THRESHOLD = 3
ROLLBACK_WINDOW_SECONDS = 60.0
JOURNAL_KEEP_LINES = 100
JOURNAL_NAME = ".boot_journal"
# Version the launcher last rolled back from; the updater's automatic path will
# not stage it again, or the rollback would never hold.
# Keep in sync with mobaide.agent.updater.InstallLayout.rolled_back_from_file
# (this module is import-isolated).
ROLLED_BACK_FROM_NAME = "rolled_back_from"

# Superseded releases are GC'd on boot, keeping the current version plus the
# rollback target. The floor of 2 keeps the crash-loop rollback heuristic
# (_find_rollback_target) viable; operators can retain more via the env var.
DEFAULT_KEEP_RELEASES = 2
MIN_KEEP_RELEASES = 2
KEEP_RELEASES_ENV = "MOBAIDE_AGENT_KEEP_RELEASES"

# An unused agent Python younger than this stays: an update running beside
# the launcher may have just unpacked it and not yet built the venv on it.
MANAGED_PYTHON_GRACE_SECONDS = 24 * 60 * 60
# Marker of a complete agent Python tree. Keep in sync with
# mobaide.agent.updater.MANAGED_PYTHON_MARKER, install_managed_python in
# deploy/install.sh and Install-ManagedPython in deploy/install.ps1; this
# module is import-isolated.
_MANAGED_PYTHON_MARKER = ".installed"
# The venv on the agent's own Python whose pythonw.exe the Windows Scheduled
# Task runs the supervisor with (New-SupervisorRuntime in deploy/install.ps1).
SUPERVISOR_RUNTIME = Path("svc") / "runtime"


def _default_prefix() -> Path:
    explicit = os.environ.get("MOBAIDE_AGENT_PREFIX")
    if explicit:
        return Path(explicit)
    if sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles", "C:\\Program Files")
        return Path(program_files) / "MobaideAgent"
    if sys.platform == "darwin":
        return Path("/usr/local/mobaide")
    return Path("/opt/mobaide")


def _resolve_python(release_dir: Path) -> Path:
    if sys.platform == "win32":
        return release_dir / "venv" / "Scripts" / "python.exe"
    return release_dir / "venv" / "bin" / "python"


# Marker the updater/installers drop into a release dir once pip + the wheel
# are installed. Releases predating the sentinel are recognised by the agent
# console script (pip writes it only after a successful wheel install), so a
# half-built --without-pip venv swapped into place but not yet finalized is
# correctly excluded. Keep in sync with
# ``mobaide.agent.install_paths.is_release_complete`` — this module is
# import-isolated (stdlib-only) and cannot import that helper.
_RELEASE_SENTINEL = ".installed"


def _is_release_complete(release_dir: Path) -> bool:
    if (release_dir / _RELEASE_SENTINEL).exists():
        return True
    if sys.platform == "win32":
        console_script = release_dir / "venv" / "Scripts" / "mobaide-agent.exe"
    else:
        console_script = release_dir / "venv" / "bin" / "mobaide-agent"
    return console_script.exists()


def _read_current_version(prefix: Path) -> str | None:
    try:
        return (prefix / "current_version").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _write_current_version(prefix: Path, version: str) -> None:
    """Atomically rewrite ``<prefix>/current_version`` (tmp + ``os.replace``)."""
    target = prefix / "current_version"
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(version + "\n", encoding="utf-8")
    os.replace(tmp, target)


def _write_rolled_back_from(prefix: Path, version: str) -> None:
    """Atomically record ``version`` in ``<prefix>/rolled_back_from``."""
    target = prefix / ROLLED_BACK_FROM_NAME
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(version + "\n", encoding="utf-8")
    os.replace(tmp, target)


def _append_boot_journal(prefix: Path, version: str, now: float) -> list[tuple[float, str]]:
    """Append ``now version`` to the journal and return the trimmed entries.

    Best-effort: journal failures never block boot — they only disable
    the rollback heuristic for this attempt.
    """
    journal = prefix / JOURNAL_NAME
    entries: list[tuple[float, str]] = _read_journal(journal)
    entries.append((now, version))
    if len(entries) > JOURNAL_KEEP_LINES:
        entries = entries[-JOURNAL_KEEP_LINES:]
    try:
        prefix.mkdir(parents=True, exist_ok=True)
        tmp = journal.with_suffix(journal.suffix + ".tmp")
        tmp.write_text(
            "".join(f"{ts:.3f} {v}\n" for ts, v in entries),
            encoding="utf-8",
        )
        os.replace(tmp, journal)
    except OSError:
        pass
    return entries


def _read_journal(journal: Path) -> list[tuple[float, str]]:
    try:
        text = journal.read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[tuple[float, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ts_str, version = line.split(" ", 1)
            out.append((float(ts_str), version.strip()))
        except (ValueError, IndexError):
            continue
    return out


def _crash_count(entries: list[tuple[float, str]], version: str, now: float) -> int:
    cutoff = now - ROLLBACK_WINDOW_SECONDS
    return sum(1 for ts, v in entries if v == version and ts >= cutoff)


def _parse_version(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in v.split("."))
    except ValueError:
        return ()


def _find_rollback_target(
    prefix: Path,
    current_version: str,
    journal_entries: list[tuple[float, str]] | None = None,
    now: float | None = None,
) -> str | None:
    """Pick the highest-versioned sibling release with a usable, complete venv.

    "Complete" means fully installed (``_is_release_complete``) — a release the
    updater swapped into place but has not yet finalized (pip + wheel) is
    skipped, so a crash mid-finalize never rolls the agent into a half-built
    release.

    A candidate that has itself crossed the crash-loop threshold within
    the same window is excluded — without this, a deployment where two
    consecutive releases are both broken oscillates between them until
    the supervisor's hard cap finally fires, leaving an unpredictable
    ``current_version`` on disk.

    Returns ``None`` when no candidate qualifies (fresh install, only
    the failing release on disk, or every sibling is also crash-looping).
    """
    releases_dir = prefix / "releases"
    try:
        candidates = [p for p in releases_dir.iterdir() if p.is_dir()]
    except OSError:
        return None
    eligible: list[tuple[tuple[int, ...], str]] = []
    for candidate in candidates:
        version = candidate.name
        if version == current_version:
            continue
        if not _resolve_python(candidate).exists():
            continue
        if not _is_release_complete(candidate):
            continue
        if (
            journal_entries is not None
            and now is not None
            and _crash_count(journal_entries, version, now) >= ROLLBACK_THRESHOLD
        ):
            continue
        eligible.append((_parse_version(version), version))
    if not eligible:
        return None
    eligible.sort(reverse=True)
    return eligible[0][1]


def _resolve_keep_releases() -> int:
    raw = os.environ.get(KEEP_RELEASES_ENV)
    if not raw:
        return DEFAULT_KEEP_RELEASES
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_KEEP_RELEASES
    return max(value, MIN_KEEP_RELEASES)


def _prune_old_releases(
    prefix: Path, current_version: str, keep: int | None = None
) -> tuple[list[str], list[str]]:
    """GC superseded release dirs, returning ``(kept, pruned)``.

    Retains ``current_version`` plus the highest-versioned other releases
    with a usable, complete venv — the same eligibility gate
    ``_find_rollback_target`` applies — up to ``keep`` dirs total, deleting the
    rest. A dir whose name is not a parseable version, that lacks a venv
    interpreter, or that is not yet finalized (``_is_release_complete`` — a
    foreign dir, a half-staged release the updater is still building, or one
    swapped into place but not yet pip-installed) is never a deletion
    candidate.

    Best-effort: a failed ``rmtree`` (e.g. a Windows file lock on a stale
    interpreter) is logged and retried on the next boot. Cleanup must never
    block startup, so this never raises.
    """
    if keep is None:
        keep = _resolve_keep_releases()
    releases_dir = prefix / "releases"
    try:
        entries = [p for p in releases_dir.iterdir() if p.is_dir()]
    except OSError:
        return ([], [])

    valid: list[tuple[tuple[int, ...], str]] = []
    for entry in entries:
        parsed = _parse_version(entry.name)
        if parsed == ():
            continue
        if not _resolve_python(entry).exists():
            continue
        if not _is_release_complete(entry):
            continue
        valid.append((parsed, entry.name))

    valid.sort(reverse=True)
    keep_names: set[str] = {current_version}
    for _, version in valid:
        if len(keep_names) >= keep:
            break
        keep_names.add(version)

    kept: list[str] = []
    pruned: list[str] = []
    for _, version in valid:
        if version in keep_names:
            kept.append(version)
            continue
        try:
            shutil.rmtree(releases_dir / version)
        except OSError as exc:
            sys.stderr.write(
                f"mobaide-agent-launcher: could not prune release {version}: {exc}\n"
            )
            kept.append(version)
        else:
            pruned.append(version)

    if pruned:
        sys.stderr.write(
            f"mobaide-agent-launcher: pruned old releases {pruned}; "
            f"kept {sorted(keep_names)}\n"
        )
    return (kept, pruned)


def _is_link(path: Path) -> bool:
    """True for a symlink, and for a junction on Windows."""
    return path.is_symlink() or path.is_junction()


def _venv_home(cfg: str) -> str | None:
    """The ``home`` of a ``pyvenv.cfg``: the folder of its base interpreter."""
    for line in cfg.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "home":
            return value.strip()
    return None


def _home_uses_tree(home: str, name: str) -> bool:
    """True when ``home`` lies in a ``python/<name>`` folder.

    Compares path parts, so the spelling of the prefix does not matter: a
    POSIX venv names ``<prefix>/python/<name>/bin``, a Windows venv
    ``<prefix>\\python\\<name>``.
    """
    parts = [part for part in home.replace("\\", "/").split("/") if part]
    if sys.platform == "win32":
        parts = [part.casefold() for part in parts]
        name = name.casefold()
    return any(
        parts[i] == "python" and parts[i + 1] == name for i in range(len(parts) - 1)
    )


def _remove_windows_python_dll(tree: Path) -> bool:
    """Delete the ``python3X.dll`` of an agent Python before the rest.

    Windows refuses while any process runs on the tree, so a tree still in
    use (the supervisor keeps the Python it started on until its next start)
    stays whole. Renaming the tree would succeed, and deleting the rest of it
    would break that process.
    """
    for dll in tree.glob("python3*.dll"):
        if dll.name.lower() == "python3.dll":
            continue
        try:
            dll.unlink()
        except OSError:
            return False
    return True


def _prune_managed_pythons(prefix: Path, now: float) -> list[str]:
    """Remove ``<prefix>/python/cpython-*`` trees that no venv uses.

    Every ``pyvenv.cfg`` ``home`` under ``releases/`` and the Windows
    ``SUPERVISOR_RUNTIME`` counts. A tree changed within
    ``MANAGED_PYTHON_GRACE_SECONDS`` stays, an unreadable ``pyvenv.cfg`` aborts
    the prune, links are never followed, and on Windows a tree still in use
    stays (``_remove_windows_python_dll``).
    """
    root = prefix / "python"
    if _is_link(root) or not root.is_dir():
        return []
    homes: list[str] = []
    try:
        venvs = [
            release / "venv"
            for release in (prefix / "releases").iterdir()
            if not _is_link(release) and release.is_dir()
        ]
        venvs.append(prefix / SUPERVISOR_RUNTIME)
        for venv in venvs:
            try:
                cfg = (venv / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
            except FileNotFoundError:
                continue
            home = _venv_home(cfg)
            if home is None:
                return []
            homes.append(home)
        trees = [
            p for p in root.iterdir()
            if p.name.startswith("cpython-") and not _is_link(p) and p.is_dir()
        ]
    except OSError:
        return []

    pruned: list[str] = []
    for tree in trees:
        if any(_home_uses_tree(home, tree.name) for home in homes):
            continue
        marker = tree / _MANAGED_PYTHON_MARKER
        try:
            newest = tree.stat().st_mtime
            if marker.exists():
                newest = max(newest, marker.stat().st_mtime)
        except OSError:
            continue
        if now - newest < MANAGED_PYTHON_GRACE_SECONDS:
            continue
        if sys.platform == "win32" and not _remove_windows_python_dll(tree):
            sys.stderr.write(
                f"mobaide-agent-launcher: kept the unused agent Python "
                f"{tree.name}: a running process still uses it\n"
            )
            continue
        try:
            shutil.rmtree(tree)
        except OSError as exc:
            sys.stderr.write(
                f"mobaide-agent-launcher: could not remove the unused agent "
                f"Python {tree.name}: {exc}\n"
            )
        else:
            pruned.append(tree.name)
    if pruned:
        sys.stderr.write(
            f"mobaide-agent-launcher: removed unused agent Pythons {pruned}\n"
        )
    return pruned


def _retargeted_venv_config(cfg: str, tree: Path) -> str:
    """``cfg`` with ``home``, ``executable`` and ``version`` naming ``tree``."""
    version = tree.name.removeprefix("cpython-").partition("+")[0]
    lines: list[str] = []
    for line in cfg.splitlines():
        key = line.partition("=")[0].strip().lower()
        if key == "home":
            line = f"home = {tree}"
        elif key == "executable":
            line = f"executable = {tree / 'python.exe'}"
        elif key == "version":
            line = f"version = {version}"
        elif key == "command":
            continue
        lines.append(line)
    return "\n".join(lines) + "\n"


def _sync_supervisor_python(prefix: Path, version: str) -> None:
    """Point the Windows supervisor's venv at the Python of ``version``.

    The Scheduled Task starts the supervisor through the ``pythonw.exe`` of
    ``SUPERVISOR_RUNTIME``, which reads ``home`` at each start. Pointing it at
    the Python this release runs on moves the supervisor there at its next
    start, after which the launcher can remove the tree it ran on before.
    Only a complete agent Python directly in a real ``<prefix>/python``
    qualifies. Best-effort: on any failure the supervisor keeps its Python.
    """
    if sys.platform != "win32":
        return
    runtime_cfg = prefix / SUPERVISOR_RUNTIME / "pyvenv.cfg"
    root = prefix / "python"
    try:
        current = runtime_cfg.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return  # The task runs on a Python the user installed.
    except OSError as exc:
        sys.stderr.write(f"mobaide-agent-launcher: cannot read {runtime_cfg}: {exc}\n")
        return
    try:
        home = _venv_home(
            (prefix / "releases" / version / "venv" / "pyvenv.cfg").read_text(
                encoding="utf-8", errors="replace"
            )
        )
        if home is None or home == _venv_home(current) or _is_link(root):
            return
        tree = Path(home)
        if (
            _is_link(tree)
            or not tree.name.startswith("cpython-")
            or tree.resolve(strict=True).parent != root.resolve(strict=True)
            or not (tree / _MANAGED_PYTHON_MARKER).is_file()
            or not (tree / "pythonw.exe").is_file()
        ):
            return
        tmp = runtime_cfg.with_suffix(runtime_cfg.suffix + ".tmp")
        tmp.write_text(_retargeted_venv_config(current, tree), encoding="utf-8")
        os.replace(tmp, runtime_cfg)
    except (OSError, ValueError) as exc:
        sys.stderr.write(
            f"mobaide-agent-launcher: could not move the supervisor to the "
            f"Python of {version}: {exc}\n"
        )
        return
    sys.stderr.write(
        f"mobaide-agent-launcher: the supervisor runs on {tree.name} from its next start\n"
    )


def _exec_release(prefix: Path, version: str) -> None:
    release_dir = prefix / "releases" / version
    python = _resolve_python(release_dir)
    if not python.exists():
        sys.stderr.write(
            f"mobaide-agent-launcher: missing interpreter {python}\n"
        )
        sys.exit(70)
    args = [str(python), "-m", "mobaide", "run", *sys.argv[1:]]
    _run_release(python, args)


def _run_release(python: Path, args: list[str]) -> NoReturn:
    """Hand control to the release-venv Python and never return.

    Single seam the launcher tests monkeypatch: capturing this call
    avoids replacing ``os.execv`` directly (which would also break
    every other caller in the process for the lifetime of the test).
    """
    if sys.platform == "win32":
        _spawn_and_wait_windows(args)
    else:
        os.execv(str(python), args)
    raise RuntimeError("unreachable: _run_release branches both terminate")


_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_INFO_CLASS_EXTENDED_LIMIT = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


def _inheritable(stream) -> int | None:
    """The stream's file descriptor, or None (inherit) when it has none."""
    try:
        return stream.fileno()
    except (AttributeError, OSError, ValueError):
        return None


def _spawn_and_wait_windows(args: list[str]) -> NoReturn:
    """Spawn the agent and propagate its exit code. Windows-only.

    ``os.execv`` on Windows does NOT preserve the calling process's
    PID (Python issue #9148: MSVC ``_wexecv`` is internally
    ``CreateProcess`` + ``ExitProcess``). The launcher runs under the
    Scheduled-Task supervisor (``deploy/windows_launcher.py``), which
    watches the launcher PID via ``Popen.poll()`` to drive its
    exit-75 respawn loop; an ``os.execv`` here would make the
    supervisor see the launcher exit instantly while the agent ran
    orphaned. Spawning + waiting keeps the launcher PID alive for the
    agent's lifetime, so the supervisor's poll tracks the actual
    agent.

    A Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` is
    attached to the agent. When the launcher exits (cleanly or via
    Task Scheduler's ``TerminateProcess`` during
    ``Stop-ScheduledTask``), all its handles close, the job closes,
    and Windows tears down the agent atomically — no orphan to fight
    over port 8000 on the next restart. Nested jobs are required (the
    supervisor itself may be in a job); they're guaranteed on Windows
    8.1+, and the project pins Python 3.12 (``pyproject.toml:9``)
    which mandates that floor.

    Fail-soft: if any ctypes call fails (older Windows, restrictive
    job-policy, ctypes import failure), skip the job assignment and
    still ``Popen``-and-``wait`` so the primary PID-preservation fix
    holds even in degraded-teardown mode.

    ``creationflags=CREATE_NO_WINDOW`` suppresses console allocation
    for the spawned agent. The Scheduled-Task supervisor runs under
    ``pythonw.exe`` so it has no parent console to inherit; without
    this flag, Windows allocates a fresh console window for the
    console-subsystem ``python.exe`` child. The flag is mutually
    distinct from ``CREATE_NEW_PROCESS_GROUP`` (which would set
    ``CREATE_BREAKAWAY_FROM_JOB`` semantics and break the
    KILL_ON_JOB_CLOSE teardown contract above).
    """
    import ctypes
    from ctypes import wintypes

    class _JobObjectBasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JobObjectExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JobObjectBasicLimitInformation),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.restype = wintypes.BOOL

    job_handle = kernel32.CreateJobObjectW(None, None)
    if job_handle:
        info = _JobObjectExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        if not kernel32.SetInformationJobObject(
            job_handle,
            _JOB_INFO_CLASS_EXTENDED_LIMIT,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            kernel32.CloseHandle(job_handle)
            job_handle = None

    # Pass the log files that the supervisor gave this launcher. Without
    # them, CREATE_NO_WINDOW gives the agent a hidden console of its own,
    # and every log line it writes is lost.
    proc = subprocess.Popen(
        args,
        stdout=_inheritable(sys.stdout),
        stderr=_inheritable(sys.stderr),
        close_fds=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    if job_handle:
        child = kernel32.OpenProcess(
            _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, proc.pid
        )
        if child:
            try:
                kernel32.AssignProcessToJobObject(job_handle, child)
            finally:
                kernel32.CloseHandle(child)

    try:
        rc = proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        rc = proc.wait()
    sys.exit(rc)


def main() -> None:
    prefix = _default_prefix()
    version = _read_current_version(prefix)
    if version is None:
        sys.stderr.write(
            f"mobaide-agent-launcher: cannot read {prefix / 'current_version'}\n"
        )
        sys.exit(70)

    now = time.time()
    entries = _append_boot_journal(prefix, version, now)

    if _crash_count(entries, version, now) >= ROLLBACK_THRESHOLD:
        rollback = _find_rollback_target(prefix, version, entries, now)
        if rollback is not None:
            try:
                _write_current_version(prefix, rollback)
            except OSError as exc:
                sys.stderr.write(
                    f"mobaide-agent-launcher: rollback write failed: {exc}\n"
                )
            else:
                sys.stderr.write(
                    f"mobaide-agent-launcher: ERROR — version {version} "
                    f"crashed {ROLLBACK_THRESHOLD}+ times in "
                    f"{ROLLBACK_WINDOW_SECONDS:.0f}s; rolling back to {rollback}\n"
                )
                try:
                    _write_rolled_back_from(prefix, version)
                except OSError as exc:
                    sys.stderr.write(
                        f"mobaide-agent-launcher: cannot record the rollback "
                        f"from {version}; the updater may install it again: {exc}\n"
                    )
                version = rollback

    _sync_supervisor_python(prefix, version)
    _prune_old_releases(prefix, version)
    _prune_managed_pythons(prefix, now)
    _exec_release(prefix, version)


if __name__ == "__main__":
    main()
