"""``mobaide-agent uninstall``: remove the agent from this computer.

It asks for a confirmation and then runs the same removal as the order from an
enrolled phone (``mobaide.agent.self_uninstall``). It works without the relay
and without a running agent. It does not touch the Mobaide account: the user
deletes the computer there in the app.
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from mobaide.secure_channel.cli import _confirm

from ._env_writer import env_path_for_prefix, parse_env_file
from .install_paths import default_prefix, is_running_managed_release
from .self_uninstall import (
    CLI_SHIM_PATH,
    LAUNCHD_LABEL,
    SYSTEMD_AGENT_UNIT,
    SYSTEMD_HELPER_PATH_UNIT,
    SYSTEMD_HELPER_SCRIPT,
    SYSTEMD_HELPER_SERVICE_UNIT,
    cli_shim_is_ours,
    remaining_entries,
    remove_prefix_entries,
    uninstall,
)
from .updater import InstallLayout

EXIT_OK = 0
EXIT_INCOMPLETE = 1
EXIT_USAGE = 2

# The root helper stops the service first, which can take systemd's stop
# timeout (90 s).
_LINUX_WAIT_SECONDS = 120.0
# launchd kills a job that still runs 20 s after bootout.
_MACOS_WAIT_SECONDS = 25.0
_POLL_SECONDS = 1.0

_INSIDE_AGENT_TEXT = (
    "[mobaide-agent] This command runs in a terminal session of the agent and "
    "would end with it. Nothing was removed. Run it again from a terminal "
    "outside Mobaide."
)


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _err(text: str) -> None:
    sys.stderr.write(text + "\n")


def run(
    args: argparse.Namespace,
    *,
    stop_windows_agent: Callable[[Path], bool],
    platform: str = sys.platform,
) -> int:
    prefix = Path(args.prefix) if args.prefix else default_prefix()
    if not is_running_managed_release(InstallLayout(prefix)):
        _err(
            f"[mobaide-agent] This command does not run from the agent installed "
            f"at {prefix}, so it removes nothing. Run the 'mobaide-agent' command "
            "that the installer added."
        )
        return EXIT_USAGE
    refusal = _refusal(prefix, platform)
    if refusal:
        _err(refusal)
        return EXIT_USAGE
    _out(
        f"[mobaide-agent] This removes the Mobaide agent at {prefix}.\n"
        "  - Its sessions end now, and unsaved work in them is lost.\n"
        "  - Its settings, its workspace list and its list of enrolled devices "
        "are deleted. Your project folders stay.\n"
        "  - This computer stays in your Mobaide account as offline, until you "
        "delete it in the app."
    )
    if not _confirm("Remove the Mobaide agent from this computer?", args.yes):
        _err("[mobaide-agent] Nothing was removed.")
        return EXIT_USAGE
    voice_root = _configured_voice_root(prefix)
    if platform == "win32":
        # First: a started cleanup task can run on the agent's own Python, and
        # this ends every process that runs from the install.
        if not stop_windows_agent(prefix):
            _err(_INSIDE_AGENT_TEXT)
            return EXIT_USAGE
        return _finish_windows(prefix, uninstall(prefix, platform=platform, voice_root=voice_root))
    uninstall(prefix, platform=platform, voice_root=voice_root)
    if platform.startswith("linux"):
        return _finish_linux(prefix)
    return _finish_macos(prefix)


def _refusal(prefix: Path, platform: str) -> str | None:
    """Why the removal could not finish from here, found before it starts."""
    if platform == "win32":
        import ctypes

        if not ctypes.windll.shell32.IsUserAnAdmin():  # type: ignore[attr-defined]
            return (
                "[mobaide-agent] The removal needs administrator rights. Open "
                "PowerShell with 'Run as administrator' and run "
                "'mobaide-agent uninstall' again."
            )
        return None
    if _inside_agent(platform):
        return _INSIDE_AGENT_TEXT
    if platform == "darwin":
        # The service belongs to the owner's login session: root cannot stop it.
        root_for_a_user = os.geteuid() == 0 and prefix.stat().st_uid != 0
        if root_for_a_user or not os.access(prefix, os.W_OK):
            return (
                "[mobaide-agent] Run 'mobaide-agent uninstall' as the user that "
                f"owns {prefix}, without sudo."
            )
        return None
    if not os.access(prefix, os.W_OK):
        return (
            f"[mobaide-agent] You cannot change {prefix}. Run "
            "'sudo mobaide-agent uninstall'."
        )
    if not SYSTEMD_HELPER_PATH_UNIT.exists():
        return (
            "[mobaide-agent] This install has no removal service: an older "
            "installer made it, or its folder name has a space or a quote. "
            "Remove the agent by hand:\n" + _linux_steps(prefix)
        )
    return None


def _inside_agent(platform: str) -> bool:
    if platform.startswith("linux"):
        try:
            cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
        except OSError:
            return False
        return f"/{SYSTEMD_AGENT_UNIT.name}" in cgroup
    running = re.search(r"^\s*pid = (\d+)$", _launchd_job() or "", re.MULTILINE)
    if running is None:
        return False
    listing = _output(["ps", "-axo", "pid=,ppid="]) or ""
    parents = dict(line.split() for line in listing.splitlines() if len(line.split()) == 2)
    pid = str(os.getpid())
    while pid in parents:
        # Removed, so a loop in a listing that changed while ps read it ends.
        pid = parents.pop(pid)
        if pid == running[1]:
            return True
    return False


def _configured_voice_root(prefix: Path) -> Path | None:
    """The voice dir that ``MOBAIDE_VOICE_DIR`` moved, as the agent resolves it."""
    configured = os.environ.get("MOBAIDE_VOICE_DIR")
    if configured is None:
        try:
            configured = parse_env_file(env_path_for_prefix(prefix)).get("MOBAIDE_VOICE_DIR", "")
        except OSError:
            configured = ""
    return prefix / configured.strip() if configured.strip() else None


def _linux_steps(prefix: Path) -> str:
    units = ["mobaide-agent"]
    files = [SYSTEMD_AGENT_UNIT, CLI_SHIM_PATH]
    if SYSTEMD_HELPER_PATH_UNIT.exists():
        units.append(SYSTEMD_HELPER_PATH_UNIT.name)
        files += [SYSTEMD_HELPER_PATH_UNIT, SYSTEMD_HELPER_SERVICE_UNIT, SYSTEMD_HELPER_SCRIPT]
    return (
        f"    sudo systemctl disable --now {' '.join(units)}\n"
        f"    sudo rm -f {' '.join(map(str, files))}\n"
        "    sudo systemctl daemon-reload\n"
        f"    sudo rm -rf {shlex.quote(str(prefix))}"
    )


def _finish_linux(prefix: Path) -> int:
    _out("[mobaide-agent] The removal service stops the agent and deletes its files.")
    deadline = time.monotonic() + _LINUX_WAIT_SECONDS
    # The unit file is the last thing the service deletes.
    while SYSTEMD_AGENT_UNIT.exists():
        if time.monotonic() >= deadline:
            _err(
                "[mobaide-agent] The removal did not finish. Its log: journalctl "
                "-u mobaide-agent-uninstall. To finish by hand:\n" + _linux_steps(prefix)
            )
            return EXIT_INCOMPLETE
        time.sleep(_POLL_SECONDS)
    return _finish_files(prefix)


def _finish_macos(prefix: Path) -> int:
    deadline = time.monotonic() + _MACOS_WAIT_SECONDS
    while _launchd_job() is not None:
        if time.monotonic() >= deadline:
            _err(
                "[mobaide-agent] The agent did not stop. To finish by hand:\n"
                f"    launchctl bootout {_launchd_target()}\n"
                f"    sudo rm -rf {shlex.quote(str(prefix))}"
            )
            return EXIT_INCOMPLETE
        time.sleep(_POLL_SECONDS)
    return _finish_files(prefix)


def _launchd_target() -> str:
    return f"gui/{os.getuid()}/{LAUNCHD_LABEL}"


def _launchd_job() -> str | None:
    """What launchd says about the agent's job. None when it is not loaded."""
    return _output(["launchctl", "print", _launchd_target()])


def _output(cmd: list[str]) -> str | None:
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def _finish_files(prefix: Path) -> int:
    """After the agent has stopped: delete what it wrote on its way out."""
    remove_prefix_entries(prefix)
    left = remaining_entries(prefix)
    if left:
        _err(
            "[mobaide-agent] The agent is stopped, but some of its files could "
            "not be deleted. To delete them, run:\n    sudo rm -rf "
            + " ".join(shlex.quote(str(prefix / name)) for name in left)
        )
        return EXIT_INCOMPLETE
    _removed(prefix)
    leftovers = []
    if cli_shim_is_ours(prefix):
        leftovers.append(f"sudo rm {CLI_SHIM_PATH}")
    if prefix.is_dir() and not any(prefix.iterdir()):
        leftovers.append(f"sudo rmdir {shlex.quote(str(prefix))}")
    if leftovers:
        _out(
            "Only an administrator can delete what is left. To delete it, run:\n    "
            + "\n    ".join(leftovers)
        )
    return EXIT_OK


def _finish_windows(prefix: Path, files_go: bool) -> int:
    if not files_go:
        _err(
            f"[mobaide-agent] The agent is stopped, but its files could not be "
            f"deleted. Delete the folder {prefix} by hand."
        )
        return EXIT_INCOMPLETE
    _out(
        "[mobaide-agent] The Mobaide agent is removed. Windows deletes its files "
        f"in {prefix} in about a minute."
    )
    _out_account()
    return EXIT_OK


def _removed(prefix: Path) -> None:
    _out(f"[mobaide-agent] The Mobaide agent at {prefix} is removed.")
    _out_account()


def _out_account() -> None:
    _out("Delete this computer in the Mobaide app too, if you did not do it yet.")
