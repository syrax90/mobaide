"""Launcher for the Google Antigravity CLI (``agy``).

Sibling of :mod:`codex_launcher`, sharing the CLI-agnostic primitives in
:mod:`cli_launcher`. Antigravity is the thinnest managed CLI: no attention
hooks (its terminal sessions get attention from agy's OSC 7501 status reports,
see :mod:`program_status`), no workspace files, and no pre-spawn auth probe —
``agy`` authenticates via Google Sign-In / the system keyring with no env-var
or config-file marker to detect, so binary presence is the only availability
signal and an unauthenticated ``agy`` simply renders its login prompt inside
the PTY. A Gemini API key the user saved in Mobaide (see
:mod:`antigravity_auth`) replaces that login for the terminal sessions and
Auto Scan runs its switches name: ``GEMINI_API_KEY`` in the env plus a
``--settings`` file with ``"modelProvider": "gemini"``, for that process
only. It
supports git worktrees on stored workspaces, resolved the same way Codex does
(``create_standard_worktree``). Flags are verified against ``agy --help``
(https://antigravity.google/docs/cli/reference): only the curated interactive
set is exposed — ``--model`` / ``--dangerously-skip-permissions`` /
``--sandbox`` / repeatable ``--add-dir``.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .cli_launcher import (
    WINDOWS_NO_WINDOW,
    CliBinaryNotFoundError,
    LaunchSpec,
    LaunchTarget,
    conda_env_bin,
    model_cache_stale,
    prepend_path_dir,
    resolve_cli_binary,
    resolve_standard_worktree_cwd,
    shim_safe_argv,
)
from .host_path import session_env
from .workspaces_config import WorkspaceConfig

if TYPE_CHECKING:
    from mobaide.linear.worktree import WorktreeManager

    from .antigravity_auth import AntigravityKeyStore

_AGY_BIN_ENV_VAR = "MOBAIDE_AGY_BIN"
# ``agy models`` is a fast local listing; bound it so a wedged probe can never
# stall the startup model-cache warm task indefinitely.
_MODELS_TIMEOUT = 10.0


class AntigravityBinaryNotFoundError(CliBinaryNotFoundError):
    """Raised when the Antigravity CLI cannot be located on the host."""

    cli_name = "antigravity"
    _INSTALL_HINT = (
        "Antigravity CLI not found. Install the standalone `agy` binary from\n"
        "    https://antigravity.google/docs/cli\n"
        "or set MOBAIDE_AGY_BIN to its absolute path in the agent's env file."
    )


def _posix_fallback_candidates() -> list[str]:
    # ``agy`` is a standalone binary (not npm): its installer lands in
    # ``~/.local/bin``; the system paths cover manual/Homebrew placement.
    home = Path.home()
    return [
        str(home / ".local" / "bin" / "agy"),
        "/usr/local/bin/agy",
        "/opt/homebrew/bin/agy",
    ]


def _windows_fallback_candidates() -> list[str]:
    candidates: list[str] = []
    user_profile = os.environ.get("USERPROFILE")
    if user_profile:
        candidates.append(os.path.join(user_profile, ".local", "bin", "agy.exe"))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        # Where the official Windows installer puts agy.
        candidates.append(os.path.join(local_app_data, "agy", "bin", "agy.exe"))
        candidates.append(
            os.path.join(local_app_data, "Programs", "Antigravity", "agy.exe")
        )
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(os.path.join(program_files, "Antigravity", "agy.exe"))
    return candidates


def _resolve_agy_binary(override: str | None = None) -> str:
    """Locate the Antigravity CLI executable via the shared resolver."""
    if sys.platform == "win32":
        which_names = ("agy", "agy.exe", "agy.cmd")
        fallbacks = _windows_fallback_candidates()
    else:
        which_names = ("agy",)
        fallbacks = _posix_fallback_candidates()
    return resolve_cli_binary(
        override=override,
        env_var=_AGY_BIN_ENV_VAR,
        which_names=which_names,
        fallbacks=fallbacks,
        error_cls=AntigravityBinaryNotFoundError,
    )


def _run_agy_models(
    binary: str, settings: str | None = None, env: dict[str, str] | None = None
) -> str | None:
    """Run ``agy models`` and return its stdout, or ``None`` on non-zero exit.

    Module-level so tests can monkeypatch the subprocess seam (mirrors
    ``_resolve_agy_binary``). Blocking — callers offload via
    ``asyncio.to_thread`` (``create_subprocess_exec`` raises
    ``NotImplementedError`` under the WindowsSelectorEventLoop the agent runs
    uvicorn on; see ``codex_auth`` for the precedent).
    """
    # ``--settings`` goes before the subcommand: agy refuses it after one.
    flags = ("--settings", settings) if settings else ()
    completed = subprocess.run(
        shim_safe_argv(binary, *flags, "models"),
        capture_output=True,
        env=env,
        timeout=_MODELS_TIMEOUT,
        creationflags=WINDOWS_NO_WINDOW,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout.decode(errors="replace") if completed.stdout else ""


def agy_model_name(line: str) -> str:
    """The name ``--model`` takes from one ``agy models`` line: newer builds
    print the model id, a tab and the display name; older ones the name alone."""
    return line.split("\t", 1)[-1].strip()


@dataclass(frozen=True)
class AntigravityOptions:
    """Antigravity CLI launch options.

    ``model`` carries the full display name ``agy models`` prints (e.g.
    ``Gemini 3.1 Pro (Low)`` — spaces and parens included) and is forwarded
    verbatim as a single argv element. ``skip_permissions`` maps to
    ``--dangerously-skip-permissions`` (same wire naming as the Claude option
    for the same flag). ``skip_permissions`` and ``sandbox`` are mutually
    exclusive: skip-permissions auto-approves ``bypassSandbox`` actions, so the
    pair would silently defeat the sandbox (google-antigravity/antigravity-cli
    #36). The wire DTO rejects the combination with a 422; this guard is
    defense-in-depth for internally constructed options. ``model`` and
    ``add_dirs`` are also rejected when they look like a CLI flag (leading
    ``-``), so a flag-shaped value can't smuggle a curated-out flag (e.g. the
    blocked ``--dangerously-skip-permissions``) into argv.
    """

    model: str | None = None
    skip_permissions: bool = False
    sandbox: bool = False
    add_dirs: tuple[str, ...] = ()
    # Worktree intent for a stored git workspace, resolved by ``_resolve_cwd``
    # exactly like Codex; ignored for ad-hoc launches.
    worktree: bool = False
    branch_name: str | None = None
    base_branch: str | None = None
    # First message, sent with ``--prompt-interactive`` (Auto Scan only).
    initial_prompt: str | None = None
    # Set by Auto Scan, never by a client: the ``auto_scan`` key switch
    # decides the login instead of ``terminal`` / ``chat``.
    auto_scan: bool = False

    def __post_init__(self) -> None:
        if self.skip_permissions and self.sandbox:
            raise ValueError(
                "skip_permissions and sandbox are mutually exclusive: "
                "--dangerously-skip-permissions auto-approves sandbox escapes"
            )
        if self.model is not None:
            # A choice saved from an older agent may hold a whole ``agy
            # models`` line (id, tab, name): keep the name, checked below.
            object.__setattr__(self, "model", agy_model_name(self.model) or None)
        if self.model is not None and self.model.startswith("-"):
            raise ValueError("model must not look like a CLI flag (leading '-')")
        if any(d.startswith("-") for d in self.add_dirs):
            raise ValueError(
                "add_dirs entries must not look like CLI flags (leading '-')"
            )


class AntigravityLauncher:
    """Build an ``agy`` invocation (argv / env / cwd) from a target and options."""

    def __init__(
        self,
        agy_bin_override: str | None = None,
        worktree_mgr: WorktreeManager | None = None,
        key_store: AntigravityKeyStore | None = None,
    ) -> None:
        self._agy_bin_override = agy_bin_override
        self._worktree_mgr = worktree_mgr
        self.key_store = key_store
        self._resolved_binary: str | None = None
        self._cached_models: tuple[str, ...] | None = None
        # The ``agy models`` list of the API-key route: the key's catalog
        # differs from the Google login's (Gemini models only).
        self._key_models: tuple[str, ...] | None = None
        if key_store is not None:
            key_store.subscribe(self._on_key_change)
        # monotonic() of the last enumeration attempt, successful or not, so
        # refresh_stale_model_caches retries a failing ``agy models`` once per
        # TTL rather than on every version probe.
        self._models_checked_at: float | None = None

    def _resolve_binary(self) -> str:
        if self._resolved_binary is None or not os.path.isfile(self._resolved_binary):
            self._resolved_binary = _resolve_agy_binary(
                override=self._agy_bin_override,
            )
        return self._resolved_binary

    def resolve_binary(self) -> str:
        """Public access to the resolved ``agy`` binary (honours the configured
        override) so availability probes match what a session spawn would use."""
        return self._resolve_binary()

    @property
    def cached_models(self) -> tuple[str, ...] | None:
        """Model names of the route new terminal sessions use, enumerated by a
        prior :meth:`list_models` — never spawns."""
        return self.models_for("terminal")

    def models_for(self, use: str) -> tuple[str, ...] | None:
        """The cached model list of the login that the key switch ``use``
        picks: the key's catalog when it is on, else the Google login's."""
        if self.key_store is not None and self.key_store.key_for(use) is not None:
            return self._key_models
        return self._cached_models

    def _on_key_change(self) -> None:
        # The next warm-up lists the models of the new route.
        self._key_models = None
        self._models_checked_at = None

    @property
    def models_stale(self) -> bool:
        """The last enumeration attempt is older than ``MODEL_CACHE_TTL``."""
        return model_cache_stale(self._models_checked_at)

    async def list_models(self) -> list[str] | None:
        """Enumerate ``agy models``, memoized for ``MODEL_CACHE_TTL``.

        Run from the model-warm task (``warm_cli_model_caches``, started at
        boot and restarted by ``refresh_stale_model_caches``) — never directly
        from the ``/api/version`` request path. A still-fresh cache returns
        without spawning. Any failure (missing binary, non-zero exit, timeout,
        empty output) keeps a previously enumerated list; with none it returns
        ``None`` without memoizing a list, so capabilities omit the ``models``
        key and the client falls back to its hardcoded list.
        """
        key_route = self._key_route_env()
        if (
            self._cached_models is not None
            and (key_route is None or self._key_models is not None)
            and not self.models_stale
        ):
            return self._listed()
        try:
            models = await self._enumerate_models()
            key_models = await self._enumerate_models(*key_route) if key_route else None
        finally:
            self._models_checked_at = time.monotonic()
        if models:
            self._cached_models = tuple(models)
        if key_models:
            self._key_models = tuple(key_models)
        return self._listed()

    def _listed(self) -> list[str] | None:
        models = self.cached_models
        return list(models) if models is not None else None

    def _key_route_env(self) -> tuple[str, dict[str, str]] | None:
        """(settings path, env) to list the key's catalog, while a switch is on."""
        store = self.key_store
        if store is None or not store.use_for():
            return None
        use = store.use_for()[0]
        routed = store.key_env(os.environ.copy(), use)
        if routed is None:
            return None
        env, settings = routed
        return settings, env

    async def _enumerate_models(
        self, settings: str | None = None, env: dict[str, str] | None = None
    ) -> list[str] | None:
        try:
            binary = self._resolve_binary()
        except CliBinaryNotFoundError:
            return None
        try:
            if settings is None:
                output = await asyncio.to_thread(_run_agy_models, binary)
            else:
                output = await asyncio.to_thread(_run_agy_models, binary, settings, env)
        except (OSError, subprocess.SubprocessError):
            return None
        if output is None:
            return None
        models = [agy_model_name(line) for line in output.splitlines() if line.strip()]
        return [name for name in models if name] or None

    async def build(
        self,
        target: LaunchTarget,
        options: AntigravityOptions,
        session_id: str | None = None,
        *,
        key_env: bool = True,
    ) -> LaunchSpec:
        # ``session_id`` is accepted for ``CliLauncher`` parity but unused:
        # Antigravity has no per-session hooks. There is deliberately no
        # pre-spawn auth probe (unlike Codex) — ``agy`` exposes no detectable
        # credential marker, so an unauthenticated CLI renders its login prompt
        # inside the PTY instead of being blocked with a 409.
        # ``key_env=False`` (a chat) never puts the key in the env: the chat
        # hands it to ``agy acp`` in ACP ``authenticate``.
        env = self._build_env(target)
        settings: str | None = None
        if key_env and self.key_store is not None:
            use = "auto_scan" if options.auto_scan else "terminal"
            routed = self.key_store.key_env(env, use)
            if routed is not None:
                env, settings = routed
                options = self._with_route_model(options)
        argv = self._build_argv(options, settings)
        cwd = await self._resolve_cwd(target, options)
        return LaunchSpec(argv=argv, cwd=cwd, env=env, created_files=[])

    def _with_route_model(self, options: AntigravityOptions) -> AntigravityOptions:
        """Drop a model the key's catalog does not list (a Claude model picked
        from the Google login's list): agy would refuse to start with it."""
        known = self._key_models
        if not options.model:
            return options
        if known is None:
            # Not listed yet (a switch just changed): the key's catalog holds
            # Gemini models only.
            if "gemini" in options.model.lower():
                return options
        elif options.model in known:
            return options
        return replace(options, model=None)

    def _build_argv(self, options: AntigravityOptions, settings: str | None = None) -> list[str]:
        argv: list[str] = [self._resolve_binary()]
        if settings:
            # A file, not inline JSON: no quoting trouble on Windows.
            argv += ["--settings", settings]
        if options.model:
            # Full display names contain spaces/parens; safe as one argv
            # element because the spawn execs argv directly, never via a shell.
            argv += ["--model", options.model]
        if options.skip_permissions:
            argv.append("--dangerously-skip-permissions")
        if options.sandbox:
            argv.append("--sandbox")
        for directory in options.add_dirs:
            argv += ["--add-dir", directory]
        if options.initial_prompt:
            # One element with ``=``: a prompt that starts with ``-`` can
            # never be read as another flag.
            argv.append(f"--prompt-interactive={options.initial_prompt}")
        return argv

    async def _resolve_cwd(
        self, target: LaunchTarget, options: AntigravityOptions
    ) -> str:
        # A workspace session runs in the workspace root, or — when worktree=True —
        # in a freshly created git worktree; an ad-hoc session always runs in
        # its bare cwd. Shared guards live in cli_launcher so the per-CLI
        # modules stay thin.
        return await resolve_standard_worktree_cwd(
            target,
            worktree=options.worktree,
            branch_name=options.branch_name,
            base_branch=options.base_branch,
            worktree_mgr=self._worktree_mgr,
            fallback_prefix="antigravity-session",
        )

    def _build_env(self, target: LaunchTarget) -> dict[str, str]:
        env = session_env()
        env.setdefault("TERM", "xterm-256color")
        env["PYTHONIOENCODING"] = "utf-8"
        # Session attention comes from agy's OSC 7501 status reports
        # (``core.program_status``). Forcing them on spares agy's support probe;
        # ``brief`` leaves out the answer and command text the agent never reads.
        # A user's own setting wins.
        env.setdefault("AGY_CLI_OSC7501", "on")
        env.setdefault("AGY_CLI_OSC7501_MESSAGES", "brief")

        if isinstance(target, WorkspaceConfig) and target.conda_env:
            conda_bin = conda_env_bin(target.conda_env)
            if conda_bin:
                sep = os.pathsep
                env["PATH"] = f"{conda_bin}{sep}{env.get('PATH', '')}"

        try:
            agy_dir = os.path.dirname(self._resolve_binary())
        except CliBinaryNotFoundError:
            agy_dir = ""
        prepend_path_dir(env, agy_dir)
        return env
