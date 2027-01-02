"""``mobaide-agent uninstall`` (``mobaide.agent.uninstall_cli``).

Every test runs against a fake install under ``tmp_path``. The platform comes in
as an argument, every system path points into ``tmp_path``, and the external
commands are recorded, so nothing here touches a real service manager, home
folder or install.
"""
from __future__ import annotations

import argparse
import builtins
import ctypes
import io
import os
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobaide.__main__ import main
from mobaide.agent import self_uninstall, uninstall_cli
from mobaide.agent._env_writer import parse_env_file
from mobaide.agent.self_uninstall import CLI_SHIM_MARKER, remove_prefix_entries

_FOREIGN = "notes.txt"
_JOB = "gui/501/com.mobaide.agent"
_AGENT_PID = 4242


@pytest.fixture
def prefix(tmp_path) -> Path:
    prefix = tmp_path / "prefix"
    (prefix / "releases" / "0.9.0" / "venv").mkdir(parents=True)
    (prefix / "mobaide_agent").mkdir()
    (prefix / "mobaide_agent" / ".env").write_text(
        "RELAY_AGENT_ID=agent-42\nRELAY_AGENT_TOKEN=tok-secret\n", encoding="utf-8"
    )
    (prefix / "secure_channel").mkdir()
    (prefix / "current_version").write_text("0.9.0", encoding="utf-8")
    (prefix / _FOREIGN).write_text("mine", encoding="utf-8")
    return prefix


@pytest.fixture(autouse=True)
def computer(tmp_path, prefix, monkeypatch) -> SimpleNamespace:
    """The computer around the install: its system files and what runs on it.

    The agent runs, and this command runs in a terminal outside it.
    """
    computer = SimpleNamespace(
        commands=[],
        cgroup="0::/user.slice/user-501.slice/session-2.scope\n",
        parents={os.getpid(): 300, 300: 1, _AGENT_PID: 1},
        unit=tmp_path / "mobaide-agent.service",
        helper=tmp_path / "mobaide-agent-uninstall.path",
        helper_service=tmp_path / "mobaide-agent-uninstall.service",
        helper_script=tmp_path / "mobaide-agent-uninstall",
        shim=tmp_path / "bin" / "mobaide-agent",
        home=tmp_path / "home",
        slept=0.0,
        during_the_wait=lambda: None,
        job_is_loaded=lambda: not any("bootout" in cmd for cmd in computer.commands),
        job_state=f"\tstate = running\n\tpid = {_AGENT_PID}\n",
    )
    computer.shim.parent.mkdir()
    computer.shim.write_text(
        f"#!/bin/sh\n# {CLI_SHIM_MARKER}\ndefault_prefix='{prefix}'\n", encoding="utf-8"
    )
    (computer.home / "Library" / "LaunchAgents").mkdir(parents=True)

    def run_command(cmd: list[str]) -> int:
        computer.commands.append(cmd)
        return 0

    def query(cmd: list[str], **_kwargs) -> SimpleNamespace:
        if cmd[0] == "ps":
            listing = "".join(f"{pid:>5} {ppid:>5}\n" for pid, ppid in computer.parents.items())
            return SimpleNamespace(returncode=0, stdout=listing)
        assert cmd == ["launchctl", "print", _JOB]
        if not computer.job_is_loaded():
            return SimpleNamespace(returncode=113, stdout="")
        return SimpleNamespace(returncode=0, stdout=f"{_JOB} = {{\n{computer.job_state}}}\n")

    read_text = Path.read_text

    def read_text_of_this_computer(path: Path, *args, **kwargs) -> str:
        if path == Path("/proc/self/cgroup"):
            return computer.cgroup
        return read_text(path, *args, **kwargs)

    def sleep(seconds: float) -> None:
        computer.slept += seconds
        computer.during_the_wait()

    monkeypatch.setattr(self_uninstall, "_run", run_command)
    monkeypatch.setattr(
        uninstall_cli, "subprocess",
        SimpleNamespace(run=query, SubprocessError=subprocess.SubprocessError),
    )
    monkeypatch.setattr(Path, "read_text", read_text_of_this_computer)
    # Windows has neither, and runs the tests of the other platforms too.
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(os, "geteuid", lambda: 501, raising=False)
    for module in (self_uninstall, uninstall_cli):
        monkeypatch.setattr(module, "SYSTEMD_AGENT_UNIT", computer.unit)
        monkeypatch.setattr(module, "SYSTEMD_HELPER_PATH_UNIT", computer.helper)
        monkeypatch.setattr(module, "SYSTEMD_HELPER_SERVICE_UNIT", computer.helper_service)
        monkeypatch.setattr(module, "SYSTEMD_HELPER_SCRIPT", computer.helper_script)
        monkeypatch.setattr(module, "CLI_SHIM_PATH", computer.shim)
    monkeypatch.setattr(
        uninstall_cli, "time",
        SimpleNamespace(monotonic=lambda: computer.slept, sleep=sleep),
    )
    if sys.platform != "win32":
        import pwd

        monkeypatch.setattr(
            pwd, "getpwuid", lambda _uid: SimpleNamespace(pw_dir=str(computer.home))
        )
    monkeypatch.setattr(self_uninstall, "_remove_user_path_entry", lambda _directory: None)
    monkeypatch.setattr(
        self_uninstall, "_base_pythonw", lambda: Path("C:/Python312/pythonw.exe")
    )
    monkeypatch.setattr(
        ctypes, "windll",
        SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=lambda: 1)),
        raising=False,
    )
    monkeypatch.delenv("MOBAIDE_VOICE_DIR", raising=False)
    return computer


@pytest.fixture
def installed(prefix, monkeypatch) -> None:
    """This command runs from the install, as the one on PATH does."""
    monkeypatch.setattr(sys, "prefix", str(prefix / "releases" / "0.9.0" / "venv"))


def _run(prefix: Path, platform: str, *, yes: bool = True, stop=lambda _prefix: True) -> int:
    return uninstall_cli.run(
        argparse.Namespace(prefix=str(prefix), yes=yes),
        stop_windows_agent=stop,
        platform=platform,
    )


def _is_untouched(prefix: Path) -> bool:
    env = parse_env_file(prefix / "mobaide_agent" / ".env")
    return (
        env.get("RELAY_AGENT_TOKEN") == "tok-secret"
        and (prefix / "releases" / "0.9.0").is_dir()
        and not (prefix / "run").exists()
    )


posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file rules")


class TestNothingIsRemoved:
    @pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
    def test_without_an_install_that_this_command_runs_from(
        self, prefix, computer, platform, capsys
    ):
        assert _run(prefix, platform) == 2

        assert _is_untouched(prefix)
        assert computer.commands == []
        assert "removes nothing" in capsys.readouterr().err

    def test_by_the_command_line_of_a_source_run(self, prefix, computer):
        with pytest.raises(SystemExit) as exit_info:
            main(["uninstall", "--yes", "--prefix", str(prefix)])

        assert exit_info.value.code == 2
        assert _is_untouched(prefix)
        assert computer.commands == []

    @pytest.mark.usefixtures("installed")
    @pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
    @pytest.mark.parametrize("answer", [None, "", "n"], ids=["not a terminal", "enter", "no"])
    def test_without_a_yes(self, prefix, computer, monkeypatch, platform, answer):
        computer.helper.touch()
        stopped: list[Path] = []
        if answer is None:
            monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
        else:
            monkeypatch.setattr("sys.stdin.isatty", lambda: True)
            monkeypatch.setattr(builtins, "input", lambda _question: answer)

        code = _run(prefix, platform, yes=False, stop=lambda p: stopped.append(p) or True)

        assert code == 2
        assert _is_untouched(prefix)
        assert (computer.commands, stopped) == ([], [])

    @pytest.mark.usefixtures("installed")
    @pytest.mark.parametrize(
        "cgroup",
        [
            "0::/system.slice/mobaide-agent.service\n",
            "2:cpu:/system.slice\n1:name=systemd:/system.slice/mobaide-agent.service\n",
        ],
        ids=["cgroup v2", "cgroup v1"],
    )
    def test_on_linux_from_a_session_of_the_agent(
        self, prefix, computer, monkeypatch, cgroup, capsys
    ):
        computer.unit.touch()
        computer.helper.touch()
        computer.cgroup = cgroup

        self._refuses_inside_the_agent(prefix, "linux", monkeypatch, capsys)

    @pytest.mark.usefixtures("installed")
    def test_on_macos_from_a_session_of_the_agent(
        self, prefix, computer, monkeypatch, capsys
    ):
        computer.parents = {os.getpid(): 300, 300: 299, 299: _AGENT_PID, _AGENT_PID: 1}

        self._refuses_inside_the_agent(prefix, "darwin", monkeypatch, capsys)
        assert computer.commands == []

    @staticmethod
    def _refuses_inside_the_agent(prefix, platform, monkeypatch, capsys) -> None:
        def ask(_question: str) -> str:
            raise AssertionError("asked although the answer cannot matter")

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr(builtins, "input", ask)

        assert _run(prefix, platform, yes=False) == 2

        assert _is_untouched(prefix)
        assert "outside Mobaide" in capsys.readouterr().err

    @pytest.mark.usefixtures("installed")
    @pytest.mark.parametrize(
        ("platform", "advice"),
        [
            ("linux", "Run 'sudo mobaide-agent uninstall'"),
            # Root cannot stop a service of the owner's login session.
            ("darwin", "without sudo"),
        ],
    )
    def test_by_a_user_who_cannot_change_the_install(
        self, prefix, computer, monkeypatch, platform, advice, capsys
    ):
        computer.helper.touch()
        monkeypatch.setattr(os, "access", lambda *_args: False)

        assert _run(prefix, platform) == 2

        assert _is_untouched(prefix)
        assert computer.commands == []
        assert advice in capsys.readouterr().err

    @pytest.mark.usefixtures("installed")
    def test_on_macos_by_root_for_the_install_of_a_user(
        self, prefix, computer, monkeypatch, capsys
    ):
        if prefix.stat().st_uid == 0:
            pytest.skip("the files of this test run belong to root")
        monkeypatch.setattr(os, "geteuid", lambda: 0)

        assert _run(prefix, "darwin") == 2

        assert _is_untouched(prefix)
        assert computer.commands == []
        shown = capsys.readouterr().err
        assert f"as the user that owns {prefix}, without sudo" in shown

    def test_on_linux_without_the_removal_service(
        self, prefix, computer, monkeypatch, capsys
    ):
        # The installer makes no removal service for a folder with a space.
        spaced = prefix.rename(prefix.with_name("my agent"))
        monkeypatch.setattr(sys, "prefix", str(spaced / "releases" / "0.9.0" / "venv"))

        assert _run(spaced, "linux") == 2

        assert _is_untouched(spaced)
        steps = capsys.readouterr().err
        assert "sudo systemctl disable --now mobaide-agent\n" in steps
        assert f"sudo rm -f {computer.unit} {computer.shim}\n" in steps
        assert f"sudo rm -rf '{spaced}'" in steps

    @pytest.mark.usefixtures("installed")
    def test_on_windows_without_administrator_rights(
        self, prefix, computer, monkeypatch, capsys
    ):
        monkeypatch.setattr(ctypes.windll.shell32, "IsUserAnAdmin", lambda: 0)

        assert _run(prefix, "win32") == 2

        assert _is_untouched(prefix)
        assert computer.commands == []
        assert "Run as administrator" in capsys.readouterr().err

    @pytest.mark.usefixtures("installed")
    def test_on_windows_from_a_session_of_the_agent(self, prefix, computer, capsys):
        assert _run(prefix, "win32", stop=lambda _prefix: False) == 2

        assert _is_untouched(prefix)
        assert computer.commands == []
        assert "outside Mobaide" in capsys.readouterr().err


@pytest.mark.usefixtures("installed")
class TestLinux:
    @pytest.fixture(autouse=True)
    def service(self, computer) -> None:
        computer.unit.touch()
        computer.helper.touch()

    def test_the_command_waits_until_the_root_service_removed_the_install(
        self, prefix, computer, capsys
    ):
        def root_service() -> None:
            # deploy/install.sh: the .path unit starts it for this marker.
            assert (prefix / "run" / "uninstall-requested").is_file()
            if computer.slept >= 3:
                remove_prefix_entries(prefix)
                computer.unit.unlink(missing_ok=True)

        computer.during_the_wait = root_service

        assert _run(prefix, "linux") == 0

        assert [path.name for path in prefix.iterdir()] == [_FOREIGN]
        assert f"The Mobaide agent at {prefix} is removed" in capsys.readouterr().out

    def test_the_command_deletes_what_an_older_root_service_does_not_know(
        self, prefix, computer
    ):
        def root_service() -> None:
            # The agent writes this until the service has stopped it.
            (prefix / "acp-adapters").mkdir()
            remove_prefix_entries(prefix, keep=frozenset({"acp-adapters"}))
            computer.unit.unlink()

        computer.during_the_wait = root_service

        assert _run(prefix, "linux") == 0

        assert [path.name for path in prefix.iterdir()] == [_FOREIGN]
        assert computer.slept == 1

    def test_a_service_that_does_not_finish_is_reported_with_the_steps_by_hand(
        self, prefix, computer, capsys
    ):
        assert _run(prefix, "linux") == 1

        shown = capsys.readouterr()
        assert "is removed" not in shown.out
        assert "journalctl -u mobaide-agent-uninstall" in shown.err
        assert (
            "sudo systemctl disable --now mobaide-agent mobaide-agent-uninstall.path\n"
        ) in shown.err
        for system_file in (
            computer.unit, computer.shim, computer.helper, computer.helper_service,
            computer.helper_script,
        ):
            assert str(system_file) in shown.err
        assert f"sudo rm -rf {shlex.quote(str(prefix))}" in shown.err
        # The credentials are gone in any case: the agent stays offline.
        env = parse_env_file(prefix / "mobaide_agent" / ".env")
        assert env["RELAY_AGENT_TOKEN"] == ""


@posix_only
@pytest.mark.usefixtures("installed")
class TestMacos:
    @pytest.fixture(autouse=True)
    def plist(self, computer) -> Path:
        plist = computer.home / "Library" / "LaunchAgents" / "com.mobaide.agent.plist"
        plist.write_text("<plist/>", encoding="utf-8")
        return plist

    def test_the_install_the_job_and_the_command_go(self, prefix, computer, plist, capsys):
        assert _run(prefix, "darwin") == 0

        assert [path.name for path in prefix.iterdir()] == [_FOREIGN]
        assert not plist.exists()
        assert not computer.shim.exists()
        assert computer.commands == [["launchctl", "bootout", _JOB]]
        out = capsys.readouterr().out
        assert f"The Mobaide agent at {prefix} is removed" in out
        assert "sudo" not in out

    @pytest.mark.parametrize("state", ["not loaded", "waits for a restart", "odd listing"])
    def test_an_agent_that_does_not_hold_this_terminal_is_removed(
        self, prefix, computer, state
    ):
        if state == "not loaded":
            computer.job_is_loaded = lambda: False
        elif state == "waits for a restart":
            computer.job_state = "\tstate = spawn scheduled\n\tlast exit code = 1\n"
        else:
            # The processes changed while ps read them.
            computer.parents = {os.getpid(): 300, 300: 301, 301: 300}

        assert _run(prefix, "darwin") == 0

        assert [path.name for path in prefix.iterdir()] == [_FOREIGN]

    def test_what_the_agent_writes_until_it_has_stopped_goes_too(
        self, prefix, computer
    ):
        def agent_on_its_way_out() -> None:
            (prefix / "logs").mkdir(exist_ok=True)
            (prefix / "logs" / "agent.log").write_text("bye", encoding="utf-8")

        computer.job_is_loaded = lambda: computer.slept < 3
        computer.during_the_wait = agent_on_its_way_out

        assert _run(prefix, "darwin") == 0

        assert computer.slept == 3
        assert [path.name for path in prefix.iterdir()] == [_FOREIGN]

    def test_an_agent_that_does_not_stop_is_reported_with_the_steps_by_hand(
        self, prefix, computer, capsys
    ):
        computer.job_is_loaded = lambda: True

        assert _run(prefix, "darwin") == 1

        shown = capsys.readouterr()
        assert "is removed" not in shown.out
        assert "The agent did not stop" in shown.err
        assert f"launchctl bootout {_JOB}" in shown.err
        assert f"sudo rm -rf {shlex.quote(str(prefix))}" in shown.err

    def test_an_empty_folder_that_only_root_can_delete_is_named(
        self, prefix, monkeypatch, capsys
    ):
        (prefix / _FOREIGN).unlink()
        rmdir = Path.rmdir

        def root_owns_the_parent(path: Path) -> None:
            if path == prefix:
                raise PermissionError("root owns the parent folder")
            rmdir(path)

        monkeypatch.setattr(Path, "rmdir", root_owns_the_parent)

        assert _run(prefix, "darwin") == 0

        assert f"sudo rmdir {shlex.quote(str(prefix))}" in capsys.readouterr().out

    def test_a_command_that_only_root_can_delete_is_named(
        self, prefix, computer, monkeypatch, capsys
    ):
        unlink = Path.unlink

        def root_owns_the_shim(path: Path, *args, **kwargs) -> None:
            if path == computer.shim:
                raise PermissionError("root owns it")
            unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", root_owns_the_shim)

        assert _run(prefix, "darwin") == 0

        assert f"sudo rm {computer.shim}" in capsys.readouterr().out

    def test_files_that_stay_are_named_and_the_exit_code_says_so(
        self, prefix, monkeypatch, capsys
    ):
        rmtree = self_uninstall.shutil.rmtree

        def busy(path: Path, *args, **kwargs) -> None:
            if Path(path).name == "releases":
                raise OSError("busy")
            rmtree(path, *args, **kwargs)

        monkeypatch.setattr(self_uninstall.shutil, "rmtree", busy)

        assert _run(prefix, "darwin") == 1

        shown = capsys.readouterr()
        assert "is removed" not in shown.out
        assert "The agent is stopped" in shown.err
        assert f"sudo rm -rf {shlex.quote(str(prefix / 'releases'))}\n" in shown.err

    def test_a_voice_folder_moved_elsewhere_goes_too(self, prefix, tmp_path):
        voice = tmp_path / "voice-elsewhere"
        (voice / "models").mkdir(parents=True)
        with (prefix / "mobaide_agent" / ".env").open("a", encoding="utf-8") as env:
            env.write(f"MOBAIDE_VOICE_DIR={voice}\n")

        assert _run(prefix, "darwin") == 0

        assert not voice.exists()


@pytest.mark.usefixtures("installed")
class TestWindows:
    def test_the_agent_stops_first_and_a_task_deletes_the_locked_files(
        self, prefix, computer, capsys
    ):
        def stop(stopped: Path) -> bool:
            computer.commands.append(["stop", str(stopped)])
            return True

        assert _run(prefix, "win32", stop=stop) == 0

        assert [cmd[:2] for cmd in computer.commands] == [
            ["stop", str(prefix)],
            ["schtasks.exe", "/Create"],
            ["schtasks.exe", "/Run"],
            ["schtasks.exe", "/Delete"],
        ]
        assert computer.commands[-1][3] == "MobaideAgent"
        assert (prefix / "uninstall_cleanup.py").is_file()
        assert "The Mobaide agent is removed" in capsys.readouterr().out

    def test_files_that_no_task_deletes_are_named(
        self, prefix, computer, monkeypatch, capsys
    ):
        monkeypatch.setattr(self_uninstall, "_base_pythonw", lambda: None)

        assert _run(prefix, "win32") == 1

        shown = capsys.readouterr()
        assert "is removed" not in shown.out
        assert str(prefix) in shown.err
