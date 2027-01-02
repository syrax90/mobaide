"""Resolve the current release dir and exec into its venv's Python.

Beyond the bare exec, the launcher rolls back a bad release. A new release is
on trial until it has run well on this computer: the launcher counts its failed
starts in ``<prefix>/run/release_state.json``, and after
``ROLLBACK_THRESHOLD`` of them it rewrites ``current_version`` to a sibling
release, which it then starts. The agent ends the trial after a run of
10 minutes (``mobaide.agent.release_state``). A release that has passed it is
never rolled back: a later failure is most likely the computer's (a busy port,
a broken ``.env``), and an older release would fail in the same way. The
supervisor (systemd, launchd, the Windows Scheduled-Task supervisor) keeps
restarting in every case.

It also garbage-collects superseded release dirs on each boot, keeping
the current version plus the rollback target (see ``_prune_old_releases``),
so updates don't leak a full venv per version forever, and then the agent
Pythons under ``<prefix>/python`` that no venv uses any more
(``_prune_managed_pythons``). On Windows it first points the supervisor's
venv at the Python of the release it starts (``_sync_supervisor_python``)
and replaces an older supervisor file (``_sync_supervisor_file``).

Stdlib-only on purpose — this module imports nothing from the rest of
``mobaide`` so it keeps working across release boundaries (GC'ing a
half-staged sibling, rolling back a bad release). It is invoked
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
calling process exits immediately (Python issue #9148). The supervisor
waits for the launcher process, so it would see the launcher die while
the agent runs on under a new orphan PID. To preserve the
supervisor's PID watch, the Windows branch spawns the agent as a
subprocess and waits for it, holding a Job Object with
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` so the agent dies cleanly when
the launcher itself is terminated.

So who sees the end of the agent differs, and with it who records a failed
start. On Windows the launcher reads the exit code. On Linux and macOS no
launcher code runs then: the launcher marks the start as ``pending``, the agent
clears the mark when it is asked to stop or to restart, and the next boot counts
a mark that is still there.

Crash restart on Windows
------------------------
systemd and launchd restart a crashed agent; Task Scheduler does not act on
exit codes, and the supervisor starts the launcher again only on exit 75.
So on Windows the launcher turns a crash into a restart request: agent exit
0 ends the launcher with 0 (a deliberate stop), 75 passes through at once,
and any other code makes the launcher wait (``_crash_restart_delay``) and
then exit 75. Each restart is a full launcher boot, so the rollback above
can act on it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import NoReturn

# Failed starts of a release on trial before the launcher rolls it back.
ROLLBACK_THRESHOLD = 3
# The trial of the current release (``_ReleaseState``). In ``run/`` because
# every uninstall path, also the root helper of an older Linux install, deletes
# that folder. Keep the name and the fields in sync with
# mobaide.agent.updater.InstallLayout.release_state_file and
# mobaide.agent.release_state.ReleaseState; this module is import-isolated.
RELEASE_STATE_FILE = Path("run") / "release_state.json"
JOURNAL_KEEP_LINES = 100
JOURNAL_NAME = ".boot_journal"
# Version the launcher last rolled back from; the updater's automatic path will
# not stage it again, or the rollback would never hold.
# Keep in sync with mobaide.agent.updater.InstallLayout.rolled_back_from_file
# (this module is import-isolated).
ROLLED_BACK_FROM_NAME = "rolled_back_from"

# Superseded releases are GC'd on boot, keeping the current version plus the
# rollback target. The floor of 2 keeps the rollback (_find_rollback_target)
# possible; operators can retain more via the env var.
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
# The supervisor script the Scheduled Task runs, and the copy of
# deploy/windows_launcher.py that the wheel ships beside this module.
SUPERVISOR_FILE = Path("svc") / "mobaide_launcher.py"
SHIPPED_SUPERVISOR_NAME = "windows_launcher.py"
_SUPERVISOR_VERSION_RE = re.compile(rb"^SUPERVISOR_VERSION = (\d+)\s*$", re.MULTILINE)

# Keep in sync with mobaide.agent.updater.EXIT_RESTART_REQUESTED; this module
# is import-isolated.
EXIT_RESTART_REQUESTED = 75
_EXIT_INTERRUPTED = 130

# Restart delay after an agent crash on Windows. It must never be shorter than
# CRASH_DELAY_SECONDS: a kill sweep by the installer or the CLI that ends the
# agent first relies on the launcher still waiting when its turn comes.
CRASH_DELAY_SECONDS = 5.0
CRASH_DELAY_MAX_SECONDS = 300.0
CRASH_FAST_RESTARTS = 3
# mobaide.agent.release_state.PROVEN_AFTER_SECONDS is the same 10 minutes.
STABLE_RUN_SECONDS = 600.0


def _log(message: str) -> None:
    """Write one line to stderr, which is a log file on the install's disk.

    A full disk must not stop the boot or the crash restart. After a failed
    write stderr is dropped: Python would flush the lost line again at exit and
    replace exit code 75 with 120, which ends the Windows supervisor.
    """
    if sys.stderr is None:
        return
    try:
        sys.stderr.write(f"mobaide-agent-launcher: {message}\n")
    except OSError:
        sys.stderr = None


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


def _read_rolled_back_from(prefix: Path) -> str | None:
    try:
        return (prefix / ROLLED_BACK_FROM_NAME).read_text(encoding="utf-8").strip() or None
    except (OSError, ValueError):
        return None


@dataclass
class _ReleaseState:
    """The trial of one release; a boot of another version starts a new one.

    ``proven``: the release has run well on this computer, so it is never rolled
    back. ``failed_starts``: its starts that ended in a crash; a requested restart
    or a clean stop in between does not change the number. ``pending`` (Linux and
    macOS): a start whose end nobody has explained yet.
    """

    version: str
    proven: bool = False
    failed_starts: int = 0
    pending: bool = False


def _read_release_state(prefix: Path) -> _ReleaseState | None:
    """The stored state, or None when it is missing or damaged."""
    try:
        text = (prefix / RELEASE_STATE_FILE).read_text(encoding="utf-8")
        state = _ReleaseState(**json.loads(text))
    except (OSError, ValueError, TypeError):
        return None
    if (
        type(state.version) is not str
        or type(state.proven) is not bool
        or type(state.failed_starts) is not int
        or type(state.pending) is not bool
    ):
        return None
    return state


def _write_release_state(prefix: Path, state: _ReleaseState) -> None:
    """Atomically store ``state``. Best-effort: a failure never stops the boot."""
    target = prefix / RELEASE_STATE_FILE
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(asdict(state)) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError as exc:
        _log(f"cannot write {target}: {exc}")


def _record_failed_start(prefix: Path) -> None:
    """Count a crash of the release that the last boot started (Windows)."""
    state = _read_release_state(prefix)
    if state is None or state.proven:
        return
    state.failed_starts += 1
    _write_release_state(prefix, state)


def _append_boot_journal(prefix: Path, version: str, now: float) -> None:
    """Append ``now version`` to the journal and trim it. Best-effort.

    ``_crash_restart_delay`` reads it, and so does the rollback rule of an older
    release's launcher, which runs after a rollback to that release.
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


def _parse_version(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in v.split("."))
    except ValueError:
        return ()


def _find_rollback_target(prefix: Path, current_version: str) -> str | None:
    """Pick the highest-versioned sibling release with a usable, complete venv.

    "Complete" means fully installed (``_is_release_complete``) — a release the
    updater swapped into place but has not yet finalized (pip + wheel) is
    skipped, so a crash mid-finalize never rolls the agent into a half-built
    release.

    The release that the last rollback left (``rolled_back_from``) is excluded.
    So is any release above both that one and the current one: a chain of
    rollbacks only goes down, or releases that all fail here would replace each
    other forever. The current one counts too, because an install script run
    leaves an old record in place.

    Returns ``None`` when no candidate qualifies (fresh install, only
    the failing release on disk, or the others were rolled back before).
    """
    rolled_back_from = _read_rolled_back_from(prefix)
    recorded = _parse_version(rolled_back_from or "")
    ceiling = max(recorded, _parse_version(current_version)) if recorded else ()
    releases_dir = prefix / "releases"
    try:
        candidates = [p for p in releases_dir.iterdir() if p.is_dir()]
    except OSError:
        return None
    eligible: list[tuple[tuple[int, ...], str]] = []
    for candidate in candidates:
        version = candidate.name
        parsed = _parse_version(version)
        if version in (current_version, rolled_back_from):
            continue
        if ceiling and parsed >= ceiling:
            continue
        if not _resolve_python(candidate).exists():
            continue
        if not _is_release_complete(candidate):
            continue
        eligible.append((parsed, version))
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


def _delete_release(release_dir: Path) -> None:
    """Rename the interpreter away, then delete the release.

    Windows cannot delete a file in use, so a part of the release can stay.
    Every selector needs the interpreter, so that part is never kept as a
    rollback target or started. The rename works while a program runs on it.
    Keep in sync with mobaide.agent.updater._remove_rolled_back_release; this
    module is import-isolated.
    """
    python = _resolve_python(release_dir)
    os.replace(python, python.with_name(python.name + ".removed"))
    shutil.rmtree(release_dir)


def _prune_old_releases(
    prefix: Path, current_version: str, keep: int | None = None
) -> tuple[list[str], list[str]]:
    """GC superseded release dirs, returning ``(kept, pruned)``.

    Retains ``current_version`` plus the highest-versioned other releases
    with a usable, complete venv, up to ``keep`` dirs total, deleting the
    rest. The release that the last rollback left comes last, because
    ``_find_rollback_target`` never returns it: it must not take the place of one
    that can still be a target. A dir whose name is not a parseable version, that lacks a venv
    interpreter, or that is not yet finalized (``_is_release_complete`` — a
    foreign dir, a half-staged release the updater is still building, or one
    swapped into place but not yet pip-installed) is never a deletion
    candidate.

    Best-effort: a failed delete (e.g. a Windows file lock) is logged. What is
    left no longer counts as a release (``_delete_release``), and the updater
    reclaims it later. Cleanup must never block startup, so this never raises.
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

    rolled_back_from = _read_rolled_back_from(prefix)
    valid.sort(key=lambda release: (release[1] != rolled_back_from, release[0]), reverse=True)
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
            _delete_release(releases_dir / version)
        except OSError as exc:
            _log(f"could not prune release {version}: {exc}")
            kept.append(version)
        else:
            pruned.append(version)

    if pruned:
        _log(f"pruned old releases {pruned}; kept {sorted(keep_names)}")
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
            _log(f"kept the unused agent Python {tree.name}: a running process still uses it")
            continue
        try:
            shutil.rmtree(tree)
        except OSError as exc:
            _log(f"could not remove the unused agent Python {tree.name}: {exc}")
        else:
            pruned.append(tree.name)
    if pruned:
        _log(f"removed unused agent Pythons {pruned}")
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
        _log(f"cannot read {runtime_cfg}: {exc}")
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
        _log(f"could not move the supervisor to the Python of {version}: {exc}")
        return
    _log(f"the supervisor runs on {tree.name} from its next start")


def _supervisor_version(source: bytes) -> int:
    match = _SUPERVISOR_VERSION_RE.search(source)
    return int(match.group(1)) if match else 0


def _sync_supervisor_file(prefix: Path) -> None:
    """Replace an older Windows supervisor script with the one this wheel ships.

    Only a higher ``SUPERVISOR_VERSION`` replaces the installed file, so a
    rollback never brings an old supervisor back. The running supervisor keeps
    its code; the new file runs from its next start. A broken supervisor has no
    rollback, so the written copy is read back and compiled before the swap.
    Best-effort: on any failure the installed file stays.
    """
    if sys.platform != "win32":
        return
    target = prefix / SUPERVISOR_FILE
    if _is_link(target.parent) or _is_link(target) or not target.is_file():
        return
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        shipped = Path(__file__).with_name(SHIPPED_SUPERVISOR_NAME).read_bytes()
        version = _supervisor_version(shipped)
        installed = _supervisor_version(target.read_bytes())
        if version <= installed:
            return
        try:
            with tmp.open("wb") as fh:
                fh.write(shipped)
                fh.flush()
                os.fsync(fh.fileno())
            compile(tmp.read_bytes(), str(target), "exec")
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, SyntaxError, ValueError) as exc:
        _log(f"could not update the supervisor {target}: {exc}")
        return
    _log(
        f"updated the supervisor from version {installed} "
        f"to {version}; it runs from its next start"
    )


def _exec_release(prefix: Path, version: str) -> None:
    release_dir = prefix / "releases" / version
    python = _resolve_python(release_dir)
    if not python.exists():
        _log(f"missing interpreter {python}")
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


def _crash_restart_delay(prefix: Path, run_seconds: float) -> float:
    """Seconds to wait before a crashed agent starts again.

    The launcher is a new process on each restart, so it counts boots in the
    journal: those of the last line's version, back to the first gap of
    ``STABLE_RUN_SECONDS`` or more, or a negative one (the clock was set back).
    Boots of another version do not count, or a bad update after a few healthy
    boots would start with a long delay and its rollback would come late. They do
    not end the streak either, or two bad releases that replace each other would
    always restart with short delays.

    The delay doubles after ``CRASH_FAST_RESTARTS`` boots, up to
    ``CRASH_DELAY_MAX_SECONDS``. There is no give-up limit, because a stopped
    agent cannot be repaired remotely.
    """
    if run_seconds >= STABLE_RUN_SECONDS:
        return CRASH_DELAY_SECONDS
    entries = _read_journal(prefix / JOURNAL_NAME)
    boots = 1
    for (earlier, version), (later, _) in zip(reversed(entries[:-1]), reversed(entries)):
        if not 0 <= later - earlier < STABLE_RUN_SECONDS:
            break
        boots += version == entries[-1][1]
    doublings = max(0, boots - CRASH_FAST_RESTARTS)
    return min(CRASH_DELAY_SECONDS * 2**doublings, CRASH_DELAY_MAX_SECONDS)


def _wait_interruptible(proc: subprocess.Popen[bytes]) -> int:
    """``proc.wait()`` that Ctrl+C can end: on Windows a wait without a
    timeout blocks in the kernel and holds the KeyboardInterrupt back."""
    while True:
        try:
            return proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            continue


def _spawn_and_wait_windows(args: list[str]) -> NoReturn:
    """Spawn the agent, wait, and exit with the code the supervisor needs.

    Windows-only. Agent exit 0 and 75 pass through. Any other code is a crash:
    after ``_crash_restart_delay`` the launcher exits 75, the only code that
    every installed supervisor, old or new, restarts on. Ctrl+C in a console
    run stops the agent and is not a crash.

    The failed start is recorded after the delay, not at the crash: logoff,
    ``Stop-ScheduledTask`` and the kill sweep of the installer or the CLI can end
    the agent first and the launcher a moment later, and they are not crashes.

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

    started = time.monotonic()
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
        rc = _wait_interruptible(proc)
        if rc not in (0, EXIT_RESTART_REQUESTED):
            if job_handle:
                # End what the crashed agent left running now, not after the delay.
                kernel32.CloseHandle(job_handle)
            delay = _crash_restart_delay(_default_prefix(), time.monotonic() - started)
            _log(f"the agent crashed (exit code {rc}); restarting it in {delay:.0f}s")
            time.sleep(delay)
            _record_failed_start(_default_prefix())
            rc = EXIT_RESTART_REQUESTED
    except KeyboardInterrupt:
        proc.terminate()
        proc.wait()
        rc = _EXIT_INTERRUPTED
    sys.exit(rc)


def _roll_back_if_failing(prefix: Path, version: str) -> str:
    """Judge the trial of ``version`` and return the release to start.

    That is ``version``, or the rollback target once ``version`` has failed
    ``ROLLBACK_THRESHOLD`` starts without ever being proven. Leaves the state file
    ready for the release it returns: an older target does not know the file, and
    the failed starts of the bad release must not meet its next install.
    """
    state = _read_release_state(prefix)
    if state is None or state.version != version:
        state = _ReleaseState(version)
    if state.proven:
        return version
    if state.pending:
        state.failed_starts += 1
    if state.failed_starts >= ROLLBACK_THRESHOLD:
        target = _find_rollback_target(prefix, version)
        if target is None:
            _log(
                f"version {version} failed {state.failed_starts} starts; "
                f"there is no release to roll back to"
            )
        elif _switch_release(prefix, version, target, state.failed_starts):
            state = _ReleaseState(target)
    state.pending = sys.platform != "win32"
    _write_release_state(prefix, state)
    return state.version


def _switch_release(prefix: Path, version: str, target: str, failed_starts: int) -> bool:
    try:
        _write_current_version(prefix, target)
    except OSError as exc:
        _log(f"rollback write failed: {exc}")
        return False
    _log(
        f"ERROR — version {version} failed {failed_starts} starts; "
        f"rolling back to {target}"
    )
    try:
        _write_rolled_back_from(prefix, version)
    except OSError as exc:
        _log(
            f"cannot record the rollback "
            f"from {version}; the updater may install it again: {exc}"
        )
    return True


def main() -> None:
    prefix = _default_prefix()
    version = _read_current_version(prefix)
    if version is None:
        _log(f"cannot read {prefix / 'current_version'}")
        sys.exit(70)

    now = time.time()
    _append_boot_journal(prefix, version, now)
    version = _roll_back_if_failing(prefix, version)

    _sync_supervisor_python(prefix, version)
    _sync_supervisor_file(prefix)
    _prune_old_releases(prefix, version)
    _prune_managed_pythons(prefix, now)
    _exec_release(prefix, version)


if __name__ == "__main__":
    main()
