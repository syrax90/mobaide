"""Cover the launcher's on-boot garbage collection of old release dirs.

The launcher prunes superseded ``releases/<v>/`` dirs on every boot,
keeping the current version plus the rollback target (the highest-versioned
sibling with a usable venv). These tests poke ``_prune_old_releases`` and
``_resolve_keep_releases`` directly, building a fake ``<prefix>/releases``
layout the same way ``test_launcher_rollback.py`` does.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mobaide.launcher import __main__ as launcher
from tests.conftest import (
    make_release,
    release_names,
    skip_if_not_linux,
    skip_if_not_windows,
)


def test_prune_keeps_current_and_rollback_target(tmp_path):
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.2.0", keep=2)

    assert pruned == ["0.1.0"]
    assert set(kept) == {"0.2.0", "0.1.5"}
    assert release_names(tmp_path) == {"0.2.0", "0.1.5"}


def test_prune_ignores_incomplete_release(tmp_path):
    """A release swapped into place but not yet finalized (no ``.installed``
    sentinel, no console script) is invisible to prune: it is neither counted
    toward ``keep`` nor a deletion candidate — a concurrent updater may still be
    finalizing it, and reclaiming it is the updater's staleness-gated job."""
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")
    make_release(tmp_path, "0.3.0", complete=False)  # higher, but unfinalized

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.2.0", keep=2)

    # keep=2 retains current 0.2.0 + highest COMPLETE sibling 0.1.5; the oldest
    # complete release 0.1.0 is pruned. 0.3.0 is invisible to both lists and
    # survives untouched (its higher version does NOT consume a keep slot).
    assert pruned == ["0.1.0"]
    assert "0.3.0" not in kept
    assert (tmp_path / "releases" / "0.3.0").exists()
    assert release_names(tmp_path) == {"0.2.0", "0.1.5", "0.3.0"}


def test_prune_keeps_current_when_not_highest(tmp_path):
    """Post-rollback the current version is below a sibling on disk. The
    current version must survive, and the kept sibling is the rollback
    target (the highest other) — never the next-lower version."""
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.1.5", keep=2)

    assert pruned == ["0.1.0"]
    assert set(kept) == {"0.1.5", "0.2.0"}
    assert release_names(tmp_path) == {"0.1.5", "0.2.0"}


@pytest.mark.parametrize(
    ("on_disk", "current", "pruned"),
    [(["0.1.0", "0.2.0", "0.3.0"], "0.3.0", ["0.2.0"]), (["0.1.0", "0.2.0"], "0.1.0", [])],
    ids=["after-a-newer-install", "right-after-the-rollback"],
)
def test_prune_removes_the_rolled_back_release_first(tmp_path, on_disk, current, pruned):
    """The launcher never rolls back to it. If it took the place of the working
    release, a newer release that fails too would have no rollback target."""
    for version in on_disk:
        make_release(tmp_path, version)
    launcher._write_rolled_back_from(tmp_path, "0.2.0")

    assert launcher._prune_old_releases(tmp_path, current, keep=2)[1] == pruned


def test_prune_orders_versions_numerically_not_lexically(tmp_path):
    """Retention ranks releases by numeric version, not string order.

    Lexically ``"0.9.0" > "0.10.0" > "0.2.0"`` (because ``'9' > '1'``), which
    would prune the newest build ``0.10.0`` and keep an older one. The prune
    must instead keep the numerically-highest sibling (the real rollback
    target). With current ``0.10.0`` and keep=2 the kept set is
    ``{0.10.0, 0.9.0}`` and ``0.2.0`` is pruned."""
    make_release(tmp_path, "0.2.0")
    make_release(tmp_path, "0.9.0")
    make_release(tmp_path, "0.10.0")

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.10.0", keep=2)

    assert pruned == ["0.2.0"]
    assert set(kept) == {"0.10.0", "0.9.0"}
    assert release_names(tmp_path) == {"0.10.0", "0.9.0"}


def test_prune_keeps_numeric_rollback_target_when_current_not_highest(tmp_path):
    """Numeric ordering also drives the rollback-target pick after a rollback.

    Current is ``0.9.0`` while ``0.10.0`` (numerically newer, lexically older)
    is on disk. The kept set must be current ``0.9.0`` plus the numerically
    highest sibling ``0.10.0`` — never the lexical winner — pruning ``0.2.0``."""
    make_release(tmp_path, "0.2.0")
    make_release(tmp_path, "0.9.0")
    make_release(tmp_path, "0.10.0")

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.9.0", keep=2)

    assert pruned == ["0.2.0"]
    assert set(kept) == {"0.9.0", "0.10.0"}
    assert release_names(tmp_path) == {"0.9.0", "0.10.0"}


def test_prune_is_noop_at_keep_count(tmp_path):
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.2.0")

    _, pruned = launcher._prune_old_releases(tmp_path, "0.2.0", keep=2)

    assert pruned == []
    assert release_names(tmp_path) == {"0.1.0", "0.2.0"}


def test_prune_leaves_foreign_and_incomplete_dirs(tmp_path):
    """Non-version dirs and a parseable-but-venvless dir (a foreign dir or
    a half-staged release) are never deletion candidates — only surplus
    valid releases beyond ``keep`` are pruned, and the skipped dirs survive
    untouched alongside them."""
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")
    (tmp_path / "releases" / "tmp").mkdir(parents=True)
    (tmp_path / "releases" / "bin").mkdir(parents=True)
    (tmp_path / "releases" / "0.0.9").mkdir(parents=True)  # no venv

    _, pruned = launcher._prune_old_releases(tmp_path, "0.2.0", keep=2)

    assert pruned == ["0.1.0"]
    assert release_names(tmp_path) == {"0.2.0", "0.1.5", "tmp", "bin", "0.0.9"}


def test_prune_skips_version_dir_without_venv(tmp_path):
    """A version dir lacking a venv interpreter is neither pruned nor counted
    as a keeper — only real releases participate. With three real releases and
    keep=2, the venvless ``0.2.0`` is ignored so the kept set is the current
    ``0.3.0`` plus the next real release ``0.1.5``, and ``0.1.0`` is pruned."""
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.3.0")
    (tmp_path / "releases" / "0.2.0").mkdir(parents=True)  # parseable, no venv

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)

    assert pruned == ["0.1.0"]
    assert "0.2.0" in release_names(tmp_path)  # venvless dir untouched
    assert "0.3.0" in release_names(tmp_path)
    assert "0.1.5" in release_names(tmp_path)
    assert "0.1.0" not in release_names(tmp_path)


def test_prune_when_current_version_dir_absent(tmp_path):
    """The keep-set is seeded with ``current_version`` by name, so it consumes
    a keep slot even when no matching dir is on disk (a fresh-install pointer,
    or a current release whose venv is gone). With keep=2 that leaves room for
    exactly one real sibling (the newest, as the rollback target); the rest are
    pruned. The absent current is never itself a deletion candidate."""
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)

    assert set(pruned) == {"0.1.5", "0.1.0"}
    assert kept == ["0.2.0"]
    assert release_names(tmp_path) == {"0.2.0"}


def test_prune_rmtree_failure_is_best_effort(tmp_path, monkeypatch, capsys):
    """A failed deletion (e.g. a Windows file lock) is logged and the dir
    retained; the next eligible release is still pruned and no error
    escapes. What stays must not count as a release: it took the place of the
    working one at the next prune."""
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")
    make_release(tmp_path, "0.3.0")

    def flaky_rmtree(path):
        if Path(path).name == "0.1.5":
            raise OSError("locked")

    monkeypatch.setattr(launcher.shutil, "rmtree", flaky_rmtree)

    kept, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)

    assert pruned == ["0.1.0"]
    assert "0.1.5" in kept
    assert "0.1.5" in capsys.readouterr().err
    assert launcher._is_release_complete(tmp_path / "releases" / "0.1.5")
    make_release(tmp_path, "0.1.2")
    kept, _ = launcher._prune_old_releases(tmp_path, "0.3.0", keep=2)
    assert "0.1.5" not in kept


def test_prune_respects_keep_override(tmp_path):
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")
    make_release(tmp_path, "0.3.0")

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0", keep=3)

    assert pruned == ["0.1.0"]
    assert release_names(tmp_path) == {"0.3.0", "0.2.0", "0.1.5"}


def test_prune_reads_keep_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv(launcher.KEEP_RELEASES_ENV, "3")
    make_release(tmp_path, "0.1.0")
    make_release(tmp_path, "0.1.5")
    make_release(tmp_path, "0.2.0")
    make_release(tmp_path, "0.3.0")

    _, pruned = launcher._prune_old_releases(tmp_path, "0.3.0")

    assert pruned == ["0.1.0"]
    assert release_names(tmp_path) == {"0.3.0", "0.2.0", "0.1.5"}


@pytest.mark.parametrize(
    "value,expected",
    [
        ("3", 3),
        ("5", 5),
        ("1", 2),   # clamped to the floor
        ("0", 2),   # clamped to the floor
        ("-4", 2),  # clamped to the floor
        ("abc", 2),  # non-int -> default
        ("", 2),     # empty -> default
    ],
)
def test_resolve_keep_releases(monkeypatch, value, expected):
    monkeypatch.setenv(launcher.KEEP_RELEASES_ENV, value)
    assert launcher._resolve_keep_releases() == expected


def test_resolve_keep_releases_defaults_when_unset(monkeypatch):
    monkeypatch.delenv(launcher.KEEP_RELEASES_ENV, raising=False)
    assert launcher._resolve_keep_releases() == launcher.DEFAULT_KEEP_RELEASES


_NOW = 2_000_000_000.0
_GRACE = launcher.MANAGED_PYTHON_GRACE_SECONDS


def _python_tree(
    prefix: Path, name: str, *, age: float, installed_age: float | None = None
) -> Path:
    """An agent Python ``<prefix>/python/<name>`` whose dir is ``age``
    seconds old and whose ``.installed`` marker is ``installed_age``
    seconds old (the same age when None)."""
    tree = prefix / "python" / name
    (tree / "bin").mkdir(parents=True)
    marker = tree / ".installed"
    marker.touch()
    marker_time = _NOW - (age if installed_age is None else installed_age)
    os.utime(marker, (marker_time, marker_time))
    os.utime(tree, (_NOW - age, _NOW - age))
    return tree


def _venv_uses(release_dir: Path, tree: Path) -> None:
    """Write the ``pyvenv.cfg`` a venv built on ``tree`` has."""
    venv = release_dir / "venv"
    venv.mkdir(parents=True, exist_ok=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {tree / 'bin'}\ninclude-system-site-packages = false\n",
        encoding="utf-8",
    )


@skip_if_not_linux
def test_prune_managed_pythons_removes_only_old_trees_no_release_uses(tmp_path):
    """A tree is removed once no release venv names it, the updater's
    staging release included, and it is older than the grace period. A tree
    an update just unpacked keeps the dir mtime of its archive, so the fresh
    ``.installed`` marker is what spares it."""
    current = _python_tree(tmp_path, "cpython-3.13.10+20250701", age=2 * _GRACE)
    rollback = _python_tree(tmp_path, "cpython-3.13.9+20250601", age=30 * _GRACE)
    staging = _python_tree(tmp_path, "cpython-3.13.11+20250801", age=2 * _GRACE)
    just_unpacked = _python_tree(
        tmp_path, "cpython-3.13.12+20250901", age=30 * _GRACE, installed_age=60,
    )
    unused = _python_tree(tmp_path, "cpython-3.13.8+20250501", age=30 * _GRACE)
    _venv_uses(make_release(tmp_path, "0.2.0"), current)
    _venv_uses(make_release(tmp_path, "0.1.0"), rollback)
    _venv_uses(tmp_path / "releases" / ".staging-0.3.0-4242", staging)

    pruned = launcher._prune_managed_pythons(tmp_path, _NOW)

    assert pruned == [unused.name]
    assert {p.name for p in (tmp_path / "python").iterdir()} == {
        current.name, rollback.name, staging.name, just_unpacked.name,
    }


@skip_if_not_linux
@pytest.mark.parametrize("case", ["unreadable-venv-config", "symlinked-python-dir"])
def test_prune_managed_pythons_removes_nothing_it_cannot_judge(tmp_path, case):
    """A ``pyvenv.cfg`` that cannot be read may name any tree, so nothing
    is removed. A ``<prefix>/python`` that is a link is never followed."""
    if case == "symlinked-python-dir":
        elsewhere = tmp_path / "elsewhere"
        unused = _python_tree(elsewhere, "cpython-3.13.8+20250501", age=30 * _GRACE)
        (tmp_path / "python").symlink_to(elsewhere / "python", target_is_directory=True)
        make_release(tmp_path, "0.2.0")
    else:
        unused = _python_tree(tmp_path, "cpython-3.13.8+20250501", age=30 * _GRACE)
        (make_release(tmp_path, "0.2.0") / "venv" / "pyvenv.cfg").mkdir()

    pruned = launcher._prune_managed_pythons(tmp_path, _NOW)

    assert pruned == []
    assert unused.is_dir()


def _windows_python_tree(prefix: Path, name: str, *, age: float = 30 * _GRACE) -> Path:
    """An agent Python laid out as python-build-standalone ships it for
    Windows: the interpreters and their DLLs at the top of the tree."""
    tree = _python_tree(prefix, name, age=age)
    for file in ("python.exe", "pythonw.exe", "python313.dll", "python3.dll"):
        (tree / file).write_bytes(b"")
    os.utime(tree, (_NOW - age, _NOW - age))
    return tree


def _windows_venv_uses(venv: Path, home: str) -> Path:
    """Write the ``pyvenv.cfg`` a Windows venv built on the Python in
    ``home`` has: ``home`` is the tree itself, with backslashes."""
    venv.mkdir(parents=True, exist_ok=True)
    cfg = venv / "pyvenv.cfg"
    cfg.write_text(
        f"home = {home}\n"
        "include-system-site-packages = false\n"
        "version = 3.13.17\n"
        f"executable = {home}\\python.exe\n"
        f"command = {home}\\python.exe -m venv --without-pip {venv}\n",
        encoding="utf-8",
    )
    return cfg


def test_prune_managed_pythons_on_windows_keeps_every_tree_a_venv_names(
    tmp_path, monkeypatch
):
    """A Windows venv names its Python as ``<prefix>\\python\\<tree>``, with
    backslashes, no ``bin`` and any letter case, and the supervisor's venv
    ``svc\\runtime`` runs on a tree of its own. Each of these trees stays:
    removing one would break the current release, its rollback target or the
    Scheduled Task. A tree none of them names goes."""
    monkeypatch.setattr(sys, "platform", "win32")
    current = _windows_python_tree(tmp_path, "cpython-3.13.18+20261124")
    rollback = _windows_python_tree(tmp_path, "cpython-3.13.17+20261001")
    supervisor = _windows_python_tree(tmp_path, "cpython-3.13.16+20260901")
    unused = _windows_python_tree(tmp_path, "cpython-3.13.9+20250601")
    agent = r"C:\Program Files\MobaideAgent"
    _windows_venv_uses(make_release(tmp_path, "0.2.0") / "venv", rf"{agent}\python\{current.name}")
    _windows_venv_uses(make_release(tmp_path, "0.1.0") / "venv", rf"{agent.upper()}\Python\{rollback.name}")
    _windows_venv_uses(tmp_path / "svc" / "runtime", rf"{agent}\python\{supervisor.name}")

    pruned = launcher._prune_managed_pythons(tmp_path, _NOW)

    assert pruned == [unused.name]
    assert {p.name for p in (tmp_path / "python").iterdir()} == {
        current.name, rollback.name, supervisor.name,
    }


@skip_if_not_windows
def test_prune_managed_pythons_keeps_a_tree_a_process_still_runs_on(tmp_path):
    """The supervisor keeps the Python it started on until its next start,
    after its venv already names another tree. Windows refuses to delete the
    ``python3X.dll`` of a Python in use, and then the tree stays whole; it
    goes at a later boot, once nothing runs on it."""
    make_release(tmp_path, "0.2.0")
    unused = _windows_python_tree(tmp_path, "cpython-3.13.9+20250601")
    stdlib = unused / "Lib" / "os.py"
    stdlib.parent.mkdir()
    stdlib.write_text("", encoding="utf-8")
    os.utime(unused, (_NOW - 30 * _GRACE, _NOW - 30 * _GRACE))

    with open(unused / "python313.dll", "rb"):
        assert launcher._prune_managed_pythons(tmp_path, _NOW) == []
        assert stdlib.is_file()
        assert (unused / "python.exe").is_file()

    assert launcher._prune_managed_pythons(tmp_path, _NOW) == [unused.name]
    assert not unused.exists()


@pytest.mark.parametrize(
    "case", ["agent-python", "tree-outside-the-python-dir", "incomplete-tree"],
)
def test_supervisor_moves_only_to_a_complete_agent_python_of_the_prefix(
    tmp_path, monkeypatch, case
):
    """The Scheduled Task runs the elevated supervisor through
    ``svc\\runtime``, whose ``home`` the launcher points at the Python of the
    release it starts, so the tree the supervisor ran on can go later. Only
    a complete tree directly in ``<prefix>\\python`` qualifies: any other
    folder keeps the supervisor where it is."""
    monkeypatch.setattr(sys, "platform", "win32")
    running = _windows_python_tree(tmp_path, "cpython-3.13.17+20261001")
    elsewhere = tmp_path / "elsewhere" if case == "tree-outside-the-python-dir" else tmp_path
    release_python = _windows_python_tree(elsewhere, "cpython-3.13.18+20261124")
    if case == "incomplete-tree":
        (release_python / ".installed").unlink()
    _windows_venv_uses(make_release(tmp_path, "0.2.0") / "venv", str(release_python))
    runtime_cfg = _windows_venv_uses(tmp_path / "svc" / "runtime", str(running))
    before = runtime_cfg.read_text(encoding="utf-8")

    launcher._sync_supervisor_python(tmp_path, "0.2.0")

    if case == "agent-python":
        assert runtime_cfg.read_text(encoding="utf-8") == (
            f"home = {release_python}\n"
            "include-system-site-packages = false\n"
            "version = 3.13.18\n"
            f"executable = {release_python / 'python.exe'}\n"
        )
    else:
        assert runtime_cfg.read_text(encoding="utf-8") == before
    assert {p.name for p in runtime_cfg.parent.iterdir()} == {"pyvenv.cfg"}


def test_supervisor_moves_although_a_venv_config_is_not_utf8(tmp_path, monkeypatch):
    """The launcher points the supervisor's venv at the release's Python
    before every Windows start, so a ``pyvenv.cfg`` with bytes that are not
    UTF-8 (a prompt in the ANSI code page) must not stop the agent from
    starting, nor keep the supervisor on the Python it ran on."""
    monkeypatch.setattr(sys, "platform", "win32")
    running = _windows_python_tree(tmp_path, "cpython-3.13.17+20261001")
    release_python = _windows_python_tree(tmp_path, "cpython-3.13.18+20261124")
    release_cfg = _windows_venv_uses(
        make_release(tmp_path, "0.2.0") / "venv", str(release_python)
    )
    runtime_cfg = _windows_venv_uses(tmp_path / "svc" / "runtime", str(running))
    for cfg in (release_cfg, runtime_cfg):
        cfg.write_bytes(cfg.read_bytes() + "prompt = 'Jürgen'\n".encode("cp1252"))

    launcher._sync_supervisor_python(tmp_path, "0.2.0")

    moved = runtime_cfg.read_text(encoding="utf-8", errors="replace")
    assert launcher._venv_home(moved) == str(release_python)
    assert f"executable = {release_python / 'python.exe'}" in moved.splitlines()
