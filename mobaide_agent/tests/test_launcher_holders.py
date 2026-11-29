"""Cover what the launcher does about PTY holders.

Terminal sessions can outlive the agent in holder processes
(``PERSIST_TERMINAL_SESSIONS``). A holder runs the interpreter of the release
that started it, so the launcher must not prune that release while the holder
lives. And a rollback can boot a release from before the feature: nothing in
it would show or stop the holders' sessions, so the launcher ends them first.

The launcher imports nothing from the package. It reads the record each
holder writes beside its socket and ends a holder with its own copy of the
SHUTDOWN frame; the holders here are real ones, so a drift of either shows.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from mobaide.core.held_pty import holder_namespace
from mobaide.launcher import __main__ as launcher
from tests.conftest import make_release, release_names, skip_if_not_linux

from .held_pty_support import detached_holder, make_runtime, pid_alive, wait_until

pytestmark = [skip_if_not_linux, pytest.mark.timeout(60)]


def _ended_pid() -> int:
    """The pid of a process that ran and is gone."""
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    return process.pid


def _write_record_text(prefix: Path, text: str) -> Path:
    """Put ``text`` where a holder writes its record; return the folder."""
    directory = prefix / "run" / "pty-0123456789ab"
    directory.mkdir(parents=True, mode=0o700)
    (directory / "s1.json").write_text(text, encoding="utf-8")
    return directory


def _write_record(prefix: Path, release: str, holder_pid: int) -> Path:
    return _write_record_text(
        prefix,
        json.dumps({
            "session_id": "s1",
            "holder_pid": holder_pid,
            "child_pid": holder_pid,
            "release": release,
            "started_at": 0.0,
        }),
    )


def test_prune_keeps_a_release_a_running_holder_was_started_from(tmp_path):
    for version in ("0.1.0", "0.1.5", "0.2.0", "0.3.0"):
        make_release(tmp_path, version)
    _write_record(tmp_path, "0.1.0", os.getpid())

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)

    # On top of the two kept anyway: the holder's interpreter lives there.
    assert pruned == ["0.1.5"]
    assert release_names(tmp_path) == {"0.3.0", "0.2.0", "0.1.0"}


def test_prune_drops_a_release_whose_holder_is_gone(tmp_path):
    for version in ("0.1.0", "0.2.0", "0.3.0"):
        make_release(tmp_path, version)
    _write_record(tmp_path, "0.1.0", _ended_pid())

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)

    assert pruned == ["0.1.0"]
    assert release_names(tmp_path) == {"0.3.0", "0.2.0"}


def test_a_holder_folder_open_to_other_users_is_not_read(tmp_path):
    # Another user could have put the record there, and a socket beside it:
    # the launcher would keep a release for it, and send to that socket.
    for version in ("0.1.0", "0.2.0", "0.3.0"):
        make_release(tmp_path, version)
    directory = _write_record(tmp_path, "0.1.0", os.getpid())
    directory.chmod(0o750)

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)
    ended = launcher._end_holders_before(tmp_path, "0.3.0")

    assert pruned == ["0.1.0"]
    assert ended == 0


@pytest.mark.parametrize(
    "record",
    [
        '{"release": "0.1.0", "holder_pid": 0}',
        '{"release": "0.1.0", "holder_pid": -1}',
        '{"release": "0.1.0", "holder_pid": 18446744073709551616}',
        '{"release": "0.1.0", "holder_pid": 1e999}',
        "[" * 100_000,
    ],
    ids=["pid_zero", "pid_negative", "pid_too_large", "pid_infinite", "nested_too_deep"],
)
def test_a_record_with_unusable_values_neither_stops_the_boot_nor_keeps_a_release(
    tmp_path, record
):
    # The record is a file on disk. Signal 0 to pid 0 or -1 goes to this
    # process's own group, or to every process: such a "holder" would read as
    # running for ever.
    for version in ("0.1.0", "0.2.0", "0.3.0"):
        make_release(tmp_path, version)
    _write_record_text(tmp_path, record)

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)
    ended = launcher._end_holders_before(tmp_path, "0.3.0")

    assert pruned == ["0.1.0"]
    assert ended == 0


def _start_holder(prefix: Path, release: str) -> int:
    """Start a holder as the agent of ``release`` did, then let go of it as
    that agent's exit does. Returns the pid of its CLI."""
    runtime = make_runtime(
        prefix, namespace=holder_namespace(prefix, 8765), release=release,
    )
    return detached_holder(runtime, "s1")


def test_holders_are_ended_before_a_release_from_before_the_feature_boots(holder_home):
    make_release(holder_home, "0.1.0")
    pid = _start_holder(holder_home, release="0.9.0")

    ended = launcher._end_holders_before(holder_home, "0.1.0")

    assert ended == 1
    wait_until(lambda: not pid_alive(pid))


def test_a_holder_that_does_not_answer_loses_its_socket_and_its_record(
    holder_home, monkeypatch
):
    # The agent of the release that boots would never remove them, and a
    # holder that hangs ends its CLI once its socket file is gone. After this
    # call the launcher replaces its own process with the release's: what is
    # not removed by then stays.
    make_release(holder_home, "0.1.0")
    directory = _write_record(holder_home, "0.9.0", os.getpid())
    silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    silent.bind(str(directory / "s1.sock"))
    silent.listen(1)
    monkeypatch.setattr(launcher, "_HOLDER_END_SECONDS", 0.2)
    end_holder = launcher._end_holder

    def end_holder_late(socket_path: Path) -> None:
        # A worker thread that gets the CPU late: the result must not
        # depend on it.
        time.sleep(0.2)
        end_holder(socket_path)

    monkeypatch.setattr(launcher, "_end_holder", end_holder_late)

    try:
        launcher._end_holders_before(holder_home, "0.1.0")
        left = sorted(path.name for path in directory.iterdir())
    finally:
        silent.close()

    assert left == []


def test_holders_stay_when_the_release_to_boot_knows_them(holder_home):
    release = make_release(holder_home, "0.9.0")
    holder_script = (
        release / "venv" / "lib" / "python3.12" / "site-packages"
        / "mobaide" / "core" / "pty_holder.py"
    )
    holder_script.parent.mkdir(parents=True)
    holder_script.write_text("", encoding="utf-8")
    pid = _start_holder(holder_home, release="0.9.0")

    ended = launcher._end_holders_before(holder_home, "0.9.0")

    assert ended == 0
    assert pid_alive(pid)
    assert launcher._held_releases(holder_home) == {"0.9.0"}
