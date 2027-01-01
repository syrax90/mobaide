"""Cover the launcher's rollback of a release that fails its trial.

The launcher is intentionally self-contained and import-light (it runs
across release directories and must survive a partially-staged release),
so the tests poke at its private helpers and at ``main()`` with
``_run_release`` monkeypatched into a capture function.

``_run_release`` is the single seam that hands control to the release
venv's Python — POSIX delegates to ``os.execv``, Windows to
``_spawn_and_wait_windows``. Monkeypatching ``_run_release`` covers
both code paths from a single test with no need to fake the actual
exec/subprocess machinery.
"""
from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path

import pytest

from mobaide.agent.release_state import ReleaseState, ReleaseStateFile
from mobaide.agent.updater import EXIT_RESTART_REQUESTED, InstallLayout
from mobaide.launcher import __main__ as launcher
from tests import conftest
from tests.conftest import make_release, release_names


def _set_current_version(prefix: Path, version: str) -> None:
    (prefix / "current_version").write_text(version + "\n", encoding="utf-8")


def _seed_journal(prefix: Path, entries: list[tuple[float, str]]) -> None:
    journal = prefix / launcher.JOURNAL_NAME
    journal.write_text(
        "".join(f"{ts:.3f} {v}\n" for ts, v in entries),
        encoding="utf-8",
    )


def _seed_failed_starts(prefix: Path, version: str, failed_starts: int = 3) -> None:
    launcher._write_release_state(
        prefix, launcher._ReleaseState(version, failed_starts=failed_starts)
    )


def test_find_rollback_target_picks_highest_sibling(tmp_path):
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.1.5")
    make_release(prefix, "0.2.0")  # the failing one
    target = launcher._find_rollback_target(prefix, "0.2.0")
    assert target == "0.1.5"


def test_find_rollback_target_skips_release_without_python(tmp_path):
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    # 0.1.5 directory exists but has no python — must be skipped.
    (prefix / "releases" / "0.1.5").mkdir(parents=True)
    target = launcher._find_rollback_target(prefix, "0.2.0")
    assert target == "0.1.0"


def test_find_rollback_target_skips_incomplete_release(tmp_path):
    """A sibling swapped into place but not yet finalized (no ``.installed``
    sentinel, no console script) has a runnable interpreter but must still be
    skipped — the launcher must never roll back into a half-built release."""
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.1.5", complete=False)  # higher, but unfinalized
    target = launcher._find_rollback_target(prefix, "0.2.0")
    assert target == "0.1.0"


def test_find_rollback_target_accepts_legacy_release_without_sentinel(tmp_path):
    """Upgrade compatibility: a release installed before the sentinel existed
    has no ``.installed`` but does have the agent console script (pip writes it
    only after a successful wheel install), so it reads as complete and remains
    a valid rollback target — otherwise an upgrade would strand it."""
    prefix = tmp_path
    legacy = make_release(prefix, "0.1.0", complete=False)
    bin_dir = legacy / "venv" / ("Scripts" if sys.platform == "win32" else "bin")
    script = bin_dir / (
        "mobaide-agent.exe" if sys.platform == "win32" else "mobaide-agent"
    )
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    assert launcher._find_rollback_target(prefix, "0.2.0") == "0.1.0"


def test_old_rollback_record_does_not_exclude_a_newer_release(tmp_path):
    """Only the updater deletes the record. The installers keep it, so after two
    installer runs it names a release that is older than every healthy one."""
    for version in ("0.2.0", "0.3.0", "0.4.0"):
        make_release(tmp_path, version)
    launcher._write_rolled_back_from(tmp_path, "0.2.0")

    assert launcher._find_rollback_target(tmp_path, "0.4.0") == "0.3.0"


def _install_fake_run_release(monkeypatch, captured: dict[str, list]) -> None:
    """Replace ``_run_release`` with a capture-and-exit stub.

    The fixture captures ``(python, args)`` exactly like the
    pre-refactor ``os.execv`` capture did. Tests assert on
    ``captured["argv"][-1]`` and read ``captured`` as before, so the
    refactor is transparent to test assertions.
    """

    def fake_run_release(python: Path, args: list[str]) -> None:
        captured["argv"].append((str(python), list(args)))
        raise SystemExit(0)

    monkeypatch.setattr(launcher, "_run_release", fake_run_release)


def test_main_passes_through_when_no_crash_loop(tmp_path, monkeypatch):
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.2.0")
    _set_current_version(prefix, "0.2.0")

    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    captured: dict[str, list] = {"argv": []}
    _install_fake_run_release(monkeypatch, captured)
    monkeypatch.setattr(sys, "argv", ["launcher"])

    with pytest.raises(SystemExit):
        launcher.main()

    assert (prefix / "current_version").read_text(encoding="utf-8").strip() == "0.2.0"
    exec_path, _ = captured["argv"][-1]
    assert "0.2.0" in exec_path


def test_main_prunes_old_releases_on_normal_boot(tmp_path, monkeypatch):
    """A normal boot execs the current release AND garbage-collects releases
    older than the retained set (current + rollback target)."""
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.1.5")
    make_release(prefix, "0.2.0")
    _set_current_version(prefix, "0.2.0")

    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    captured: dict[str, list] = {"argv": []}
    _install_fake_run_release(monkeypatch, captured)
    monkeypatch.setattr(sys, "argv", ["launcher"])

    with pytest.raises(SystemExit):
        launcher.main()

    exec_path, _ = captured["argv"][-1]
    assert "0.2.0" in exec_path
    names = release_names(prefix)
    assert names == {"0.2.0", "0.1.5"}


def test_main_prune_keeps_a_rollback_target_after_a_rollback(tmp_path, monkeypatch):
    """After a rollback, prune runs against the post-rollback
    version: it must keep the release just rolled back to (now current) plus
    the next rollback target, and drop the bad release."""
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.1.5")
    make_release(prefix, "0.2.0")
    _set_current_version(prefix, "0.2.0")
    _seed_failed_starts(prefix, "0.2.0")

    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    captured: dict[str, list] = {"argv": []}
    _install_fake_run_release(monkeypatch, captured)
    monkeypatch.setattr(sys, "argv", ["launcher"])

    with pytest.raises(SystemExit):
        launcher.main()

    assert (prefix / "current_version").read_text(encoding="utf-8").strip() == "0.1.5"
    exec_path, _ = captured["argv"][-1]
    assert "0.1.5" in exec_path
    names = release_names(prefix)
    assert names == {"0.1.0", "0.1.5"}


def test_main_no_rollback_target_falls_through(tmp_path, monkeypatch):
    """Only one release exists; rollback is impossible — main() still
    execs the failing release and lets the supervisor's hard limit take
    over."""
    prefix = tmp_path
    failing_release = make_release(prefix, "0.2.0")
    _set_current_version(prefix, "0.2.0")
    _seed_failed_starts(prefix, "0.2.0")

    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    captured: dict[str, list] = {"argv": []}
    _install_fake_run_release(monkeypatch, captured)
    monkeypatch.setattr(sys, "argv", ["launcher"])

    with pytest.raises(SystemExit):
        launcher.main()

    # current_version unchanged because no rollback target was found.
    assert (prefix / "current_version").read_text(encoding="utf-8").strip() == "0.2.0"
    exec_path, _ = captured["argv"][-1]
    assert str(failing_release) in exec_path


@pytest.mark.parametrize("record_writable", [True, False], ids=["recorded", "unwritable"])
def test_main_records_the_release_it_rolled_back_from(
    tmp_path, monkeypatch, capsys, record_writable: bool
):
    """The updater reads this record to stop re-installing the failing
    release. A record that cannot be written must not block the rollback."""
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.2.0")
    _set_current_version(prefix, "0.2.0")
    _seed_failed_starts(prefix, "0.2.0")
    if not record_writable:
        def unwritable(prefix: Path, version: str) -> None:
            raise PermissionError("prefix is read-only")

        monkeypatch.setattr(launcher, "_write_rolled_back_from", unwritable)

    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    captured: dict[str, list] = {"argv": []}
    _install_fake_run_release(monkeypatch, captured)
    monkeypatch.setattr(sys, "argv", ["launcher"])

    with pytest.raises(SystemExit):
        launcher.main()

    assert (prefix / "current_version").read_text(encoding="utf-8").strip() == "0.1.0"
    exec_path, _ = captured["argv"][-1]
    assert "0.1.0" in exec_path
    record = prefix / launcher.ROLLED_BACK_FROM_NAME
    if record_writable:
        assert record.read_text(encoding="utf-8").strip() == "0.2.0"
    else:
        assert not record.exists()
        assert "cannot record the rollback from 0.2.0" in capsys.readouterr().err


def test_main_writes_no_rollback_record_on_a_normal_boot(tmp_path, monkeypatch):
    prefix = tmp_path
    make_release(prefix, "0.1.0")
    make_release(prefix, "0.2.0")
    _set_current_version(prefix, "0.2.0")

    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    captured: dict[str, list] = {"argv": []}
    _install_fake_run_release(monkeypatch, captured)
    monkeypatch.setattr(sys, "argv", ["launcher"])

    with pytest.raises(SystemExit):
        launcher.main()

    assert not (prefix / launcher.ROLLED_BACK_FROM_NAME).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only code path")
def test_run_release_routes_through_spawn_and_wait_on_windows(monkeypatch):
    """``_run_release`` must hand off to ``_spawn_and_wait_windows`` on
    Windows rather than calling ``os.execv``.

    The launcher's pre-fix ``os.execv`` did not preserve PID on
    Windows (Python issue #9148): the service host's
    ``Popen.poll()`` would see the launcher exit and mark the
    service STOPPED while the agent ran orphaned. The Windows
    branch must therefore NOT call ``os.execv``.
    """
    captured: dict[str, list] = {"argv": []}

    def fake_spawn(args: list[str]) -> None:
        captured["argv"].append(("spawn", list(args)))
        raise SystemExit(0)

    def fake_execv(path: str, args: list[str]) -> None:
        captured["argv"].append(("execv", path, list(args)))

    monkeypatch.setattr(launcher, "_spawn_and_wait_windows", fake_spawn)
    monkeypatch.setattr(launcher.os, "execv", fake_execv)

    with pytest.raises(SystemExit):
        launcher._run_release(Path(r"C:\fake\python.exe"), ["arg0", "arg1"])

    assert captured["argv"], "expected the Windows branch to fire"
    assert captured["argv"][-1][0] == "spawn", (
        "Windows must route through _spawn_and_wait_windows, "
        "not os.execv — that's the whole point of the refactor "
        "(see launcher/__main__.py module docstring)"
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only code path")
def test_spawn_and_wait_windows_attaches_job_object(monkeypatch):
    """Happy path: ``_spawn_and_wait_windows`` creates a Job Object
    with ``KILL_ON_JOB_CLOSE``, ``Popen``s the agent with
    ``close_fds=True``, assigns the agent to the job, then waits.

    Order matters: the job must be set up BEFORE the wait so the
    KILL_ON_JOB_CLOSE invariant is in place if the launcher gets
    terminated during ``proc.wait()``.
    """
    import subprocess as _subprocess

    calls: list[tuple[str, tuple]] = []

    class _FakeKernel32:
        CreateJobObjectW = staticmethod(
            lambda *a: (calls.append(("CreateJobObjectW", a)), 0xDEADBEEF)[1]
        )
        SetInformationJobObject = staticmethod(
            lambda *a: (calls.append(("SetInformationJobObject", a)), 1)[1]
        )
        OpenProcess = staticmethod(
            lambda *a: (calls.append(("OpenProcess", a)), 0xCAFEBABE)[1]
        )
        AssignProcessToJobObject = staticmethod(
            lambda *a: (calls.append(("AssignProcessToJobObject", a)), 1)[1]
        )
        CloseHandle = staticmethod(
            lambda *a: (calls.append(("CloseHandle", a)), 1)[1]
        )

    fake = _FakeKernel32()
    # Restype assignments need to no-op (lambdas above don't have
    # .restype); attach a dummy attribute the production code can set.
    for name in (
        "CreateJobObjectW",
        "SetInformationJobObject",
        "OpenProcess",
        "AssignProcessToJobObject",
        "CloseHandle",
    ):
        setattr(getattr(fake, name), "restype", None)  # type: ignore[attr-defined]

    import ctypes as _ctypes

    monkeypatch.setattr(_ctypes, "WinDLL", lambda *a, **k: fake)

    class _FakePopen:
        def __init__(self, args, **kwargs):
            calls.append(("Popen", (tuple(args), kwargs)))
            self.pid = 4242
            self._wait_rc = 0

        def wait(self, timeout=None):
            calls.append(("wait", ()))
            return self._wait_rc

    monkeypatch.setattr(_subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(launcher.subprocess, "Popen", _FakePopen)

    class _LogFile:
        def __init__(self, fd: int) -> None:
            self._fd = fd

        def fileno(self) -> int:
            return self._fd

    monkeypatch.setattr(launcher.sys, "stdout", _LogFile(11))
    monkeypatch.setattr(launcher.sys, "stderr", _LogFile(12))

    with pytest.raises(SystemExit) as excinfo:
        launcher._spawn_and_wait_windows(["python.exe", "-m", "mobaide", "run"])
    assert excinfo.value.code == 0

    op_sequence = [c[0] for c in calls]
    assert op_sequence[0] == "CreateJobObjectW"
    assert op_sequence[1] == "SetInformationJobObject"
    assert "Popen" in op_sequence
    assert "AssignProcessToJobObject" in op_sequence
    assert op_sequence.index("Popen") < op_sequence.index(
        "AssignProcessToJobObject"
    ), "agent must be spawned before assigning to job"
    assert op_sequence.index("AssignProcessToJobObject") < op_sequence.index(
        "wait"
    ), "job assignment must complete before wait (KILL_ON_JOB_CLOSE invariant)"

    popen_call = next(c for c in calls if c[0] == "Popen")
    popen_kwargs = popen_call[1][1]
    assert popen_kwargs.get("close_fds") is True
    # The supervisor's log files: without them every agent log line is lost.
    assert (popen_kwargs.get("stdout"), popen_kwargs.get("stderr")) == (11, 12)
    flags = popen_kwargs.get("creationflags", 0)
    assert not (flags & _subprocess.CREATE_NEW_PROCESS_GROUP), (
        "CREATE_NEW_PROCESS_GROUP is incompatible with the "
        "KILL_ON_JOB_CLOSE teardown semantics — must not be set"
    )
    assert flags & _subprocess.CREATE_NO_WINDOW, (
        "CREATE_NO_WINDOW must be set so the agent process does not "
        "allocate a console window when the supervisor runs under "
        "pythonw.exe via the per-user Scheduled Task"
    )

    set_info_call = next(c for c in calls if c[0] == "SetInformationJobObject")
    job_info_class = set_info_call[1][1]
    assert job_info_class == launcher._JOB_INFO_CLASS_EXTENDED_LIMIT, (
        "must use JobObjectExtendedLimitInformation (=9) — the basic "
        "class lacks the kill-on-close limit flag"
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only code path")
def test_spawn_and_wait_windows_falls_back_when_job_create_fails(monkeypatch):
    """If ``CreateJobObjectW`` returns 0 (failure), the function
    must still ``Popen`` + ``wait`` and propagate the exit code —
    the primary PID-preservation fix takes priority over the
    secondary clean-teardown guarantee.

    Production assigns ``.restype`` on all five kernel32 functions
    before the ``if job_handle`` guard, so the fake exposes every
    one even though only ``CreateJobObjectW`` is logically invoked
    in this branch (see ``_install_full_kernel32_fake`` docstring).
    """
    calls: list[tuple[str, tuple]] = []
    _install_full_kernel32_fake(monkeypatch, calls, create_job_handle=0)
    _install_fake_popen(monkeypatch, calls, rc=75)

    with pytest.raises(SystemExit) as excinfo:
        launcher._spawn_and_wait_windows(["python.exe", "-m", "mobaide", "run"])
    assert excinfo.value.code == 75
    op_sequence = [c[0] for c in calls]
    assert "Popen" in op_sequence and "wait" in op_sequence
    assert "AssignProcessToJobObject" not in op_sequence


def _install_full_kernel32_fake(
    monkeypatch,
    calls: list[tuple[str, tuple]],
    *,
    create_job_handle: int = 0xDEADBEEF,
    set_info_rc: int = 1,
    open_process_handle: int = 0xCAFEBABE,
    assign_rc: int = 1,
):
    """Install a kernel32 fake exposing all five Win32 functions the
    production code touches.

    The production ``_spawn_and_wait_windows`` body assigns ``.restype``
    on five functions BEFORE any conditional branching, so every
    function name must exist on the fake (as an attribute that supports
    ``.restype`` assignment) regardless of which call path the test
    targets. A fake that only stubs ``CreateJobObjectW`` crashes on
    the next ``.restype`` line — every failure-mode test in this
    file shares this fixture to avoid that layout trap.
    """
    import ctypes as _ctypes

    class _FakeKernel32:
        CreateJobObjectW = staticmethod(
            lambda *a: (
                calls.append(("CreateJobObjectW", a)),
                create_job_handle,
            )[1]
        )
        SetInformationJobObject = staticmethod(
            lambda *a: (
                calls.append(("SetInformationJobObject", a)),
                set_info_rc,
            )[1]
        )
        OpenProcess = staticmethod(
            lambda *a: (
                calls.append(("OpenProcess", a)),
                open_process_handle,
            )[1]
        )
        AssignProcessToJobObject = staticmethod(
            lambda *a: (
                calls.append(("AssignProcessToJobObject", a)),
                assign_rc,
            )[1]
        )
        CloseHandle = staticmethod(
            lambda *a: (calls.append(("CloseHandle", a)), 1)[1]
        )

    fake = _FakeKernel32()
    for name in (
        "CreateJobObjectW",
        "SetInformationJobObject",
        "OpenProcess",
        "AssignProcessToJobObject",
        "CloseHandle",
    ):
        setattr(getattr(fake, name), "restype", None)  # type: ignore[attr-defined]

    # ``raising=False``: the exit-code tests also run on Linux and macOS.
    monkeypatch.setattr(_ctypes, "WinDLL", lambda *a, **k: fake, raising=False)
    monkeypatch.setattr(
        launcher.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False
    )
    return fake


def _install_fake_popen(monkeypatch, calls: list, *, rc: int = 0):
    """Install a minimal ``subprocess.Popen`` fake on both the local
    ``subprocess`` reference and the launcher's bound reference.

    Two patches are required because the production module did
    ``import subprocess`` (binding the module to ``launcher.subprocess``)
    AND uses it through that binding inside the function — patching only
    the global ``subprocess`` module's ``Popen`` attribute misses the
    second site on some import orderings.
    """
    import subprocess as _subprocess

    class _FakePopen:
        def __init__(self, args, **kwargs):
            calls.append(("Popen", (tuple(args), kwargs)))
            self.pid = 4242
            self._rc = rc

        def wait(self, timeout=None):
            calls.append(("wait", ()))
            return self._rc

        def terminate(self):
            calls.append(("terminate", ()))

    monkeypatch.setattr(_subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(launcher.subprocess, "Popen", _FakePopen)
    return _FakePopen


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only code path")
def test_spawn_and_wait_windows_sets_kill_on_job_close_limit_flag(monkeypatch):
    """The job-object configuration must include
    ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` (``0x2000``) in
    ``LimitFlags``.

    This is the load-bearing flag of the entire Windows refactor:
    without it the agent process survives the launcher's
    ``TerminateProcess`` and lingers as an orphan holding port 8000
    on the next SCM restart attempt (the user-visible symptom of
    the original install timeout). The existing
    ``test_spawn_and_wait_windows_attaches_job_object`` only checks
    the ``JobObjectExtendedLimitInformation`` *class* arg (=9), not
    the actual flag value — so a future regression that swaps the
    constant for ``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` (0x800) or any
    other value would slip through. This test reads the
    ``LimitFlags`` field out of the byref'd struct at the call site
    via ``ctypes.cast`` to a mirror layout.
    """
    import ctypes as _ctypes
    from ctypes import wintypes

    class _BasicLimitMirror(_ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", _ctypes.c_int64),
            ("PerJobUserTimeLimit", _ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
        ]

    captured_flags: dict[str, int] = {}

    def _capture_set_info(*args):
        if len(args) >= 3:
            byref_arg = args[2]
            try:
                addr = _ctypes.cast(byref_arg, _ctypes.c_void_p).value
                if addr is not None:
                    mirror = _ctypes.cast(
                        addr, _ctypes.POINTER(_BasicLimitMirror)
                    )
                    captured_flags["LimitFlags"] = int(mirror.contents.LimitFlags)
            except (ValueError, _ctypes.ArgumentError):
                pass
        return 1

    calls: list[tuple[str, tuple]] = []
    fake = _install_full_kernel32_fake(monkeypatch, calls)
    fake.SetInformationJobObject = staticmethod(_capture_set_info)
    setattr(
        fake.SetInformationJobObject, "restype", None
    )  # type: ignore[attr-defined]

    _install_fake_popen(monkeypatch, calls, rc=0)

    with pytest.raises(SystemExit):
        launcher._spawn_and_wait_windows(["python.exe", "-m", "mobaide", "run"])

    assert "LimitFlags" in captured_flags, (
        "test could not read LimitFlags from the byref'd struct — the "
        "production code did not call SetInformationJobObject with the "
        "expected (handle, class, byref, size) signature"
    )
    flags = captured_flags["LimitFlags"]
    assert flags & 0x2000, (
        f"LimitFlags=0x{flags:08x} missing JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE "
        f"(0x2000) — without this flag the agent will survive launcher "
        f"termination and orphan-bind port 8000 on the next restart "
        f"(see mobaide/launcher/__main__.py:_spawn_and_wait_windows "
        f"docstring for the exact failure chain)"
    )


class _FakeClock:
    """Stands in for the launcher's ``time`` module; ``sleep`` only advances it."""

    def __init__(self, calls: list | None = None, *, interrupt_sleep: bool = False) -> None:
        self.now = 0.0
        self._calls = calls if calls is not None else []
        self._interrupt_sleep = interrupt_sleep

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self._calls.append(("sleep", (seconds,)))
        if self._interrupt_sleep:
            raise KeyboardInterrupt
        self.now += seconds


def _run_agent_once(monkeypatch, prefix: Path, calls: list, *, rc: int) -> int:
    """Run the Windows hand-off with an agent that ends with ``rc``."""
    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    _install_full_kernel32_fake(monkeypatch, calls)
    _install_fake_popen(monkeypatch, calls, rc=rc)
    monkeypatch.setattr(launcher, "time", _FakeClock(calls))
    with pytest.raises(SystemExit) as excinfo:
        launcher._spawn_and_wait_windows(["python.exe", "-m", "mobaide", "run"])
    return excinfo.value.code


@pytest.mark.parametrize("rc", [0, 75], ids=["stop", "restart-requested"])
def test_deliberate_agent_exit_passes_through_at_once(tmp_path, monkeypatch, capsys, rc):
    """0 must not restart (self-uninstall deletes the files next), and 75 must
    not wait."""
    calls: list[tuple[str, tuple]] = []

    assert _run_agent_once(monkeypatch, tmp_path, calls, rc=rc) == rc
    assert "sleep" not in [name for name, _ in calls]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("rc", [1, 3, 0xC0000005, 0xFFFFFFFF])
def test_agent_crash_waits_then_asks_the_supervisor_for_a_restart(
    tmp_path, monkeypatch, capsys, rc
):
    """Every installed supervisor restarts only on 75, and Task Scheduler does
    not act on exit codes, so any other code would leave the agent stopped. The
    job closes before the wait: a leftover child of the crashed agent could
    still hold its port."""
    _seed_journal(tmp_path, [(100.0, "0.2.0"), (110.0, "0.2.0"), (120.0, "0.2.0"), (130.0, "0.2.0")])
    calls: list[tuple[str, tuple]] = []

    assert _run_agent_once(monkeypatch, tmp_path, calls, rc=rc) == 75

    assert [args for name, args in calls if name == "sleep"] == [(10.0,)]
    job_closed = calls.index(("CloseHandle", (0xDEADBEEF,)))
    assert job_closed < calls.index(("sleep", (10.0,)))
    (line,) = capsys.readouterr().err.splitlines()
    assert f"exit code {rc})" in line and "in 10s" in line


def test_agent_crash_restarts_when_the_log_cannot_be_written(tmp_path, monkeypatch):
    """With a full disk, Python flushes a kept stderr again at exit and turns
    exit code 75 into 120, which the supervisor takes as a stop."""

    class _FullDisk:
        def fileno(self) -> int:
            return 2

        def write(self, _text: str) -> int:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(launcher.sys, "stderr", _FullDisk())

    assert _run_agent_once(monkeypatch, tmp_path, [], rc=1) == 75
    assert launcher.sys.stderr is None


@pytest.mark.parametrize("during", ["run", "delay"])
def test_ctrl_c_stops_the_agent_and_is_not_a_crash(tmp_path, monkeypatch, during):
    """The launcher ends and reaps the agent, and does not exit 75. On Windows
    Ctrl+C cannot end a wait without a timeout, so the fake refuses one while
    the agent runs."""
    _seed_failed_starts(tmp_path, "0.2.0", 0)
    calls: list[tuple[str, tuple]] = []
    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(tmp_path))
    _install_full_kernel32_fake(monkeypatch, calls)

    class _Agent:
        pid = 4242

        def __init__(self, args, **kwargs):
            self.returncode = None
            self._polls = 0

        def wait(self, timeout=None):
            if self.returncode is None:
                assert timeout is not None, "Ctrl+C cannot end this wait"
                self._polls += 1
                if self._polls == 1:
                    raise subprocess.TimeoutExpired("agent", timeout)
                if during == "run":
                    raise KeyboardInterrupt
                self.returncode = 1
            calls.append(("reaped", ()))
            return self.returncode

        def terminate(self):
            if self.returncode is None:
                self.returncode = 1

    monkeypatch.setattr(launcher.subprocess, "Popen", _Agent)
    monkeypatch.setattr(launcher, "time", _FakeClock(calls, interrupt_sleep=True))

    with pytest.raises(SystemExit) as excinfo:
        launcher._spawn_and_wait_windows(["python.exe", "-m", "mobaide", "run"])

    assert excinfo.value.code == 130
    assert calls[-1][0] == "reaped"
    assert ("sleep" in [name for name, _ in calls]) is (during == "delay")
    assert launcher._read_release_state(tmp_path).failed_starts == 0


def test_exit_restart_requested_matches_the_agent_updater():
    """The launcher is import-isolated, so it repeats the constant."""
    assert launcher.EXIT_RESTART_REQUESTED == EXIT_RESTART_REQUESTED


def test_release_state_matches_the_agent(tmp_path):
    """The launcher is import-isolated, so it repeats the file name and the
    fields. With a drift the agent's marks are lost, and healthy releases are
    rolled back."""
    assert tmp_path / launcher.RELEASE_STATE_FILE == InstallLayout(tmp_path).release_state_file
    assert [(f.name, f.type, f.default) for f in fields(launcher._ReleaseState)] == [
        (f.name, f.type, f.default) for f in fields(ReleaseState)
    ]


def test_crash_delay_grows_and_a_stable_run_resets_it(tmp_path):
    """Each boot is a new process, so the delays follow from the journal alone.
    The restarts up to a rollback stay fast."""
    clock = _FakeClock()

    def boot(run_seconds: float) -> float:
        launcher._append_boot_journal(tmp_path, "0.2.0", clock.now)
        clock.now += run_seconds
        delay = launcher._crash_restart_delay(tmp_path, run_seconds)
        clock.sleep(delay)
        return delay

    assert [boot(1.0) for _ in range(12)] == [
        5, 5, 5, 10, 20, 40, 80, 160, 300, 300, 300, 300,
    ]
    assert boot(launcher.STABLE_RUN_SECONDS) == 5
    assert [boot(1.0) for _ in range(4)] == [5, 5, 5, 10]


class _Computer:
    """An install whose supervisor starts the real launcher again and again, on a
    fake clock. Windows and POSIX differ in who sees the end of the agent, so
    ``run`` takes the real hand-off of the platform; only the agent is a stub,
    with the real agent half of the release state."""

    _EXIT_CODES = {"crash": 1, "restart": EXIT_RESTART_REQUESTED, "stop": 0}

    def __init__(self, prefix: Path, platform: str, monkeypatch) -> None:
        self.prefix = prefix
        self.clock = _FakeClock()
        self.clock.now = 100_000.0
        self.started: list[tuple[float, str]] = []
        self._agent: Callable[[list[str]], int]
        monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
        monkeypatch.setattr(sys, "argv", ["launcher"])
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(conftest, "IS_WINDOWS", platform == "win32")
        monkeypatch.setattr(launcher, "time", self.clock)
        _install_full_kernel32_fake(monkeypatch, [])
        computer = self

        class _Agent:
            pid = 4242

            def __init__(self, args, **kwargs) -> None:
                self._rc = computer._agent(args)

            def wait(self, timeout=None) -> int:
                return self._rc

        def execv(path: str, args: list[str]) -> None:
            computer._agent(args)
            computer.clock.now += 5
            raise SystemExit

        monkeypatch.setattr(launcher.subprocess, "Popen", _Agent)
        monkeypatch.setattr(launcher.os, "execv", execv)

    def install(self, *versions: str) -> None:
        """Lay out the releases; the last one is current."""
        for version in versions:
            make_release(self.prefix, version)
        _set_current_version(self.prefix, versions[-1])

    def run(self, end: str, *, seconds: float = 1.0, proven: bool = False) -> str:
        """One start until the supervisor is ready for the next one. Returns the
        release that ran."""

        def agent(args: list[str]) -> int:
            version = Path(args[0]).parents[2].name
            self.started.append((self.clock.now, version))
            self.clock.now += seconds
            state = ReleaseStateFile(InstallLayout(self.prefix).release_state_file, version)
            if proven:
                assert state.mark_proven()
            if end != "crash":
                state.clear_pending()
            return self._EXIT_CODES[end]

        self._agent = agent
        with pytest.raises(SystemExit):
            launcher.main()
        return self.started[-1][1]

    def rolled_back_from(self) -> str | None:
        return launcher._read_rolled_back_from(self.prefix)


@pytest.fixture(params=["win32", "linux"])
def computer(request, tmp_path, monkeypatch) -> _Computer:
    return _Computer(tmp_path, request.param, monkeypatch)


@pytest.mark.parametrize("seconds", [1.0, 120.0], ids=["at-start", "after-2-minutes"])
def test_new_release_rolls_back_after_three_failed_starts(computer, seconds):
    """The requested restart and the clean stop in between neither count nor
    start the count again."""
    computer.install("0.1.0", "0.2.0")

    ends = ["crash", "restart", "crash", "stop", "crash"]
    assert [computer.run(end, seconds=seconds) for end in ends] == ["0.2.0"] * 5
    assert computer.rolled_back_from() is None

    assert computer.run("restart") == "0.1.0"
    assert launcher._read_current_version(computer.prefix) == "0.1.0"
    assert computer.rolled_back_from() == "0.2.0"


def test_restarts_and_the_clock_do_not_roll_back(computer):
    """Quick staged updates are not failures, and neither are journal lines from
    before the clock was set back. The launchers of older releases still count the
    boots in the journal, so it keeps its format."""
    computer.install("0.1.0", "0.2.0")
    ahead = [(computer.clock.now + 3600 * n, "0.2.0") for n in (1, 2, 3)]
    _seed_journal(computer.prefix, ahead)

    assert [computer.run("restart") for _ in range(5)] == ["0.2.0"] * 5

    assert computer.clock.now - computer.started[0][0] < 60
    assert launcher._read_release_state(computer.prefix).failed_starts == 0
    journal = (computer.prefix / launcher.JOURNAL_NAME).read_text(encoding="utf-8")
    assert journal == "".join(f"{at:.3f} {v}\n" for at, v in [*ahead, *computer.started])


def test_proven_release_is_not_rolled_back(computer):
    """A later failure is the computer's, such as a busy port. A rollback would
    not help, and it would block the newest release."""
    computer.install("0.1.0", "0.2.0")
    computer.run("crash")
    computer.run("crash")
    computer.run("crash", seconds=600, proven=True)

    assert [computer.run("crash") for _ in range(10)] == ["0.2.0"] * 10
    assert computer.rolled_back_from() is None


def test_bad_release_gets_a_new_trial_when_it_is_installed_again(computer):
    """The rollback target can be older than the state file and leave it as it is,
    so the failed starts must be gone at the rollback itself."""
    computer.install("0.1.0", "0.2.0")
    _seed_failed_starts(computer.prefix, "0.2.0")
    assert computer.run("crash") == "0.1.0"

    # "Install now", as StagedBinaryUpdater does it.
    _set_current_version(computer.prefix, "0.2.0")
    (computer.prefix / launcher.ROLLED_BACK_FROM_NAME).unlink()

    assert [computer.run("crash") for _ in range(4)] == ["0.2.0"] * 3 + ["0.1.0"]


def test_rollbacks_only_go_down(computer, monkeypatch):
    """With a fault that hits every release, the releases must not replace each
    other forever."""
    monkeypatch.setenv(launcher.KEEP_RELEASES_ENV, "3")
    computer.install("0.1.0", "0.2.0", "0.3.0")

    assert [computer.run("crash") for _ in range(12)] == (
        ["0.3.0"] * 3 + ["0.2.0"] * 3 + ["0.1.0"] * 6
    )


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b'{"version": "0.2.0", "failed_st',
        b"[3]",
        b'{"version": "0.2.0", "failed_starts": "3"}',
        b"\xff\xfe",
    ],
    ids=["empty", "cut-off", "no-object", "wrong-type", "not-utf-8"],
)
def test_damaged_release_state_starts_a_new_trial(computer, content):
    computer.install("0.1.0", "0.2.0")
    state_file = computer.prefix / launcher.RELEASE_STATE_FILE
    state_file.parent.mkdir()
    state_file.write_bytes(content)

    assert [computer.run("crash") for _ in range(4)] == ["0.2.0"] * 3 + ["0.1.0"]


def test_release_state_that_cannot_be_written_does_not_stop_the_boot(computer):
    computer.install("0.1.0", "0.2.0")
    (computer.prefix / "run").write_text("in the way", encoding="utf-8")

    assert [computer.run("crash") for _ in range(4)] == ["0.2.0"] * 4


@pytest.mark.parametrize("computer", ["win32"], indirect=True)
def test_bad_update_rolls_back_in_time_after_many_boots_of_the_old_release(computer):
    """Boots of the old release must not lengthen the restart delays of the new
    one, or its rollback would come late."""
    computer.install("0.1.0", "0.2.0")
    now = computer.clock.now
    _seed_journal(computer.prefix, [(now - 60 * n, "0.1.0") for n in range(10, 0, -1)])

    for _ in range(4):
        computer.run("crash")

    assert computer.started == [
        (now, "0.2.0"), (now + 6, "0.2.0"), (now + 12, "0.2.0"), (now + 18, "0.1.0"),
    ]


@pytest.mark.parametrize("computer", ["win32"], indirect=True)
def test_two_bad_releases_do_not_restart_forever_with_short_delays(computer):
    """A rollback starts a new streak, so the limit must hold across it: at most
    15 starts per hour once the delay had time to grow."""
    computer.install("0.1.0", "0.2.0")
    start = computer.clock.now

    while computer.clock.now < start + 3 * 3600:
        computer.run("crash")

    last_hour = [at for at, _ in computer.started if at >= start + 2 * 3600]
    assert len(last_hour) <= 15, computer.started[:24]


@pytest.mark.parametrize(
    ("times", "delay"),
    [
        ([], 5),
        ([5000.0, 5010.0, 5020.0, 5030.0, 5040.0, 1000.0], 5),
        ([5000.0, 5010.0, 1000.0, 1010.0, 1020.0, 1030.0], 10),
    ],
    ids=["no-journal", "clock-just-set-back", "streak-since-clock-set-back"],
)
def test_crash_delay_with_a_clock_set_back(tmp_path, times, delay):
    if times:
        _seed_journal(tmp_path, [(ts, "0.2.0") for ts in times])
    assert launcher._crash_restart_delay(tmp_path, 1.0) == delay


@pytest.fixture
def supervisor_files(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """The installed supervisor and the copy beside the launcher module."""
    monkeypatch.setattr(sys, "platform", "win32")
    installed = tmp_path / "prefix" / launcher.SUPERVISOR_FILE
    installed.parent.mkdir(parents=True)
    package = tmp_path / "wheel"
    package.mkdir()
    monkeypatch.setattr(launcher, "__file__", str(package / "__main__.py"))
    return installed, package / launcher.SHIPPED_SUPERVISOR_NAME


def _supervisor(version: int | None, body: str = "pass") -> bytes:
    line = "" if version is None else f"SUPERVISOR_VERSION = {version}\r\n"
    return f'"""Supervisor."""\r\n{line}{body}\r\n'.encode()


@pytest.mark.parametrize(
    ("installed_version", "shipped_version", "replaced"),
    [(1, 2, True), (9, 10, True), (None, 1, True), (2, 2, False), (3, 2, False), (None, None, False)],
)
def test_supervisor_file_is_replaced_only_by_a_higher_version(
    supervisor_files, capsys, installed_version, shipped_version, replaced
):
    """It never goes down: after a rollback the older release must not bring
    its older supervisor back."""
    installed, shipped = supervisor_files
    old, new = _supervisor(installed_version, "old = 1"), _supervisor(shipped_version, "new = 1")
    installed.write_bytes(old)
    shipped.write_bytes(new)

    launcher._sync_supervisor_file(installed.parent.parent)

    assert installed.read_bytes() == (new if replaced else old)
    assert [p.name for p in installed.parent.iterdir()] == [installed.name]
    assert len(capsys.readouterr().err.splitlines()) == (1 if replaced else 0)


@pytest.mark.parametrize("fault", ["does-not-compile", "not-shipped", "write-error"])
def test_supervisor_file_survives_a_failed_update(
    supervisor_files, monkeypatch, capsys, fault
):
    """A broken supervisor has no rollback, and a failure must not stop the boot."""
    installed, shipped = supervisor_files
    old = _supervisor(1)
    installed.write_bytes(old)
    if fault != "not-shipped":
        shipped.write_bytes(_supervisor(2, "def broken(" if fault == "does-not-compile" else "pass"))
    if fault == "write-error":
        def refuse(src, dst):
            raise PermissionError(13, "in use")

        monkeypatch.setattr(launcher.os, "replace", refuse)

    launcher._sync_supervisor_file(installed.parent.parent)

    assert installed.read_bytes() == old
    assert [p.name for p in installed.parent.iterdir()] == [installed.name]
    assert len(capsys.readouterr().err.splitlines()) == 1


def test_supervisor_file_is_not_created_when_none_is_installed(supervisor_files, capsys):
    """A source or developer run has no supervisor."""
    installed, shipped = supervisor_files
    shipped.write_bytes(_supervisor(1))

    launcher._sync_supervisor_file(installed.parent.parent)

    assert list(installed.parent.iterdir()) == []
    assert capsys.readouterr().err == ""


def test_supervisor_file_is_not_written_through_a_link(supervisor_files, tmp_path):
    installed, shipped = supervisor_files
    shipped.write_bytes(_supervisor(2))
    installed.parent.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / installed.name).write_bytes(_supervisor(1))
    try:
        import _winapi
    except ImportError:
        installed.parent.symlink_to(elsewhere, target_is_directory=True)
    else:
        _winapi.CreateJunction(str(elsewhere), str(installed.parent))

    launcher._sync_supervisor_file(installed.parent.parent)

    assert (elsewhere / installed.name).read_bytes() == _supervisor(1)
