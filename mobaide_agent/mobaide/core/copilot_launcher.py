"""Launcher for the GitHub Copilot CLI (``copilot``).

Needs no hooks and no sign-in probe: terminal sessions report attention through
OSC 7501 (Copilot 1.0.106+), and only Copilot knows whether it is signed in
(own login, GitHub CLI login or environment token). The model is picked inside
the session, as no command lists it; only the Copilot Fusion tier is a launch
option.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .cli_launcher import (
    CliBinaryNotFoundError,
    LaunchSpec,
    LaunchTarget,
    conda_env_bin,
    posix_npm_fallbacks,
    prepend_path_dir,
    require_feature_version,
    resolve_cli_binary,
    resolve_standard_worktree_cwd,
    windows_npm_fallbacks,
)
from .host_path import session_env
from .workspaces_config import WorkspaceConfig

if TYPE_CHECKING:
    from mobaide.linear.worktree import WorktreeManager

_COPILOT_BIN_ENV_VAR = "MOBAIDE_COPILOT_BIN"

CopilotFusionTier = Literal["standard", "high", "max"]
# The first Copilot CLI that takes ``--fusion-tier`` with ``--acp``; an older
# one exits at once.
COPILOT_FUSION_MIN_VERSION = (1, 0, 124)
# The first Copilot CLI whose ACP server starts a stdio MCP server that the
# client names; an older one drops it and goes on.
COPILOT_STDIO_MCP_MIN_VERSION = (1, 0, 115)


class CopilotBinaryNotFoundError(CliBinaryNotFoundError):
    """Raised when the GitHub Copilot CLI cannot be located on the host."""

    cli_name = "copilot"
    _INSTALL_HINT = (
        "GitHub Copilot CLI not found. Install it with\n"
        "    npm install -g @github/copilot\n"
        "or set MOBAIDE_COPILOT_BIN to its absolute path in the agent's env file."
    )


def _posix_fallback_candidates() -> list[str]:
    # npm, Homebrew and the install script (``~/.local/bin``) all land in the
    # npm fallback locations.
    return posix_npm_fallbacks("copilot")


def _windows_fallback_candidates() -> list[str]:
    candidates = windows_npm_fallbacks("copilot")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        # ``winget install GitHub.Copilot`` links the executable here.
        candidates.append(
            os.path.join(local_app_data, "Microsoft", "WinGet", "Links", "copilot.exe")
        )
    return candidates


def _resolve_copilot_binary(override: str | None = None) -> str:
    """Locate the GitHub Copilot CLI executable via the shared resolver."""
    if sys.platform == "win32":
        which_names: tuple[str, ...] = ("copilot", "copilot.exe", "copilot.cmd")
        fallbacks = _windows_fallback_candidates()
    else:
        which_names = ("copilot",)
        fallbacks = _posix_fallback_candidates()
    return resolve_cli_binary(
        override=override,
        env_var=_COPILOT_BIN_ENV_VAR,
        which_names=which_names,
        fallbacks=fallbacks,
        error_cls=CopilotBinaryNotFoundError,
    )


@dataclass(frozen=True)
class CopilotOptions:
    """GitHub Copilot CLI launch options.

    ``allow_all`` maps to ``--allow-all``: Copilot then runs tools and uses
    paths and URLs without asking. ``sandbox`` maps to ``--sandbox``: shell
    commands run in Copilot's OS sandbox, and a command that asks to leave it
    still prompts under ``--allow-all``. Off adds no flag (not
    ``--no-sandbox``), so a sandbox the user saved in Copilot stays on.
    ``fusion_tier`` starts the session on Copilot Fusion, Copilot's model
    router, at that tier. None adds no flag: Copilot's own model setting stays.
    """

    allow_all: bool = False
    sandbox: bool = False
    fusion_tier: CopilotFusionTier | None = None
    # Worktree intent for a stored git workspace, resolved by ``resolve_cwd``
    # exactly like Codex; ignored for ad-hoc launches.
    worktree: bool = False
    branch_name: str | None = None
    base_branch: str | None = None
    # First message, sent with ``--interactive`` (Auto Scan only).
    initial_prompt: str | None = None
    # Set by Auto Scan, never by a client: its chats keep asking before
    # read-only shell commands when ``allow_all`` is off.
    auto_scan: bool = False


def copilot_fusion_args(options: CopilotOptions) -> list[str]:
    """The Copilot Fusion flags of a session. Always the pair: over ACP,
    ``--model fusion`` alone runs plain Auto routing."""
    if options.fusion_tier is None:
        return []
    return ["--model", "fusion", "--fusion-tier", options.fusion_tier]


class CopilotLauncher:
    """Build a ``copilot`` invocation (argv / env / cwd) from a target and options."""

    def __init__(
        self,
        copilot_bin_override: str | None = None,
        worktree_mgr: WorktreeManager | None = None,
    ) -> None:
        self._copilot_bin_override = copilot_bin_override
        self._worktree_mgr = worktree_mgr
        self._resolved_binary: str | None = None

    def resolve_binary(self) -> str:
        """The resolved ``copilot`` binary (honours the configured override),
        so availability probes match what a session spawn would use."""
        if self._resolved_binary is None or not os.path.isfile(self._resolved_binary):
            self._resolved_binary = _resolve_copilot_binary(
                override=self._copilot_bin_override,
            )
        return self._resolved_binary

    @property
    def capability_flags(self) -> dict[str, object]:
        """Launch options of this agent that clients show only behind a
        ``capabilities.cli.copilot`` key (see ``build_cli_capabilities``)."""
        return {"sandbox": True, "fusion_tier": True}

    async def build(
        self,
        target: LaunchTarget,
        options: CopilotOptions,
        session_id: str | None = None,
    ) -> LaunchSpec:
        # ``session_id`` is accepted for ``CliLauncher`` parity but unused:
        # Copilot has no per-session hooks.
        argv = self._build_argv(options)
        env = self.build_env(target)
        if options.fusion_tier is not None:
            # Before the worktree, like the missing-binary check.
            await self.check_fusion_version(env)
        cwd = await self.resolve_cwd(target, options)
        return LaunchSpec(argv=argv, cwd=cwd, env=env, created_files=[])

    def _build_argv(self, options: CopilotOptions) -> list[str]:
        argv = [self.resolve_binary()]
        if options.allow_all:
            argv.append("--allow-all")
        if options.sandbox:
            argv.append("--sandbox")
        argv += copilot_fusion_args(options)
        if options.initial_prompt:
            # One element with ``=``: a prompt that starts with ``-`` can
            # never be read as another flag.
            argv.append(f"--interactive={options.initial_prompt}")
        return argv

    async def check_fusion_version(self, env: dict[str, str]) -> None:
        """Fail with a clear message on a Copilot too old for ``--fusion-tier``.
        A version that cannot be read does not block the launch."""
        await require_feature_version(
            self.resolve_binary(),
            env,
            COPILOT_FUSION_MIN_VERSION,
            feature="Copilot Fusion",
            product="GitHub Copilot CLI",
            update_command="copilot update",
            alternative="set Copilot Fusion to Off",
        )

    async def resolve_cwd(self, target: LaunchTarget, options: CopilotOptions) -> str:
        """The session folder: the workspace root, a new git worktree when
        ``worktree`` is set on a stored git workspace, or the bare ad-hoc cwd."""
        return await resolve_standard_worktree_cwd(
            target,
            worktree=options.worktree,
            branch_name=options.branch_name,
            base_branch=options.base_branch,
            worktree_mgr=self._worktree_mgr,
            fallback_prefix="copilot-session",
        )

    def build_env(self, target: LaunchTarget) -> dict[str, str]:
        """The environment of a Copilot process for ``target``. Does not need
        the binary, so a chat session can use it before Copilot is looked up."""
        env = session_env()
        env.setdefault("TERM", "xterm-256color")
        env["PYTHONIOENCODING"] = "utf-8"

        if isinstance(target, WorkspaceConfig) and target.conda_env:
            conda_bin = conda_env_bin(target.conda_env)
            if conda_bin:
                sep = os.pathsep
                env["PATH"] = f"{conda_bin}{sep}{env.get('PATH', '')}"

        try:
            copilot_dir = os.path.dirname(self.resolve_binary())
        except CliBinaryNotFoundError:
            copilot_dir = ""
        prepend_path_dir(env, copilot_dir)
        return env
