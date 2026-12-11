from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from mobaide.core import goose_launcher
from mobaide.core.cli_launcher import AdHocLaunch
from mobaide.core.goose_launcher import GooseBinaryNotFoundError, GooseLauncher, GooseOptions
from mobaide.core.workspaces_config import WorkspaceConfig

# Captured before the autouse ``_pin_goose_binary`` fixture swaps it, so the
# resolver tests below exercise the real implementation.
_REAL_GOOSE_RESOLVER = goose_launcher._resolve_goose_binary


@pytest.fixture(autouse=True)
def _pin_goose_binary(monkeypatch):
    """A host with or without Goose must build the same argv."""
    monkeypatch.setattr(goose_launcher, "_resolve_goose_binary", lambda *_a, **_kw: "goose")


def _make_workspace(path: str) -> WorkspaceConfig:
    return WorkspaceConfig(name="test", path=path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "host_mode", "expected"),
    [("approve", "auto", "approve"), (None, "smart_approve", "smart_approve"), (None, None, None)],
    ids=["picked-mode-wins", "no-pick-keeps-the-user-s-mode", "no-pick-no-mode"],
)
async def test_the_picked_approval_mode_applies_to_this_process_only(
    tmp_path: Path, monkeypatch, mode, host_mode, expected,
):
    """The terminal UI is ``goose session`` in the session folder. Goose
    reads its approval mode from ``GOOSE_MODE``; the pick must not change
    the agent's own env, or every later Goose session would inherit it."""
    if host_mode is None:
        monkeypatch.delenv("GOOSE_MODE", raising=False)
    else:
        monkeypatch.setenv("GOOSE_MODE", host_mode)

    spec = await GooseLauncher().build(_make_workspace(str(tmp_path)), GooseOptions(mode=mode))

    assert spec.argv == ["goose", "session"]
    assert spec.cwd == str(tmp_path)
    assert spec.created_files == []
    assert spec.env.get("GOOSE_MODE") == expected
    assert os.environ.get("GOOSE_MODE") == host_mode


def test_build_env_works_without_the_binary(tmp_path: Path, monkeypatch):
    """A chat session builds its env before Goose is looked up, and reports a
    missing Goose in its own way."""
    def _raise(*_a, **_kw):
        raise GooseBinaryNotFoundError(searched_paths=["PATH:goose"])

    monkeypatch.setattr(goose_launcher, "_resolve_goose_binary", _raise)
    monkeypatch.setenv("PATH", "/usr/bin")

    env = GooseLauncher().build_env(AdHocLaunch(cwd=str(tmp_path)), mode="approve")

    assert env["PATH"] == "/usr/bin"
    assert env["GOOSE_MODE"] == "approve"


@pytest.mark.asyncio
async def test_build_propagates_binary_not_found(tmp_path: Path, monkeypatch):
    def _raise(*_a, **_kw):
        raise GooseBinaryNotFoundError(searched_paths=["PATH:goose"])

    monkeypatch.setattr(goose_launcher, "_resolve_goose_binary", _raise)
    with pytest.raises(GooseBinaryNotFoundError) as exc_info:
        await GooseLauncher().build(_make_workspace(str(tmp_path)), GooseOptions())
    # The REST and relay layers build ``goose_cli_missing`` from this name.
    assert exc_info.value.cli_name == "goose"


class _RecordingWorktreeMgr:
    """Minimal WorktreeManager double mirroring the real signature; returns a
    real (existing) worktree dir so ``check_cwd_exists`` passes."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def create_worktree(self, slug, workspace_root, *, branch_name=None, base_branch=None):
        from mobaide.linear.worktree import WorktreeResult

        self.calls.append(
            {"slug": slug, "branch_name": branch_name, "base_branch": base_branch}
        )
        wt = Path(workspace_root) / "wt" / slug
        wt.mkdir(parents=True, exist_ok=True)
        return WorktreeResult(path=str(wt), is_new=True, branch=branch_name or slug)


@pytest.mark.asyncio
async def test_worktree_on_a_git_workspace_starts_goose_in_a_new_goose_branch(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    mgr = _RecordingWorktreeMgr()

    spec = await GooseLauncher(worktree_mgr=mgr).build(  # type: ignore[arg-type]
        _make_workspace(str(tmp_path)), GooseOptions(worktree=True, base_branch="origin/dev"),
    )

    [call] = mgr.calls
    branch = call["branch_name"]
    assert isinstance(branch, str)
    assert branch.startswith("goose-session-")
    assert call["base_branch"] == "origin/dev"
    assert spec.cwd != str(tmp_path)
    assert os.path.isdir(spec.cwd)


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(stat.S_IRWXU)
    return path


def test_real_resolver_uses_env_var_override(monkeypatch, tmp_path):
    fake = _make_executable(tmp_path / "mygoose")
    monkeypatch.setenv("MOBAIDE_GOOSE_BIN", str(fake))

    assert _REAL_GOOSE_RESOLVER() == str(fake)


def test_real_resolver_finds_goose_where_its_install_script_puts_it(monkeypatch, tmp_path):
    """Goose's install script puts the binary in ~/.local/bin, which a
    service that started before the install may not have on PATH."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("MOBAIDE_GOOSE_BIN", raising=False)
    name = "goose.exe" if sys.platform == "win32" else "goose"
    installed = _make_executable(home / ".local" / "bin" / name)

    assert _REAL_GOOSE_RESOLVER() == str(installed)
