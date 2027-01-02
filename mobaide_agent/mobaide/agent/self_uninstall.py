"""Remove an installed agent from its host.

Two orders start it: one from an enrolled phone on the secure channel, and
``mobaide-agent uninstall`` at the computer. The relay has none: its
``agent_uninstall`` only unlinks (``mobaide.agent.unlink``). Removal runs in
three steps:

1. Disarm: blank the relay credentials in ``.env``. Whatever happens next,
   the agent can no longer reconnect.
2. Unregister the supervisor and delete the install. Each OS does this
   differently:

   * Linux: the agent runs unprivileged under a root-owned systemd unit, so
     it cannot remove the unit itself. It drops a marker that
     ``deploy/install.sh``'s root helper unit watches. The helper keeps the
     entry list of the installer that wrote it, so the agent first deletes
     what an older one does not list. Installs older than that helper get a
     partial fallback: an ``exit 0`` launcher stub that
     ``Restart=on-failure`` leaves alone, plus deletion of everything else.
   * macOS: the user owns the LaunchAgent plist and the prefix. The agent
     removes both, then calls ``launchctl bootout``, which kills it.
   * Windows: the running venv is locked, and the launcher's kill-on-close
     Job Object would take a child process down with it. So the delete
     runs from a one-shot Scheduled Task, outside that job, which retries
     until the locks are gone. The task runs elevated, so its script lives
     in the admin-only prefix and runs under ``python -I``: from the user's
     %TEMP% any unelevated process could swap it or plant a module beside
     it. When the agent runs on its own Python under the prefix, the task
     runs on that Python too, and cmd.exe deletes its folder once the task
     has exited.
3. Exit 0, which no supervisor restarts. The command at the computer has no
   agent process to end: the supervisor step above ends it. The agent can
   write files until then, so the command deletes the entries once more.

Voice input is stopped first and its model and runtime (~700 MB) deleted by
the agent itself, before any of the above OS steps: root helpers written by
an older ``install.sh`` do not list the voice dirs, and on Windows a running
STT helper would hold its DLLs and model files open. The Cursor settings
folder of the transcript cleanup goes the same way: such a helper does not
list it either, and it holds a copy of the user's Cursor settings.

Only the known install entries are deleted, never the whole prefix:
``MOBAIDE_AGENT_PREFIX`` can point at a directory that holds other files.
"""
from __future__ import annotations

import asyncio
import logging
import ntpath
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from mobaide.agent._env_writer import blank_relay_credentials, env_path_for_prefix
from mobaide.agent.pairing_qr import clear_pending_pairing
from mobaide.agent.updater import InstallLayout
from mobaide.voice.store import VoicePaths, remove_tree

if TYPE_CHECKING:
    from mobaide.acp.restore import ChatRecordStore
    from mobaide.voice.service import VoiceService

logger = logging.getLogger(__name__)

# The voice model and runtime (~700 MB); ``voice-fake`` holds a test install.
VOICE_PREFIX_ENTRIES: tuple[str, ...] = ("voice", "voice-fake")
# The Cursor settings folder of the transcript-cleanup runs.
CURSOR_CLEANUP_ENTRY = "voice-cleanup-cursor"

# Everything the installers, the launchers and the agent create directly
# under the prefix. The root helper unit written by deploy/install.sh
# repeats this list; keep the two in sync.
PREFIX_ENTRIES: tuple[str, ...] = (
    "releases",
    "trust",
    "mobaide_agent",
    "run",
    "state",
    "logs",
    "svc",
    "bin",
    "current_version",
    "current_version.tmp",
    ".boot_journal",
    "rolled_back_from",
    "rolled_back_from.tmp",
    "agent.env",
    "agent.out.log",
    "agent.err.log",
    "users.json",
    "projects.json",
    # The pinned ACP adapters of chat sessions (mobaide/acp/install.py).
    "acp-adapters",
    # The folders trusted for Junie chat sessions (JUNIE_TRUST_RECORD in
    # mobaide/acp/agents.py).
    "junie-trusted-folders.json",
    # The Auto Scan templates (mobaide/agent/autoscan/templates.py) and the
    # copy kept of an unreadable templates file.
    "autoscan_templates.json",
    "autoscan_templates.json.bak",
    # The custom agent types of this computer and the copy kept of an
    # unreadable file (mobaide/agent/custom_types/store.py).
    "custom_agent_types.json",
    "custom_agent_types.json.bak",
    # The agent-wide settings (mobaide/agent/settings/service.py), the last
    # terminal size (mobaide/core/terminal_size.py), and the saved Gemini API
    # key with its agy settings file (mobaide/core/antigravity_auth.py).
    "agent_settings.json",
    "terminal_size.json",
    "antigravity-gemini-key",
    "antigravity-key-settings.json",
    # The open chats, kept for the next start (mobaide/acp/restore.py).
    "chat_sessions",
    # The agent key, the device list and the pairing-secret hashes of the
    # secure channel (mobaide/secure_channel/store.py).
    "secure_channel",
    *VOICE_PREFIX_ENTRIES,
    # The transcript-cleanup work dir: only its prompt file.
    "voice-cleanup",
    CURSOR_CLEANUP_ENTRY,
    # The Python the install scripts get when the computer has no suitable
    # one. Last, so the running interpreter's files go after everything else.
    "python",
)

# What the root helper of every install.sh deletes, and the agent's own Python,
# which only an installer that lists it creates.
_EVERY_HELPER_DELETES = frozenset({
    "releases", "trust", "mobaide_agent", "run", "state", "logs", "svc", "bin",
    "current_version", "current_version.tmp", ".boot_journal", "agent.env",
    "agent.out.log", "agent.err.log", "users.json", "projects.json", "python",
})

# The `mobaide-agent` command a root install.sh puts on PATH, and the marker
# line that tells it apart from a file someone else put there. Keep both in
# sync with CLI_SHIM_PATH / CLI_SHIM_MARKER in deploy/install.sh.
CLI_SHIM_PATH = Path("/usr/local/bin/mobaide-agent")
CLI_SHIM_MARKER = "mobaide-agent CLI shim"
# install.ps1 puts <prefix>\bin, which holds mobaide-agent.cmd, on the user PATH.
WINDOWS_CLI_DIR = "bin"

UNINSTALL_MARKER = Path("run") / "uninstall-requested"
SYSTEMD_AGENT_UNIT = Path("/etc/systemd/system/mobaide-agent.service")
SYSTEMD_HELPER_PATH_UNIT = Path("/etc/systemd/system/mobaide-agent-uninstall.path")
SYSTEMD_HELPER_SERVICE_UNIT = Path("/etc/systemd/system/mobaide-agent-uninstall.service")
SYSTEMD_HELPER_SCRIPT = Path("/usr/local/libexec/mobaide-agent-uninstall")
LINUX_LAUNCHER = Path("bin") / "mobaide-agent-launcher.sh"
LAUNCHD_LABEL = "com.mobaide.agent"
WINDOWS_TASK_NAME = "MobaideAgent"
WINDOWS_CLEANUP_TASK_NAME = "MobaideAgentCleanup"
# Deliberately absent from PREFIX_ENTRIES: the script deletes itself last.
WINDOWS_CLEANUP_SCRIPT_NAME = "uninstall_cleanup.py"

_SUBPROCESS_TIMEOUT_S = 30
_EXIT_DELAY_S = 0.5
_WINDOWS_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_LINUX_LAUNCHER_STUB = """#!/bin/sh
# The Mobaide agent uninstalled itself.
# This stub only keeps the leftover systemd unit from crash-looping; remove
# both with:
#   sudo systemctl disable mobaide-agent
#   sudo rm -f /etc/systemd/system/mobaide-agent.service
#   sudo rm -rf {prefix}
exit 0
"""

# Run by the one-shot cleanup task's own interpreter (the base Python, never
# the release venv being deleted). An entry that holds that interpreter (the
# agent's own Python) cannot go while it runs, so cmd.exe deletes it after
# this script has exited. Stdlib only; the placeholders are replaced with
# repr() literals.
_WINDOWS_CLEANUP_SCRIPT = """import ctypes, os, shutil, subprocess, sys, time
prefix = __PREFIX__
own = os.path.normcase(os.path.realpath(sys.base_prefix))


def holds_own(name):
    path = os.path.normcase(os.path.realpath(os.path.join(prefix, name)))
    return own == path or own.startswith(path + os.sep)


deferred = [n for n in __ENTRIES__ if holds_own(n)]
entries = [n for n in __ENTRIES__ if n not in deferred]
for _ in range(120):
    for name in entries:
        path = os.path.join(prefix, name)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass
    if not any(os.path.lexists(os.path.join(prefix, n)) for n in entries):
        break
    time.sleep(5)
subprocess.run(
    ["schtasks.exe", "/Delete", "/TN", __TASK__, "/F"],
    capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
)
try:
    os.remove(__file__)
except OSError:
    pass
if deferred and "%" not in prefix:
    # Not from %SystemRoot%: the task runs elevated with the user's
    # environment, which unelevated programs can change.
    buf = ctypes.create_unicode_buffer(260)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
    system = buf.value if 0 < size < 260 else "C:\\\\Windows\\\\System32"
    wait = '"' + os.path.join(system, "PING.EXE") + '" -n 6 127.0.0.1 >nul'
    remove = " & ".join('rmdir /s /q "' + os.path.join(prefix, n) + '"' for n in deferred)
    subprocess.Popen(
        '"' + os.path.join(system, "cmd.exe") + '" /d /v:off /s /c "'
        + wait + " & " + remove + " & " + wait + " & " + remove
        + ' & rmdir "' + prefix + '""',
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
else:
    try:
        os.rmdir(prefix)
    except OSError:
        pass
"""


async def handle_uninstall_request(
    prefix: Path,
    *,
    installed: bool,
    voice: VoiceService | None = None,
    chat_records: ChatRecordStore | None = None,
    exit_func: Callable[[int], object] = sys.exit,
) -> None:
    """Uninstall the agent at ``prefix`` and schedule a clean exit.

    ``installed`` is false for a developer / source run, which shares the
    default prefix with a real install: such a run deletes and rewrites
    nothing, so a test can never take out the installed agent.
    """
    if not installed:
        logger.warning(
            "agent.uninstall.skipped_not_installed prefix=%s — this agent runs "
            "from source, so there is no install to remove",
            prefix,
        )
        return
    logger.warning("agent.uninstall.start prefix=%s", prefix)
    voice_root: Path | None = None
    if voice is not None:
        voice_root = voice.paths.root
        await voice.shutdown()
    if chat_records is not None:
        # Closed first, or a later save would bring the removed file back.
        await chat_records.close()
    try:
        await asyncio.to_thread(uninstall, prefix, voice_root=voice_root)
    except Exception:
        logger.exception("agent.uninstall.failed prefix=%s", prefix)
    asyncio.get_running_loop().call_later(_EXIT_DELAY_S, exit_func, 0)


def uninstall(
    prefix: Path,
    *,
    platform: str = sys.platform,
    voice_root: Path | None = None,
) -> bool:
    """Disarm, unregister and delete the install at ``prefix``. Blocking.

    False when files stay that no later step deletes.

    ``voice_root`` is the running agent's voice dir, which
    ``MOBAIDE_VOICE_DIR`` can move away from ``<prefix>/voice``.

    A failed disarm must not stop the removal: deleting the install takes the
    credentials with it, and on macOS a skipped bootout would leave the
    ``KeepAlive`` job relaunching the agent into the same order every 10 s.
    """
    try:
        disarm(prefix)
    except Exception:
        logger.exception("agent.uninstall.disarm_failed prefix=%s", prefix)
    try:
        remove_voice_files(prefix, voice_root)
    except Exception:
        logger.exception("agent.uninstall.voice_remove_failed prefix=%s", prefix)
    try:
        remove_tree(prefix / CURSOR_CLEANUP_ENTRY)
    except Exception:
        logger.exception("agent.uninstall.cursor_cleanup_remove_failed prefix=%s", prefix)
    if platform.startswith("linux"):
        return _uninstall_linux(prefix)
    if platform == "win32":
        return _uninstall_windows(prefix)
    if platform == "darwin":
        _uninstall_macos(prefix)
    else:
        remove_prefix_entries(prefix)
    return not remaining_entries(prefix)


def disarm(prefix: Path) -> None:
    """Blank the relay credentials and drop any pending pairing."""
    env_file = env_path_for_prefix(prefix)
    if env_file.exists():
        blank_relay_credentials(env_file, clear_agent_id=True)
    clear_pending_pairing(InstallLayout(prefix=prefix))
    logger.info("agent.uninstall.disarmed env=%s", env_file)


def remove_voice_files(prefix: Path, voice_root: Path | None = None) -> None:
    """Delete the voice dirs under ``prefix``. Where the files live elsewhere
    (``voice_root``, or the target of a symlinked ``<prefix>/voice``), delete
    only what the voice layout names there, as ``mobaide-agent voice remove``
    does, plus the settings and lock; the link itself goes with the other
    prefix entries."""
    roots: list[Path] = []
    for name in VOICE_PREFIX_ENTRIES:
        path = prefix / name
        if path.is_symlink():
            roots.append(path)
        else:
            remove_tree(path)
    if voice_root is not None and voice_root not in [prefix / n for n in VOICE_PREFIX_ENTRIES]:
        roots.append(voice_root)
    for root in roots:
        paths = VoicePaths(root)
        remove_tree(paths.models_dir)
        remove_tree(paths.runtime_root)
        for path in (paths.settings_file, paths.lock_file):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("agent.uninstall.remove_failed path=%s: %s", path, exc)
        if not root.is_symlink():
            try:
                root.rmdir()
            except OSError:
                pass


def remove_prefix_entries(prefix: Path, *, keep: frozenset[str] = frozenset()) -> None:
    """Delete the known install entries under ``prefix``, then the prefix
    itself when that left it empty. Failures are logged, never raised."""
    for name in PREFIX_ENTRIES:
        if name in keep:
            continue
        path = prefix / name
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("agent.uninstall.remove_failed path=%s: %s", path, exc)
    if not keep:
        try:
            prefix.rmdir()
        except OSError:
            pass


def remaining_entries(prefix: Path) -> list[str]:
    return [name for name in PREFIX_ENTRIES if os.path.lexists(prefix / name)]


def _uninstall_linux(prefix: Path) -> bool:
    if SYSTEMD_HELPER_PATH_UNIT.exists():
        remove_prefix_entries(prefix, keep=_EVERY_HELPER_DELETES)
        marker = prefix / UNINSTALL_MARKER
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
            logger.info("agent.uninstall.helper_triggered marker=%s", marker)
            return True
        except OSError as exc:
            logger.warning("agent.uninstall.marker_failed path=%s: %s", marker, exc)
    launcher = prefix / LINUX_LAUNCHER
    try:
        if launcher.exists():
            launcher.write_text(
                _LINUX_LAUNCHER_STUB.format(prefix=prefix), encoding="utf-8"
            )
            launcher.chmod(0o755)
    except OSError as exc:
        logger.warning("agent.uninstall.stub_failed path=%s: %s", launcher, exc)
    remove_prefix_entries(prefix, keep=frozenset({"bin"}))
    logger.warning(
        "agent.uninstall.partial — this install predates the uninstall "
        "helper, so the systemd unit is left in place as a no-op. Finish "
        "with: sudo systemctl disable mobaide-agent && sudo rm -f "
        "/etc/systemd/system/mobaide-agent.service && sudo rm -rf %s",
        prefix,
    )
    return False


def _uninstall_macos(prefix: Path) -> None:
    import pwd

    uid = os.getuid()
    try:
        plist = (
            Path(pwd.getpwuid(uid).pw_dir)
            / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        )
        plist.unlink(missing_ok=True)
    except (KeyError, OSError) as exc:
        logger.warning("agent.uninstall.plist_remove_failed: %s", exc)
    try:
        remove_prefix_entries(prefix)
    except Exception:
        logger.exception("agent.uninstall.remove_failed prefix=%s", prefix)
    _remove_cli_shim(prefix)
    logger.info("agent.uninstall.bootout label=%s", LAUNCHD_LABEL)
    # Last step: from the agent, bootout stops this very process. ``remove``
    # covers a job the installer's legacy fallback loaded outside the
    # gui/<uid> domain.
    if _run(["launchctl", "bootout", f"gui/{uid}/{LAUNCHD_LABEL}"]) != 0:
        _run(["launchctl", "remove", LAUNCHD_LABEL])


def cli_shim_is_ours(prefix: Path) -> bool:
    try:
        text = CLI_SHIM_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return CLI_SHIM_MARKER in text and str(prefix) in text


def _remove_cli_shim(prefix: Path) -> None:
    """Delete the ``mobaide-agent`` command install.sh wrote for this install.

    ``/usr/local/bin`` is usually root-owned, so on macOS this often fails;
    the leftover shim then says the agent is gone and how to delete it.
    """
    if not cli_shim_is_ours(prefix):
        return
    try:
        CLI_SHIM_PATH.unlink()
    except OSError as exc:
        logger.info(
            "agent.uninstall.cli_shim_left path=%s: %s — remove it with: sudo rm %s",
            CLI_SHIM_PATH, exc, CLI_SHIM_PATH,
        )


def _path_entry_key(entry: str) -> str:
    """Compare PATH entries the way Windows resolves them."""
    return ntpath.expandvars(entry).strip('"').replace("/", "\\").rstrip("\\").casefold()


def _remove_user_path_entry(directory: Path) -> None:
    """Drop ``directory`` from the user PATH that install.ps1 extended.

    Every other entry and the value kind (REG_EXPAND_SZ, so ``%VAR%`` entries
    keep working) are written back exactly as they were, and only when the
    entry was actually there.
    """
    import winreg

    wanted = _path_entry_key(str(directory))
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        "Environment",
        0,
        winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE,
    ) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return
        entries = str(value).split(";")
        kept = [e for e in entries if not e or _path_entry_key(e) != wanted]
        if len(kept) == len(entries):
            return
        winreg.SetValueEx(key, "Path", 0, kind, ";".join(kept))
    _broadcast_environment_change()


def _broadcast_environment_change() -> None:
    """Tell Explorer, and so every terminal opened from it, that PATH changed."""
    import ctypes

    result = ctypes.c_size_t()
    # HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG, 5 s timeout.
    ctypes.windll.user32.SendMessageTimeoutW(  # type: ignore[attr-defined]
        0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result)
    )


def _uninstall_windows(prefix: Path) -> bool:
    cleanup_started = False
    cli_dir = prefix / WINDOWS_CLI_DIR
    try:
        _remove_user_path_entry(cli_dir)
    except Exception as exc:
        logger.warning("agent.uninstall.path_entry_failed dir=%s: %s", cli_dir, exc)
    python = _base_pythonw()
    if python is None:
        logger.warning(
            "agent.uninstall.no_cleanup_interpreter — files under %s stay; "
            "delete the folder by hand",
            prefix,
        )
    else:
        script = prefix / WINDOWS_CLEANUP_SCRIPT_NAME
        try:
            script.write_text(
                _WINDOWS_CLEANUP_SCRIPT
                .replace("__PREFIX__", repr(str(prefix)))
                .replace("__ENTRIES__", repr(PREFIX_ENTRIES))
                .replace("__TASK__", repr(WINDOWS_CLEANUP_TASK_NAME)),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("agent.uninstall.cleanup_script_failed path=%s: %s", script, exc)
            python = None
    if python is not None:
        rc = _run([
            "schtasks.exe", "/Create", "/TN", WINDOWS_CLEANUP_TASK_NAME,
            "/TR", f'"{python}" -I "{script}"',
            "/SC", "ONCE", "/ST", "00:00", "/RL", "HIGHEST", "/F",
        ])
        if rc == 0:
            rc = _run(["schtasks.exe", "/Run", "/TN", WINDOWS_CLEANUP_TASK_NAME])
        cleanup_started = rc == 0
        if not cleanup_started:
            logger.warning(
                "agent.uninstall.cleanup_task_failed rc=%s — files under %s stay",
                rc, prefix,
            )
    _run(["schtasks.exe", "/Delete", "/TN", WINDOWS_TASK_NAME, "/F"])
    return cleanup_started


def _base_pythonw() -> Path | None:
    """The base interpreter's ``pythonw.exe``, else its ``python.exe``. In the
    prefix it is the agent's own Python, which the cleanup script deletes
    last (``_WINDOWS_CLEANUP_SCRIPT``)."""
    base = Path(getattr(sys, "_base_executable", "") or sys.executable)
    for name in ("pythonw.exe", "python.exe"):
        candidate = base.with_name(name)
        if candidate.is_file():
            return candidate
    return None


def _run(cmd: list[str]) -> int:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=_SUBPROCESS_TIMEOUT_S,
            creationflags=_WINDOWS_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("agent.uninstall.command_failed cmd=%s: %s", cmd[0], exc)
        return -1
    if result.returncode != 0:
        logger.warning(
            "agent.uninstall.command_failed cmd=%s rc=%s stderr=%s",
            cmd[0], result.returncode, result.stderr.strip(),
        )
    return result.returncode
