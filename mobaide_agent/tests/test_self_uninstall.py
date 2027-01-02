"""Tests for ``mobaide.agent.self_uninstall``.

Every test runs against a fake installed prefix under ``tmp_path``. The
platform branch is chosen through ``uninstall(platform=...)`` and the
external commands go through a recording stand-in for ``_run``, so nothing
here touches a real service manager, home directory or install.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import ctypes
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobaide.acp.restore import ChatRecord, ChatRecordStore
from mobaide.agent import self_uninstall
from mobaide.agent._env_writer import parse_env_file
from mobaide.agent.release_state import ReleaseStateFile
from mobaide.agent.self_uninstall import (
    PREFIX_ENTRIES,
    disarm,
    handle_uninstall_request,
    remove_prefix_entries,
    remove_voice_files,
    uninstall,
)
from mobaide.agent.settings.store import SETTINGS_FILE_NAME
from mobaide.agent.updater import InstallLayout
from mobaide.core.antigravity_auth import KEY_FILE_NAME, KEY_SETTINGS_FILE_NAME
from mobaide.core.terminal_size import TERMINAL_SIZE_FILE_NAME
from mobaide.launcher import __main__ as launcher

_REPO_ROOT = Path(__file__).resolve().parents[2]

_ENV_TEXT = """\
JWT_SECRET_KEY=secret
RELAY_SERVER_URL=wss://relay.example
RELAY_AGENT_ID=agent-42
RELAY_AGENT_TOKEN=tok-secret
"""

_FOREIGN = ("notes.txt", "backups")


def _make_voice_root(root: Path) -> Path:
    """The voice layout: settings, lock, one model and one runtime."""
    (root / "models" / "parakeet").mkdir(parents=True)
    (root / "models" / "parakeet" / "encoder.onnx").write_bytes(b"m")
    (root / "runtime" / "1.12-cp312-linux").mkdir(parents=True)
    (root / "runtime" / "1.12-cp312-linux" / "sherpa.so").write_bytes(b"r")
    (root / "settings.json").write_text('{"enabled": true}', encoding="utf-8")
    (root / ".lock").write_text("", encoding="utf-8")
    return root


def _make_install(prefix: Path) -> Path:
    """Lay out the entries a real install has, plus files the user put in
    the same directory that uninstall must leave alone."""
    venv_python = prefix / "releases" / "0.9.0" / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("", encoding="utf-8")
    (prefix / "trust").mkdir()
    (prefix / "trust" / "central_server.pub").write_text("k", encoding="utf-8")
    (prefix / "mobaide_agent").mkdir()
    (prefix / "mobaide_agent" / ".env").write_text(_ENV_TEXT, encoding="utf-8")
    (prefix / "run").mkdir()
    (prefix / "run" / "pending_pairing.json").write_text("{}", encoding="utf-8")
    (prefix / "state").mkdir()
    (prefix / "logs").mkdir()
    (prefix / "logs" / "agent.log").write_text("x", encoding="utf-8")
    (prefix / "bin").mkdir()
    (prefix / "bin" / "mobaide-agent-launcher.sh").write_text(
        "#!/bin/sh\nexec python -m mobaide\n", encoding="utf-8"
    )
    (prefix / "current_version").write_text("0.9.0", encoding="utf-8")
    (prefix / ".boot_journal").write_text("", encoding="utf-8")
    (prefix / "users.json").write_text("[]", encoding="utf-8")
    (prefix / "junie-trusted-folders.json").write_text(
        '{"folders": ["/home/me/app"]}', encoding="utf-8"
    )
    (prefix / "autoscan_templates.json").write_text("[]", encoding="utf-8")
    (prefix / "autoscan_templates.json.bak").write_text("{not json", encoding="utf-8")
    # Named by the modules that write them, so a renamed state file that
    # PREFIX_ENTRIES misses shows up here.
    (prefix / SETTINGS_FILE_NAME).write_text("{}", encoding="utf-8")
    (prefix / TERMINAL_SIZE_FILE_NAME).write_text(
        '{"rows": 40, "cols": 120}', encoding="utf-8"
    )
    (prefix / KEY_FILE_NAME).write_text("AIza-test-key\n", encoding="utf-8")
    (prefix / KEY_SETTINGS_FILE_NAME).write_text(
        '{"modelProvider": "gemini"}', encoding="utf-8"
    )
    (prefix / "secure_channel").mkdir()
    (prefix / "secure_channel" / "agent_key.json").write_text("{}", encoding="utf-8")
    _make_voice_root(prefix / "voice")
    (prefix / "notes.txt").write_text("mine", encoding="utf-8")
    (prefix / "backups").mkdir()
    (prefix / "backups" / "keep.tar").write_text("mine", encoding="utf-8")
    return prefix


@pytest.fixture
def prefix(tmp_path) -> Path:
    return _make_install(tmp_path / "mobaide")


@pytest.fixture
def commands(monkeypatch) -> list[list[str]]:
    """Record every external command instead of running it; rc 0."""
    calls: list[list[str]] = []

    def fake_run(cmd: list[str]) -> int:
        calls.append(cmd)
        return 0

    monkeypatch.setattr(self_uninstall, "_run", fake_run)
    return calls


@pytest.fixture
def no_systemd_helper(monkeypatch, tmp_path):
    monkeypatch.setattr(
        self_uninstall, "SYSTEMD_HELPER_PATH_UNIT", tmp_path / "absent.path"
    )


def _remaining(prefix: Path) -> set[str]:
    return {p.name for p in prefix.iterdir()}


class TestDisarm:
    def test_blanks_relay_credentials_and_keeps_other_keys(self, prefix):
        disarm(prefix)

        env = parse_env_file(prefix / "mobaide_agent" / ".env")
        assert env["RELAY_AGENT_ID"] == ""
        assert env["RELAY_AGENT_TOKEN"] == ""
        assert env["RELAY_SERVER_URL"] == "wss://relay.example"
        assert env["JWT_SECRET_KEY"] == "secret"

    def test_clears_pending_pairing(self, prefix):
        disarm(prefix)

        assert not (prefix / "run" / "pending_pairing.json").exists()


class TestRemovePrefixEntries:
    def test_removes_known_entries_and_keeps_foreign_ones(self, prefix):
        remove_prefix_entries(prefix)

        assert _remaining(prefix) == set(_FOREIGN)
        assert (prefix / "backups" / "keep.tar").read_text() == "mine"

    def test_removes_the_prefix_when_only_known_entries_were_there(
        self, prefix
    ):
        for name in _FOREIGN:
            target = prefix / name
            if target.is_dir():
                (target / "keep.tar").unlink()
                target.rmdir()
            else:
                target.unlink()

        remove_prefix_entries(prefix)

        assert not prefix.exists()

    def test_rollback_record_does_not_keep_the_prefix_alive(self, prefix):
        """A crash-loop rollback leaves the launcher's record, and an
        interrupted write its temp file; neither may survive uninstall."""
        for name in _FOREIGN:
            target = prefix / name
            if target.is_dir():
                (target / "keep.tar").unlink()
                target.rmdir()
            else:
                target.unlink()
        launcher._write_rolled_back_from(prefix, "0.9.0")
        (prefix / (launcher.ROLLED_BACK_FROM_NAME + ".tmp")).write_text(
            "0.9.1", encoding="utf-8"
        )

        remove_prefix_entries(prefix)

        assert not prefix.exists()

    def test_late_write_of_the_release_state_does_not_bring_run_back(self, prefix):
        """On macOS the agent deletes the files first and gets its stop signal
        last, and the 10 minutes of the release trial can end in between."""
        launcher._write_release_state(
            prefix, launcher._ReleaseState("0.9.0", pending=True)
        )
        state_file = InstallLayout(prefix).release_state_file
        state_file.with_suffix(".json.tmp").write_text("{", encoding="utf-8")

        remove_prefix_entries(prefix)
        agent = ReleaseStateFile(state_file, "0.9.0")
        agent.mark_proven()
        agent.clear_pending()

        assert _remaining(prefix) == set(_FOREIGN)

    def test_keep_spares_the_entry_and_the_prefix(self, prefix):
        for name in _FOREIGN:
            target = prefix / name
            if target.is_dir():
                (target / "keep.tar").unlink()
                target.rmdir()
            else:
                target.unlink()

        remove_prefix_entries(prefix, keep=frozenset({"bin"}))

        assert _remaining(prefix) == {"bin"}

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
    def test_symlinked_entry_is_unlinked_without_following_it(
        self, tmp_path
    ):
        prefix = tmp_path / "mobaide"
        prefix.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "precious").write_text("x", encoding="utf-8")
        (prefix / "releases").symlink_to(elsewhere, target_is_directory=True)

        remove_prefix_entries(prefix)

        assert not prefix.exists()
        assert (elsewhere / "precious").read_text() == "x"


class TestRemoveVoiceFiles:
    def test_removes_the_voice_dirs_under_the_prefix(self, prefix):
        _make_voice_root(prefix / "voice-fake")

        remove_voice_files(prefix)

        assert not (prefix / "voice").exists()
        assert not (prefix / "voice-fake").exists()
        assert (prefix / "releases" / "0.9.0").is_dir()
        assert (prefix / "notes.txt").exists()

    def test_custom_root_loses_only_the_voice_layout(self, prefix, tmp_path):
        root = _make_voice_root(tmp_path / "models-disk" / "mobaide-voice")
        (root / "README").write_text("mine", encoding="utf-8")

        remove_voice_files(prefix, root)

        assert {p.name for p in root.iterdir()} == {"README"}
        assert not (prefix / "voice").exists()

    def test_custom_root_left_empty_is_removed(self, prefix, tmp_path):
        root = _make_voice_root(tmp_path / "mobaide-voice")

        remove_voice_files(prefix, root)

        assert not root.exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
    def test_symlinked_voice_dir_clears_its_target_and_keeps_the_rest(
        self, prefix, tmp_path
    ):
        import shutil

        shutil.rmtree(prefix / "voice")
        target = _make_voice_root(tmp_path / "big-disk" / "voice")
        (target / "README").write_text("mine", encoding="utf-8")
        (prefix / "voice").symlink_to(target, target_is_directory=True)

        remove_voice_files(prefix)

        assert {p.name for p in target.iterdir()} == {"README"}
        # The link itself goes with the other prefix entries.
        assert (prefix / "voice").is_symlink()
        remove_prefix_entries(prefix)
        assert not (prefix / "voice").exists()
        assert (target / "README").read_text() == "mine"

    def test_failure_does_not_stop_the_uninstall(
        self, prefix, no_systemd_helper, monkeypatch, commands
    ):
        def boom(_prefix: Path, _root: Path | None = None) -> None:
            raise RuntimeError("voice gone wrong")

        monkeypatch.setattr(self_uninstall, "remove_voice_files", boom)

        uninstall(prefix, platform="linux")

        # The prefix entries still list the voice dir.
        assert _remaining(prefix) == {"bin", *_FOREIGN}


def _make_cursor_cleanup_dir(prefix: Path) -> Path:
    """The Cursor settings folder of the transcript cleanup: the copy of the
    user's Cursor settings and the chat of the last run."""
    folder = prefix / "voice-cleanup-cursor"
    (folder / "chats" / "a1b2" / "last-run").mkdir(parents=True)
    (folder / "chats" / "a1b2" / "last-run" / "store.db").write_bytes(b"history")
    (folder / "cli-config.json").write_text(
        '{"privacyCache": {"ghostMode": true}}', encoding="utf-8"
    )
    return folder


class TestRemoveCursorCleanupDir:
    def test_agent_deletes_it_where_the_root_helper_takes_over(
        self, prefix, tmp_path, monkeypatch, commands
    ):
        # A helper written by an older install.sh does not list the folder.
        helper = tmp_path / "mobaide-agent-uninstall.path"
        helper.write_text("", encoding="utf-8")
        monkeypatch.setattr(self_uninstall, "SYSTEMD_HELPER_PATH_UNIT", helper)
        folder = _make_cursor_cleanup_dir(prefix)

        uninstall(prefix, platform="linux")

        assert not folder.exists()
        # The rest of the install is still the helper's to delete.
        assert (prefix / "run" / "uninstall-requested").is_file()
        assert (prefix / "releases" / "0.9.0").is_dir()
        assert (prefix / "notes.txt").exists()

    def test_failure_does_not_stop_the_uninstall(
        self, prefix, no_systemd_helper, monkeypatch, commands
    ):
        folder = _make_cursor_cleanup_dir(prefix)
        remove_tree = self_uninstall.remove_tree

        def boom(path: Path) -> bool:
            if path == folder:
                raise RuntimeError("cursor folder gone wrong")
            return remove_tree(path)

        monkeypatch.setattr(self_uninstall, "remove_tree", boom)

        uninstall(prefix, platform="linux")

        # The prefix entries still list the folder.
        assert _remaining(prefix) == {"bin", *_FOREIGN}


class TestInstallShHelper:
    def test_helper_deletes_exactly_the_prefix_entries(self):
        """The root helper ``install.sh`` writes repeats PREFIX_ENTRIES."""
        text = (_REPO_ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
        start = text.index("rm -rf --one-file-system -- ")
        command: list[str] = []
        for line in text[start:].splitlines():
            command.append(line)
            if not line.rstrip().endswith("\\\\"):
                break
        words = " ".join(command).replace("\\\\", " ").split()

        assert words[:3] == ["rm", "-rf", "--one-file-system"]
        assert tuple(words[4:]) == PREFIX_ENTRIES
        # What the agent leaves to the helper, the helper has to delete.
        assert self_uninstall._EVERY_HELPER_DELETES <= set(words[4:])

    def test_cli_shim_path_and_marker_match_install_sh(self):
        """install.sh writes the shim the agent removes on macOS."""
        text = (_REPO_ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")

        assert re.findall(r'^CLI_SHIM_PATH="(.*)"$', text, re.M) == [
            self_uninstall.CLI_SHIM_PATH.as_posix()
        ]
        assert re.findall(r'^CLI_SHIM_MARKER="(.*)"$', text, re.M) == [
            self_uninstall.CLI_SHIM_MARKER
        ]


def _cli_shim_text(prefix: Path) -> str:
    """The head of the shim install.sh writes for ``prefix``."""
    return (
        "#!/bin/sh\n"
        f"# {self_uninstall.CLI_SHIM_MARKER}, written by the Mobaide agent "
        "installer.\n"
        f"default_prefix='{prefix}'\n"
        "run_user='mobaide'\n"
    )


@pytest.fixture
def cli_shim(tmp_path, monkeypatch) -> Path:
    """Move /usr/local/bin/mobaide-agent under tmp_path."""
    shim = tmp_path / "usr-local-bin" / "mobaide-agent"
    shim.parent.mkdir()
    monkeypatch.setattr(self_uninstall, "CLI_SHIM_PATH", shim)
    return shim


class TestRemoveCliShim:
    def test_removes_the_shim_written_for_this_install(self, prefix, cli_shim):
        cli_shim.write_text(_cli_shim_text(prefix), encoding="utf-8")

        self_uninstall._remove_cli_shim(prefix)

        assert not cli_shim.exists()

    def test_keeps_a_command_the_installer_did_not_write(self, prefix, cli_shim):
        foreign = f"#!/bin/sh\nexec {prefix}/releases/0.9.0/venv/bin/mobaide-agent\n"
        cli_shim.write_text(foreign, encoding="utf-8")

        self_uninstall._remove_cli_shim(prefix)

        assert cli_shim.read_text(encoding="utf-8") == foreign

    def test_keeps_the_shim_of_another_install(self, prefix, cli_shim, tmp_path):
        other = _cli_shim_text(tmp_path / "other-prefix")
        cli_shim.write_text(other, encoding="utf-8")

        self_uninstall._remove_cli_shim(prefix)

        assert cli_shim.read_text(encoding="utf-8") == other

    def test_root_owned_shim_is_left_without_failing(
        self, prefix, cli_shim, monkeypatch
    ):
        cli_shim.write_text(_cli_shim_text(prefix), encoding="utf-8")
        real_unlink = Path.unlink

        def refuse_shim(self, *args, **kwargs):
            if self == cli_shim:
                raise PermissionError("/usr/local/bin is root-owned")
            return real_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", refuse_shim)

        self_uninstall._remove_cli_shim(prefix)

        assert cli_shim.exists()


class TestUninstallLinux:
    def test_helper_unit_present_leaves_it_the_install_and_drops_the_marker(
        self, prefix, tmp_path, monkeypatch, commands
    ):
        helper = tmp_path / "mobaide-agent-uninstall.path"
        helper.write_text("", encoding="utf-8")
        monkeypatch.setattr(self_uninstall, "SYSTEMD_HELPER_PATH_UNIT", helper)

        assert uninstall(prefix, platform="linux") is True

        assert (prefix / "run" / "uninstall-requested").is_file()
        # What the helper of an older install.sh does not delete is gone; the
        # agent still runs from the rest.
        assert _remaining(prefix) == {
            "releases", "trust", "mobaide_agent", "run", "state", "logs", "bin",
            "current_version", ".boot_journal", "users.json", *_FOREIGN,
        }
        assert (prefix / "releases" / "0.9.0").is_dir()
        assert parse_env_file(prefix / "mobaide_agent" / ".env")[
            "RELAY_AGENT_TOKEN"
        ] == ""
        assert commands == []

    def test_the_marker_comes_after_the_agents_own_deletions(
        self, prefix, tmp_path, monkeypatch, commands
    ):
        # The marker makes the helper stop this process.
        helper = tmp_path / "mobaide-agent-uninstall.path"
        helper.write_text("", encoding="utf-8")
        monkeypatch.setattr(self_uninstall, "SYSTEMD_HELPER_PATH_UNIT", helper)
        real_touch = Path.touch
        left_at_the_marker: list[bool] = []

        def touch(path: Path, *args, **kwargs) -> None:
            if path.name == "uninstall-requested":
                left_at_the_marker.append((prefix / "secure_channel").exists())
            real_touch(path, *args, **kwargs)

        monkeypatch.setattr(Path, "touch", touch)

        uninstall(prefix, platform="linux")

        assert left_at_the_marker == [False]

    def test_fallback_stubs_the_launcher_and_removes_the_rest(
        self, prefix, no_systemd_helper, commands
    ):
        assert uninstall(prefix, platform="linux") is False

        assert _remaining(prefix) == {"bin", *_FOREIGN}
        launcher = prefix / "bin" / "mobaide-agent-launcher.sh"
        body = launcher.read_text(encoding="utf-8")
        assert body.rstrip().splitlines()[-1] == "exit 0"
        assert "exec python" not in body
        if sys.platform != "win32":
            assert launcher.stat().st_mode & 0o111
        assert commands == []

    @pytest.mark.skipif(sys.platform == "win32", reason="runs the POSIX stub")
    def test_fallback_stub_exits_zero(self, prefix, no_systemd_helper, commands):
        uninstall(prefix, platform="linux")

        result = subprocess.run(
            ["/bin/sh", str(prefix / "bin" / "mobaide-agent-launcher.sh")],
            capture_output=True,
            timeout=10,
        )
        assert result.returncode == 0

    def test_unwritable_marker_falls_back_to_stub_and_removal(
        self, prefix, tmp_path, monkeypatch, commands
    ):
        helper = tmp_path / "mobaide-agent-uninstall.path"
        helper.write_text("", encoding="utf-8")
        monkeypatch.setattr(self_uninstall, "SYSTEMD_HELPER_PATH_UNIT", helper)
        marker = prefix / "run" / "uninstall-requested"
        real_touch = Path.touch

        def refuse_marker(self, *args, **kwargs):
            if self == marker:
                raise PermissionError("run/ is read-only")
            return real_touch(self, *args, **kwargs)

        monkeypatch.setattr(Path, "touch", refuse_marker)

        uninstall(prefix, platform="linux")

        assert _remaining(prefix) == {"bin", *_FOREIGN}
        body = (prefix / "bin" / "mobaide-agent-launcher.sh").read_text(
            encoding="utf-8"
        )
        assert body.rstrip().splitlines()[-1] == "exit 0"
        assert commands == []

    def test_unwritable_launcher_still_removes_the_rest(
        self, prefix, no_systemd_helper, monkeypatch, commands
    ):
        launcher = prefix / "bin" / "mobaide-agent-launcher.sh"
        real_write_text = Path.write_text

        def refuse_launcher(self, *args, **kwargs):
            if self == launcher:
                raise PermissionError("launcher is read-only")
            return real_write_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", refuse_launcher)

        uninstall(prefix, platform="linux")

        assert _remaining(prefix) == {"bin", *_FOREIGN}
        assert "exec python" in launcher.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="needs the pwd module")
@pytest.mark.usefixtures("cli_shim")
class TestUninstallMacos:
    @pytest.fixture
    def home(self, tmp_path, monkeypatch) -> Path:
        import pwd

        home = tmp_path / "home"
        agents_dir = home / "Library" / "LaunchAgents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "com.mobaide.agent.plist").write_text("<plist/>")
        (agents_dir / "com.example.other.plist").write_text("<plist/>")
        monkeypatch.setattr(
            pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home))
        )
        return home

    def test_removes_plist_and_install_then_boots_out_last(
        self, prefix, home, monkeypatch
    ):
        import os

        agents_dir = home / "Library" / "LaunchAgents"
        seen: list[tuple[list[str], bool, set[str]]] = []

        def fake_run(cmd: list[str]) -> int:
            seen.append((
                cmd,
                (agents_dir / "com.mobaide.agent.plist").exists(),
                _remaining(prefix),
            ))
            return 0

        monkeypatch.setattr(self_uninstall, "_run", fake_run)

        uninstall(prefix, platform="darwin")

        assert len(seen) == 1
        cmd, plist_present, remaining = seen[0]
        assert cmd == ["launchctl", "bootout", f"gui/{os.getuid()}/com.mobaide.agent"]
        # bootout kills this process, so everything else is already gone.
        assert plist_present is False
        assert remaining == set(_FOREIGN)
        assert (agents_dir / "com.example.other.plist").exists()

    def test_failed_bootout_falls_back_to_launchctl_remove(
        self, prefix, home, monkeypatch
    ):
        import os

        calls: list[list[str]] = []

        def fake_run(cmd: list[str]) -> int:
            calls.append(cmd)
            return 5 if cmd[1] == "bootout" else 0

        monkeypatch.setattr(self_uninstall, "_run", fake_run)

        uninstall(prefix, platform="darwin")

        assert calls == [
            ["launchctl", "bootout", f"gui/{os.getuid()}/com.mobaide.agent"],
            ["launchctl", "remove", "com.mobaide.agent"],
        ]

    def test_failed_disarm_still_removes_the_install_and_boots_out(
        self, prefix, home, monkeypatch, commands
    ):
        def broken_disarm(_prefix: Path) -> None:
            raise PermissionError(".env is read-only")

        monkeypatch.setattr(self_uninstall, "disarm", broken_disarm)

        uninstall(prefix, platform="darwin")

        assert [c[:2] for c in commands] == [["launchctl", "bootout"]]
        assert _remaining(prefix) == set(_FOREIGN)
        assert not (
            home / "Library" / "LaunchAgents" / "com.mobaide.agent.plist"
        ).exists()

    def test_failed_file_removal_still_boots_out(
        self, prefix, home, monkeypatch, commands
    ):
        def broken(_prefix: Path, **_kwargs) -> None:
            raise RuntimeError("unexpected")

        monkeypatch.setattr(self_uninstall, "remove_prefix_entries", broken)

        assert uninstall(prefix, platform="darwin") is False

        assert [c[:2] for c in commands] == [["launchctl", "bootout"]]

    def test_an_entry_that_cannot_be_deleted_is_reported(
        self, prefix, home, monkeypatch, commands
    ):
        monkeypatch.setattr(self_uninstall, "remove_prefix_entries", lambda *_a, **_k: None)

        assert uninstall(prefix, platform="darwin") is False

    def test_removes_the_cli_shim_before_booting_out(
        self, prefix, home, cli_shim, monkeypatch
    ):
        cli_shim.write_text(_cli_shim_text(prefix), encoding="utf-8")
        shim_present: list[bool] = []

        def fake_run(cmd: list[str]) -> int:
            shim_present.append(cli_shim.exists())
            return 0

        monkeypatch.setattr(self_uninstall, "_run", fake_run)

        uninstall(prefix, platform="darwin")

        assert shim_present == [False]


class TestUninstallWindows:
    @pytest.fixture
    def base_python(self, tmp_path, monkeypatch) -> Path:
        python = tmp_path / "Python312" / "pythonw.exe"
        monkeypatch.setattr(self_uninstall, "_base_pythonw", lambda: python)
        return python

    @pytest.fixture(autouse=True)
    def path_entries(self, monkeypatch) -> list[Path]:
        """Record PATH cleanups instead of editing the real user PATH."""
        removed: list[Path] = []
        monkeypatch.setattr(
            self_uninstall, "_remove_user_path_entry", removed.append
        )
        return removed

    def test_takes_the_cli_directory_off_the_user_path(
        self, prefix, base_python, commands, path_entries
    ):
        uninstall(prefix, platform="win32")

        assert path_entries == [prefix / "bin"]

    def test_registers_runs_cleanup_task_then_deletes_agent_task(
        self, prefix, base_python, commands
    ):
        assert uninstall(prefix, platform="win32") is True

        script = prefix / "uninstall_cleanup.py"
        assert script.is_file()
        create, run, delete = commands
        assert create[:3] == ["schtasks.exe", "/Create", "/TN"]
        assert create[3] == "MobaideAgentCleanup"
        # Elevated task: the script sits in the admin-only prefix, never
        # %TEMP%, and runs isolated so no planted module beside it loads.
        assert create[create.index("/TR") + 1] == f'"{base_python}" -I "{script}"'
        assert create[create.index("/RL") + 1] == "HIGHEST"
        assert run == ["schtasks.exe", "/Run", "/TN", "MobaideAgentCleanup"]
        assert delete == ["schtasks.exe", "/Delete", "/TN", "MobaideAgent", "/F"]
        # The running venv is locked; the cleanup task deletes it later.
        assert (prefix / "releases" / "0.9.0").is_dir()
        assert parse_env_file(prefix / "mobaide_agent" / ".env")[
            "RELAY_AGENT_TOKEN"
        ] == ""

    def test_cleanup_script_is_valid_python_targeting_the_prefix(
        self, prefix, base_python, commands
    ):
        uninstall(prefix, platform="win32")

        source = (prefix / "uninstall_cleanup.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        literals = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "prefix"
        }
        assert literals == {"prefix": str(prefix)}
        assert repr(PREFIX_ENTRIES) in source
        assert "'MobaideAgentCleanup'" in source

    def test_cleanup_script_deletes_itself_and_then_the_emptied_prefix(
        self, prefix, base_python, commands, monkeypatch
    ):
        for name in _FOREIGN:
            target = prefix / name
            if target.is_dir():
                (target / "keep.tar").unlink()
                target.rmdir()
            else:
                target.unlink()
        uninstall(prefix, platform="win32")
        script = prefix / "uninstall_cleanup.py"
        task_commands: list[list[str]] = []
        monkeypatch.setattr(
            subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False
        )
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda cmd, **kwargs: task_commands.append(cmd),
        )

        def no_sleep(_seconds: float) -> None:
            raise AssertionError("cleanup retried although nothing was locked")

        monkeypatch.setattr(time, "sleep", no_sleep)

        exec(
            compile(script.read_text(encoding="utf-8"), str(script), "exec"),
            {"__file__": str(script), "__name__": "__main__"},
        )

        assert task_commands == [
            ["schtasks.exe", "/Delete", "/TN", "MobaideAgentCleanup", "/F"]
        ]
        assert not prefix.exists()

    def test_cleanup_script_leaves_foreign_files_and_the_prefix(
        self, prefix, base_python, commands, monkeypatch
    ):
        uninstall(prefix, platform="win32")
        script = prefix / "uninstall_cleanup.py"
        monkeypatch.setattr(
            subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False
        )
        monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: None)

        exec(
            compile(script.read_text(encoding="utf-8"), str(script), "exec"),
            {"__file__": str(script), "__name__": "__main__"},
        )

        assert _remaining(prefix) == set(_FOREIGN)

    @pytest.mark.parametrize(
        "folder", ["mobaide", "100%mobaide"], ids=["prefix", "prefix-with-percent"],
    )
    def test_cleanup_script_leaves_its_own_python_to_cmd_after_it_exits(
        self, tmp_path, base_python, commands, monkeypatch, folder
    ):
        """On the agent's own Python the cleanup task runs on a tree under
        ``<prefix>\\python``, whose files stay locked while it runs. The
        script removes every other entry without waiting on them, deletes the
        task and itself, and starts a cmd.exe that removes that folder and the
        prefix once it has exited. A prefix with ``%`` is not handed to
        cmd.exe, which would expand it into another path."""
        prefix = _make_install(tmp_path / folder)
        for name in _FOREIGN:
            target = prefix / name
            if target.is_dir():
                (target / "keep.tar").unlink()
                target.rmdir()
            else:
                target.unlink()
        own_python = prefix / "python" / "cpython-3.13.18+20261124"
        (own_python / "Lib").mkdir(parents=True)
        (own_python / "pythonw.exe").write_text("", encoding="utf-8")
        uninstall(prefix, platform="win32")
        script = prefix / "uninstall_cleanup.py"
        task_commands: list[list[str]] = []
        started: list[str] = []
        monkeypatch.setattr(
            subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False
        )
        monkeypatch.setattr(
            subprocess, "run", lambda cmd, **kwargs: task_commands.append(cmd)
        )
        monkeypatch.setattr(
            subprocess, "Popen", lambda cmd, **kwargs: started.append(cmd)
        )
        def get_system_directory(buf, size: int) -> int:
            buf.value = r"C:\Windows\System32"
            return len(buf.value)

        monkeypatch.setattr(
            ctypes,
            "windll",
            SimpleNamespace(
                kernel32=SimpleNamespace(GetSystemDirectoryW=get_system_directory)
            ),
            raising=False,
        )
        monkeypatch.setattr(sys, "base_prefix", str(own_python))

        def no_sleep(_seconds: float) -> None:
            raise AssertionError("cleanup waited on the interpreter's own files")

        monkeypatch.setattr(time, "sleep", no_sleep)

        exec(
            compile(script.read_text(encoding="utf-8"), str(script), "exec"),
            {"__file__": str(script), "__name__": "__main__"},
        )

        assert _remaining(prefix) == {"python"}
        assert (own_python / "pythonw.exe").is_file()
        assert task_commands == [
            ["schtasks.exe", "/Delete", "/TN", "MobaideAgentCleanup", "/F"]
        ]
        if folder == "100%mobaide":
            assert started == []
            return
        [command] = started
        system = r"C:\Windows\System32"
        remove_python = f'rmdir /s /q "{os.path.join(str(prefix), "python")}"'
        assert command.startswith(f'"{os.path.join(system, "cmd.exe")}" /d /v:off /s /c "')
        assert -1 < command.find("PING.EXE") < command.find(remove_python)
        assert command.endswith(f' & rmdir "{prefix}""')

    @pytest.mark.parametrize(
        "reported, system",
        [(r"D:\Win\System32", r"D:\Win\System32"), (None, r"C:\Windows\System32")],
        ids=["system-directory", "no-answer"],
    )
    def test_cleanup_script_starts_cmd_from_the_system_directory_not_systemroot(
        self, tmp_path, base_python, commands, monkeypatch, reported, system
    ):
        """The cleanup task runs elevated with the user's environment, which
        unelevated programs can change, so cmd.exe and PING.EXE come from the
        system directory Windows reports, never from %SystemRoot%. cmd.exe
        runs no AutoRun command (/d) and expands no ``!`` in paths (/v:off)."""
        prefix = _make_install(tmp_path / "mobaide")
        own_python = prefix / "python" / "cpython-3.13.18+20261124"
        own_python.mkdir(parents=True)
        uninstall(prefix, platform="win32")
        script = prefix / "uninstall_cleanup.py"
        started: list[str] = []

        def get_system_directory(buf, size: int) -> int:
            if reported is None:
                return 0
            buf.value = reported
            return len(reported)

        monkeypatch.setattr(
            ctypes,
            "windll",
            SimpleNamespace(
                kernel32=SimpleNamespace(GetSystemDirectoryW=get_system_directory)
            ),
            raising=False,
        )
        monkeypatch.setattr(
            subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False
        )
        monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: None)
        monkeypatch.setattr(
            subprocess, "Popen", lambda cmd, **kwargs: started.append(cmd)
        )
        monkeypatch.setattr(time, "sleep", lambda _seconds: None)
        planted = str(tmp_path / "planted")
        monkeypatch.setenv("SystemRoot", planted)
        monkeypatch.setattr(sys, "base_prefix", str(own_python))

        exec(
            compile(script.read_text(encoding="utf-8"), str(script), "exec"),
            {"__file__": str(script), "__name__": "__main__"},
        )

        [command] = started
        assert command.startswith(
            f'"{os.path.join(system, "cmd.exe")}" /d /v:off /s /c "'
        )
        assert f'"{os.path.join(system, "PING.EXE")}" -n 6' in command
        assert planted not in command

    def test_failed_task_registration_skips_run_but_still_deletes_agent_task(
        self, prefix, base_python, monkeypatch
    ):
        calls: list[list[str]] = []

        def fake_run(cmd: list[str]) -> int:
            calls.append(cmd)
            return 1 if "/Create" in cmd else 0

        monkeypatch.setattr(self_uninstall, "_run", fake_run)

        assert uninstall(prefix, platform="win32") is False

        assert [c[1] for c in calls] == ["/Create", "/Delete"]
        assert calls[-1][3] == "MobaideAgent"

    def test_unwritable_cleanup_script_skips_the_task_but_deletes_agent_task(
        self, prefix, base_python, monkeypatch, commands
    ):
        script = prefix / "uninstall_cleanup.py"
        real_write_text = Path.write_text

        def refuse_script(self, *args, **kwargs):
            if self == script:
                raise PermissionError("prefix is read-only")
            return real_write_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", refuse_script)

        uninstall(prefix, platform="win32")

        assert commands == [
            ["schtasks.exe", "/Delete", "/TN", "MobaideAgent", "/F"]
        ]
        assert not script.exists()

    def test_no_interpreter_outside_prefix_only_deletes_agent_task(
        self, prefix, monkeypatch, commands
    ):
        monkeypatch.setattr(self_uninstall, "_base_pythonw", lambda: None)

        assert uninstall(prefix, platform="win32") is False

        assert commands == [
            ["schtasks.exe", "/Delete", "/TN", "MobaideAgent", "/F"]
        ]
        assert not (prefix / "uninstall_cleanup.py").exists()


class _FakeWinreg:
    """The slice of ``winreg`` that ``_remove_user_path_entry`` uses, backed
    by one in-memory key, so no test reaches the real registry."""

    HKEY_CURRENT_USER = "HKCU"
    KEY_QUERY_VALUE = 0x1
    KEY_SET_VALUE = 0x2
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self, path: tuple[str, int] | None) -> None:
        self.values: dict[str, tuple[str, int]] = {}
        if path is not None:
            self.values["Path"] = path
        self.opened: list[tuple[str, str]] = []
        self.writes = 0

    def OpenKey(self, root, sub_key, reserved, access):
        self.opened.append((root, sub_key))
        return contextlib.nullcontext(sub_key)

    def QueryValueEx(self, key, name):
        try:
            return self.values[name]
        except KeyError:
            raise FileNotFoundError(name) from None

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = (value, kind)
        self.writes += 1


_CLI_DIR = Path(r"C:\Program Files\MobaideAgent\bin")


class TestRemoveUserPathEntry:
    @pytest.fixture
    def broadcasts(self, monkeypatch) -> list[None]:
        sent: list[None] = []
        monkeypatch.setattr(
            self_uninstall, "_broadcast_environment_change",
            lambda: sent.append(None),
        )
        return sent

    @staticmethod
    def _registry(monkeypatch, path: tuple[str, int] | None) -> _FakeWinreg:
        fake = _FakeWinreg(path)
        monkeypatch.setitem(sys.modules, "winreg", fake)
        return fake

    def test_drops_the_entry_and_writes_the_rest_back_verbatim(
        self, monkeypatch, broadcasts
    ):
        registry = self._registry(monkeypatch, (
            r"%USERPROFILE%\bin;C:\Tools;;C:\Program Files\MobaideAgent\bin;D:\x",
            _FakeWinreg.REG_EXPAND_SZ,
        ))

        self_uninstall._remove_user_path_entry(_CLI_DIR)

        assert registry.opened == [("HKCU", "Environment")]
        assert registry.values["Path"] == (
            r"%USERPROFILE%\bin;C:\Tools;;D:\x", _FakeWinreg.REG_EXPAND_SZ
        )
        assert broadcasts == [None]

    @pytest.mark.parametrize(
        "entry",
        [
            r"c:\program files\mobaideagent\BIN" "\\",
            r'"C:\Program Files\MobaideAgent\bin"',
            "C:/Program Files/MobaideAgent/bin",
            r"%MOBAIDE_TEST_ROOT%\bin",
        ],
        ids=["case-and-trailing-slash", "quoted", "forward-slashes", "env-var"],
    )
    def test_matches_the_entry_however_it_is_spelled(
        self, monkeypatch, broadcasts, entry
    ):
        monkeypatch.setenv("MOBAIDE_TEST_ROOT", r"C:\Program Files\MobaideAgent")
        registry = self._registry(
            monkeypatch, (rf"C:\Tools;{entry}", _FakeWinreg.REG_SZ)
        )

        self_uninstall._remove_user_path_entry(_CLI_DIR)

        assert registry.values["Path"] == (r"C:\Tools", _FakeWinreg.REG_SZ)

    def test_path_without_the_entry_is_not_rewritten(self, monkeypatch, broadcasts):
        raw = r"C:\Program Files\MobaideAgent;C:\Program Files\MobaideAgent\bin2"
        registry = self._registry(monkeypatch, (raw, _FakeWinreg.REG_EXPAND_SZ))

        self_uninstall._remove_user_path_entry(_CLI_DIR)

        assert registry.writes == 0
        assert registry.values["Path"] == (raw, _FakeWinreg.REG_EXPAND_SZ)
        assert broadcasts == []


class TestBasePythonw:
    def test_prefers_pythonw_next_to_the_base_interpreter(
        self, tmp_path, monkeypatch
    ):
        base = tmp_path / "Python312"
        base.mkdir()
        (base / "python.exe").write_text("")
        (base / "pythonw.exe").write_text("")
        monkeypatch.setattr(
            sys, "_base_executable", str(base / "python.exe"), raising=False
        )

        assert self_uninstall._base_pythonw() == base / "pythonw.exe"

    def test_interpreter_inside_the_prefix_is_accepted(
        self, tmp_path, monkeypatch
    ):
        prefix = tmp_path / "mobaide"
        base_scripts = prefix / "python" / "cpython-3.13.18"
        base_scripts.mkdir(parents=True)
        (base_scripts / "python.exe").write_text("")
        (base_scripts / "pythonw.exe").write_text("")
        monkeypatch.setattr(
            sys, "_base_executable", str(base_scripts / "python.exe"), raising=False
        )

        assert self_uninstall._base_pythonw() == base_scripts / "pythonw.exe"


class TestRun:
    def test_timeout_is_reported_not_raised(self, monkeypatch):
        def fake_subprocess_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

        monkeypatch.setattr(self_uninstall.subprocess, "run", fake_subprocess_run)

        assert self_uninstall._run(["launchctl", "bootout", "x"]) == -1

    def test_missing_binary_is_reported_not_raised(self, monkeypatch):
        def fake_subprocess_run(cmd, **kwargs):
            raise FileNotFoundError(cmd[0])

        monkeypatch.setattr(self_uninstall.subprocess, "run", fake_subprocess_run)

        assert self_uninstall._run(["schtasks.exe", "/Run"]) == -1


class TestHandleUninstallRequest:
    @pytest.fixture(autouse=True)
    def _immediate_exit(self, monkeypatch):
        monkeypatch.setattr(self_uninstall, "_EXIT_DELAY_S", 0)

    @staticmethod
    async def _drain_loop() -> None:
        for _ in range(3):
            await asyncio.sleep(0)

    async def test_not_installed_touches_nothing_and_does_not_exit(
        self, prefix
    ):
        exits: list[int] = []

        await handle_uninstall_request(
            prefix, installed=False, exit_func=exits.append
        )
        await self._drain_loop()

        assert exits == []
        env = parse_env_file(prefix / "mobaide_agent" / ".env")
        assert env["RELAY_AGENT_TOKEN"] == "tok-secret"
        assert (prefix / "releases" / "0.9.0").is_dir()

    async def test_installed_uninstalls_then_exits_zero(
        self, prefix, monkeypatch
    ):
        removed: list[tuple[Path, Path | None]] = []
        monkeypatch.setattr(
            self_uninstall,
            "uninstall",
            lambda p, voice_root=None: removed.append((p, voice_root)),
        )
        exits: list[int] = []

        await handle_uninstall_request(
            prefix, installed=True, exit_func=exits.append
        )
        await self._drain_loop()

        assert removed == [(prefix, None)]
        assert exits == [0]

    async def test_voice_is_shut_down_before_its_files_are_deleted(
        self, prefix, tmp_path, monkeypatch
    ):
        events: list[object] = []
        voice_root = tmp_path / "voice-elsewhere"

        class FakeVoice:
            paths = SimpleNamespace(root=voice_root)

            async def shutdown(self) -> None:
                events.append("voice.shutdown")

        monkeypatch.setattr(
            self_uninstall,
            "uninstall",
            lambda p, voice_root=None: events.append(("uninstall", p, voice_root)),
        )
        exits: list[int] = []

        await handle_uninstall_request(
            prefix, installed=True, voice=FakeVoice(), exit_func=exits.append
        )
        await self._drain_loop()

        assert events == ["voice.shutdown", ("uninstall", prefix, voice_root)]
        assert exits == [0]

    async def test_real_voice_service_is_stopped_and_its_files_deleted(
        self, prefix, monkeypatch
    ):
        from mobaide.voice.service import VoiceService

        class RecordingHelper:
            busy = False
            stops = 0

            async def stop(self) -> None:
                RecordingHelper.stops += 1

        voice = VoiceService(
            voice_dir=prefix / "voice", fake=True, helper=RecordingHelper()
        )
        real_uninstall = self_uninstall.uninstall
        # No service manager here: the generic branch only deletes files.
        monkeypatch.setattr(
            self_uninstall,
            "uninstall",
            lambda p, voice_root=None: real_uninstall(
                p, platform="freebsd", voice_root=voice_root
            ),
        )

        await handle_uninstall_request(
            prefix, installed=True, voice=voice, exit_func=lambda _: None
        )

        assert RecordingHelper.stops == 1
        assert _remaining(prefix) == set(_FOREIGN)

    async def test_the_open_chats_are_not_saved_again_after_their_file_is_deleted(
        self, prefix, monkeypatch
    ):
        """They hold what the user wrote. The agent still stops its sessions
        after the uninstall, and each change of a chat saves the file."""
        chat = ChatRecord(session_id="c1", kind="claude", cwd=str(prefix), created_at=1.0)
        records = ChatRecordStore(prefix, port=18123, agent_version="1.0.0")
        await records.open(lambda: [chat])
        records.changed()
        await records.flush()
        assert (prefix / "chat_sessions" / "18123.json").exists()
        real_uninstall = self_uninstall.uninstall
        monkeypatch.setattr(
            self_uninstall,
            "uninstall",
            lambda p, voice_root=None: real_uninstall(
                p, platform="freebsd", voice_root=voice_root
            ),
        )

        await handle_uninstall_request(
            prefix, installed=True, chat_records=records, exit_func=lambda _: None
        )
        chat.title = "Fix the login"
        records.changed()
        await records.flush()
        await records.freeze()
        await records.close()

        assert _remaining(prefix) == set(_FOREIGN)

    async def test_failed_uninstall_still_exits_zero(self, prefix, monkeypatch):
        def boom(_prefix: Path, voice_root: Path | None = None) -> None:
            raise OSError("disk gone")

        monkeypatch.setattr(self_uninstall, "uninstall", boom)
        exits: list[int] = []

        await handle_uninstall_request(
            prefix, installed=True, exit_func=exits.append
        )
        await self._drain_loop()

        assert exits == [0]
