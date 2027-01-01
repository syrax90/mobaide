"""The real Windows supervisor and in-release launcher, without Task Scheduler.

The supervisor script and ``mobaide.launcher`` come from a wheel built from this
checkout, on a temporary prefix whose releases hold a stub agent. The restart
delays are real, so the rollback test takes about 20 s.

A launcher without ``MOBAIDE_AGENT_PREFIX`` works on
``%ProgramFiles%\\MobaideAgent``, a real install on a developer PC: it writes
its journal there and starts its agent a second time. So ``_environment`` sets the
prefix for every process and moves ``ProgramFiles``, and the stub agent refuses to
run for another prefix.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import psutil
import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="Windows supervisor"),
    pytest.mark.timeout(240),
]

REPO_ROOT = Path(__file__).resolve().parents[2]
SUPERVISOR_IN_WHEEL = "mobaide/launcher/windows_launcher.py"

# ``exits.json`` maps a version to the exit codes of its runs in turn; the last
# one repeats, and null means the agent keeps running.
STUB_AGENT = '''\
import json, os, sys, time
from pathlib import Path

release = Path(sys.prefix).parent
prefix = release.parent.parent
named = os.environ.get("MOBAIDE_AGENT_PREFIX")
if not named or not os.path.samefile(named, prefix):
    (prefix / "refused.log").write_text(f"MOBAIDE_AGENT_PREFIX={named!r}")
    sys.exit(1)
runs = prefix / "runs.log"
with runs.open("a") as f:
    f.write(f"{time.time()} {release.name} {os.getpid()}\\n")
mine = [line for line in runs.read_text().splitlines() if line.split()[1] == release.name]
codes = json.loads((prefix / "exits.json").read_text())[release.name]
code = codes[min(len(mine), len(codes)) - 1]
if code is None:
    time.sleep(600)
sys.exit(code)
'''


class Install:
    """A prefix as the installer and the updater leave it."""

    def __init__(self, prefix: Path) -> None:
        self.prefix = prefix
        self.supervisor_file = prefix / "svc" / "mobaide_launcher.py"
        self._supervisors: list[subprocess.Popen[bytes]] = []

    def _environment(self) -> dict[str, str]:
        # PYTHONPATH would put the checkout's agent before the stub.
        env = {
            k: v for k, v in os.environ.items()
            if not k.upper().startswith(("MOBAIDE_", "PYTHON"))
        }
        env["MOBAIDE_AGENT_PREFIX"] = str(self.prefix)
        env["ProgramFiles"] = str(self.prefix.parent / "no-install")
        return env

    def start(self) -> subprocess.Popen[bytes]:
        supervisor = subprocess.Popen(
            [sys.executable, str(self.supervisor_file), "--prefix", str(self.prefix)],
            cwd=self.prefix.parent,
            env=self._environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._supervisors.append(supervisor)
        return supervisor

    def runs(self) -> list[tuple[float, str, int]]:
        rows = [line.split() for line in self.read("runs.log").splitlines()]
        return [(float(at), version, int(pid)) for at, version, pid in rows]

    def read(self, name: str) -> str:
        try:
            return (self.prefix / name).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""

    def failed_starts(self) -> int:
        return json.loads(self.read("run/release_state.json"))["failed_starts"]

    def wait_for(self, condition: Callable[[], bool], what: str) -> None:
        deadline = time.monotonic() + 60
        while not condition():
            assert time.monotonic() < deadline, f"no {what} in 60 s\n{self.report()}"
            time.sleep(0.1)

    def report(self) -> str:
        names = (
            "runs.log", "refused.log", ".boot_journal", "run/release_state.json",
            "logs/agent.err.log", "logs/launcher.err.log",
        )
        return "\n".join(f"--- {name}\n{self.read(name)}" for name in names)

    def processes_in_prefix(self) -> list[psutil.Process]:
        """The selection of ``Stop-AgentProcesses`` in deploy/install.ps1."""
        root = os.path.normcase(str(self.prefix)) + os.sep
        found = []
        for process in psutil.process_iter():
            try:
                if os.path.normcase(process.exe()).startswith(root):
                    found.append(process)
            except (psutil.Error, OSError):
                continue
        return found

    def close(self) -> None:
        for supervisor in self._supervisors:
            supervisor.kill()
            supervisor.wait(timeout=10)
        leftovers = self.processes_in_prefix()
        for process in leftovers:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(leftovers, timeout=10)


@pytest.fixture(scope="module")
def wheel_files(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("wheel")
    subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(out)],
        cwd=REPO_ROOT / "mobaide_agent",
        check=True,
    )
    (wheel,) = out.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(out / "files")
    return out / "files"


@pytest.fixture
def make_install(wheel_files: Path, tmp_path: Path) -> Iterator[Callable[..., Install]]:
    installs: list[Install] = []

    def make(exits: dict[str, list[int | None]]) -> Install:
        """Releases with the given exit codes; the last one is current."""
        install = Install(tmp_path / "prefix")
        for version in exits:
            release = install.prefix / "releases" / version
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(release / "venv")], check=True
            )
            package = release / "venv" / "Lib" / "site-packages" / "mobaide"
            shutil.copytree(wheel_files / "mobaide" / "launcher", package / "launcher")
            (package / "__init__.py").write_text("")
            (package / "__main__.py").write_text(STUB_AGENT)
            (release / ".installed").write_text(version)
        install.supervisor_file.parent.mkdir()
        shutil.copy(wheel_files / SUPERVISOR_IN_WHEEL, install.supervisor_file)
        (install.prefix / "current_version").write_text(f"{list(exits)[-1]}\n")
        (install.prefix / "exits.json").write_text(json.dumps(exits))
        installs.append(install)
        return install

    yield make
    for install in installs:
        install.close()


def _process_tree(supervisor: subprocess.Popen[bytes]) -> list[psutil.Process]:
    root = psutil.Process(supervisor.pid)
    return [root, *root.children(recursive=True)]


def _terminate_and_expect_nothing_left(
    install: Install, supervisor: subprocess.Popen[bytes]
) -> None:
    """End the supervisor alone, as ``Stop-ScheduledTask`` does. With every
    process of its tree gone, nothing is left that could start the agent."""
    tree = _process_tree(supervisor)
    assert len(tree) > 1, install.report()
    runs = len(install.runs())
    supervisor.kill()
    _, alive = psutil.wait_procs(tree, timeout=15)
    assert not alive, install.report()
    assert install.processes_in_prefix() == []
    assert len(install.runs()) == runs


def test_bad_release_restarts_and_rolls_back(make_install) -> None:
    install = make_install({"1.0.0": [None], "1.0.1": [1]})
    supervisor = install.start()
    install.wait_for(
        lambda: any(version == "1.0.0" for _, version, _ in install.runs()), "rollback"
    )

    runs = install.runs()
    assert [version for _, version, _ in runs] == ["1.0.1"] * 3 + ["1.0.0"], install.report()
    assert all(later[0] - earlier[0] >= 5 for earlier, later in zip(runs, runs[1:]))
    assert install.read("current_version").strip() == "1.0.0"
    assert install.read("rolled_back_from").strip() == "1.0.1"
    assert install.read("logs/agent.err.log").count("(exit code 1); restarting it in 5s") == 3

    _terminate_and_expect_nothing_left(install, supervisor)


def test_terminating_the_supervisor_during_a_restart_delay_ends_the_tree(make_install) -> None:
    install = make_install({"1.0.0": [3]})
    supervisor = install.start()
    install.wait_for(lambda: "exit code 3" in install.read("logs/agent.err.log"), "crash")

    _terminate_and_expect_nothing_left(install, supervisor)
    assert install.failed_starts() == 0, install.report()


def test_exit_75_restarts_at_once_and_exit_0_stays_stopped(make_install, wheel_files) -> None:
    """Starts with a supervisor from before ``SUPERVISOR_VERSION``: the first boot
    replaces the file while it runs, and the next task start runs the new one."""
    install = make_install({"1.0.0": [75, 0]})
    shipped = install.supervisor_file.read_bytes()
    install.supervisor_file.write_bytes(
        b"".join(
            line for line in shipped.splitlines(keepends=True)
            if not line.startswith(b"SUPERVISOR_VERSION")
        )
    )

    assert install.start().wait(timeout=60) == 0, install.report()
    assert len(install.runs()) == 2, install.report()
    assert "crashed" not in install.read("logs/agent.err.log")
    assert install.supervisor_file.read_bytes() == shipped

    assert install.start().wait(timeout=60) == 0, install.report()
    assert len(install.runs()) == 3, install.report()
    assert install.failed_starts() == 0, install.report()


def test_killing_agent_and_launcher_by_path_stays_stopped(make_install) -> None:
    """The installer and the CLI kill by image path. Each venv ``python.exe`` is
    a redirector: its interpreter runs outside the prefix and must end with it.
    The agent goes first, so the launcher sees a crash before its own turn."""
    install = make_install({"1.0.0": [None]})
    supervisor = install.start()
    install.wait_for(lambda: bool(install.runs()), "agent start")
    tree = _process_tree(supervisor)
    sweep = sorted(
        install.processes_in_prefix(), key=lambda p: "mobaide.launcher" in p.cmdline()
    )
    assert len(sweep) >= 2, install.report()

    for process in sweep:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass

    assert supervisor.wait(timeout=15) not in (0, 75), install.report()
    _, alive = psutil.wait_procs(tree, timeout=15)
    assert not alive, install.report()
    assert len(install.runs()) == 1, install.report()
    assert install.failed_starts() == 0, install.report()
