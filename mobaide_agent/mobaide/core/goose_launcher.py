"""Launcher for Goose (``goose``, https://goose-docs.ai).

Needs no hooks and no sign-in probe: Goose uses the model provider
``goose configure`` set up on the PC.

Mobaide opens Goose in the chat view only (``CHAT_ONLY_KINDS`` in
mobaide/acp/wire.py): its terminal UI starts the MCP servers and hooks of a
folder's plugins without asking, and only the chat asks first.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .cli_launcher import (
    CliBinaryNotFoundError,
    LaunchSpec,
    LaunchTarget,
    conda_env_bin,
    prepend_path_dir,
    resolve_cli_binary,
    resolve_standard_worktree_cwd,
)
from .workspaces_config import WorkspaceConfig

if TYPE_CHECKING:
    from mobaide.linear.worktree import WorktreeManager

_GOOSE_BIN_ENV_VAR = "MOBAIDE_GOOSE_BIN"
_GOOSE_BIN_NAME = "goose"
# Goose's own setting for its approval mode; it also applies to the sessions
# that ``goose acp`` creates.
GOOSE_MODE_ENV = "GOOSE_MODE"


class GooseBinaryNotFoundError(CliBinaryNotFoundError):
    """Raised when Goose cannot be located on the host."""

    cli_name = "goose"
    _INSTALL_HINT = (
        "Goose not found. Install it from https://goose-docs.ai/docs/getting-started/installation\n"
        "or set MOBAIDE_GOOSE_BIN to its absolute path in the agent's env file."
    )


def _posix_fallback_candidates() -> list[str]:
    # Goose's install script puts the binary in ``~/.local/bin``; Homebrew
    # (``block-goose-cli``) links it into its own bin folder.
    return [
        str(Path.home() / ".local" / "bin" / _GOOSE_BIN_NAME),
        f"/opt/homebrew/bin/{_GOOSE_BIN_NAME}",
        f"/usr/local/bin/{_GOOSE_BIN_NAME}",
    ]


def _windows_fallback_candidates() -> list[str]:
    # Goose's PowerShell install script puts the binary here.
    return [str(Path.home() / ".local" / "bin" / f"{_GOOSE_BIN_NAME}.exe")]


def _resolve_goose_binary(override: str | None = None) -> str:
    """Locate the Goose executable via the shared resolver."""
    if sys.platform == "win32":
        which_names: tuple[str, ...] = (_GOOSE_BIN_NAME, f"{_GOOSE_BIN_NAME}.exe")
        fallbacks = _windows_fallback_candidates()
    else:
        which_names = (_GOOSE_BIN_NAME,)
        fallbacks = _posix_fallback_candidates()
    return resolve_cli_binary(
        override=override,
        env_var=_GOOSE_BIN_ENV_VAR,
        which_names=which_names,
        fallbacks=fallbacks,
        error_cls=GooseBinaryNotFoundError,
    )


@dataclass(frozen=True)
class GooseOptions:
    """Goose launch options.

    ``mode`` is Goose's approval mode (``auto``, ``approve`` or ``smart_approve``); ``None``
    keeps the user's own Goose setting (``auto`` when there is none).
    """

    mode: str | None = None
    # Worktree intent for a stored git workspace, resolved by ``resolve_cwd``
    # exactly like Codex; ignored for ad-hoc launches.
    worktree: bool = False
    branch_name: str | None = None
    base_branch: str | None = None
    # First message of a chat session.
    initial_prompt: str | None = None


class GooseLauncher:
    """Build a ``goose`` invocation (argv / env / cwd) from a target and options."""

    def __init__(
        self,
        goose_bin_override: str | None = None,
        worktree_mgr: WorktreeManager | None = None,
    ) -> None:
        self._goose_bin_override = goose_bin_override
        self._worktree_mgr = worktree_mgr
        self._resolved_binary: str | None = None

    def resolve_binary(self) -> str:
        """The resolved ``goose`` binary (honours the configured override),
        so availability probes match what a session spawn would use."""
        if self._resolved_binary is None or not os.path.isfile(self._resolved_binary):
            self._resolved_binary = _resolve_goose_binary(
                override=self._goose_bin_override,
            )
        return self._resolved_binary

    async def build(
        self,
        target: LaunchTarget,
        options: GooseOptions,
        session_id: str | None = None,
    ) -> LaunchSpec:
        # ``session_id`` is accepted for ``CliLauncher`` parity but unused:
        # Goose has no per-session hooks. The create routes refuse a terminal
        # Goose session (``CHAT_ONLY_KINDS`` in mobaide/acp/wire.py).
        argv = [self.resolve_binary(), "session"]
        env = self.build_env(target, mode=options.mode)
        cwd = await self.resolve_cwd(target, options)
        return LaunchSpec(argv=argv, cwd=cwd, env=env, created_files=[])

    async def resolve_cwd(self, target: LaunchTarget, options: GooseOptions) -> str:
        """The session folder: the workspace root, a new git worktree when
        ``worktree`` is set on a stored git workspace, or the bare ad-hoc cwd."""
        return await resolve_standard_worktree_cwd(
            target,
            worktree=options.worktree,
            branch_name=options.branch_name,
            base_branch=options.base_branch,
            worktree_mgr=self._worktree_mgr,
            fallback_prefix="goose-session",
        )

    def build_env(self, target: LaunchTarget, *, mode: str | None = None) -> dict[str, str]:
        """The environment of a Goose process for ``target``. Does not need
        the binary, so a chat session can use it before Goose is looked up.
        ``mode`` replaces the user's ``GOOSE_MODE`` for this process only."""
        env = os.environ.copy()
        env.setdefault("TERM", "xterm-256color")
        env["PYTHONIOENCODING"] = "utf-8"
        if mode:
            env[GOOSE_MODE_ENV] = mode

        if isinstance(target, WorkspaceConfig) and target.conda_env:
            conda_bin = conda_env_bin(target.conda_env)
            if conda_bin:
                sep = os.pathsep
                env["PATH"] = f"{conda_bin}{sep}{env.get('PATH', '')}"

        try:
            goose_dir = os.path.dirname(self.resolve_binary())
        except CliBinaryNotFoundError:
            goose_dir = ""
        prepend_path_dir(env, goose_dir)
        return env
