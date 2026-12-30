"""Launcher for the OpenAI Codex CLI (``codex``).

Sibling of :mod:`claude_launcher`, sharing the CLI-agnostic primitives in
:mod:`cli_launcher`. Codex is thinner than Claude: no attention hooks (its
terminal sessions get attention from the OSC 7501 status reports the TUI writes,
see :mod:`program_status`) and no Linear-MCP / ``.mcp.json`` workspace files. It
does support git worktrees on stored workspaces, resolved the same way Claude's
Standard mode does (``create_standard_worktree``). Flags are verified against
``developers.openai.com/codex/cli/reference``.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .cli_launcher import (
    WINDOWS_NO_WINDOW,
    CliAuthRequiredError,
    CliBinaryNotFoundError,
    LaunchSpec,
    LaunchTarget,
    conda_env_bin,
    model_cache_stale,
    posix_npm_fallbacks,
    prepend_path_dir,
    require_feature_version,
    resolve_cli_binary,
    resolve_standard_worktree_cwd,
    shim_safe_argv,
    windows_npm_fallbacks,
)
from .codex_auth import codex_auth_present
from .host_path import session_env
from .workspaces_config import WorkspaceConfig

if TYPE_CHECKING:
    from mobaide.linear.worktree import WorktreeManager

_CODEX_BIN_ENV_VAR = "MOBAIDE_CODEX_BIN"
# ``codex debug models`` is a fast local listing; bound it so a wedged probe
# can never stall the startup model-cache warm task indefinitely.
_MODELS_TIMEOUT = 10.0
# Served when enumeration fails for any reason (missing binary, non-zero exit,
# unparseable JSON): ``debug models`` has no stability contract (a stable
# top-level listing was declined in openai/codex#8871), so a new agent always
# reports Codex models — at worst this curated set.
_CODEX_FALLBACK_MODELS = (
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
    "gpt-5.5",
    "gpt-5.4",
    "gpt-5.4-mini",
)


# ``--approve-for-me`` (Auto review) first shipped in Codex 0.147.0; an older
# Codex fails to parse it and the session exits at once.
CODEX_AUTO_REVIEW_MIN_VERSION = (0, 147, 0)


class CodexBinaryNotFoundError(CliBinaryNotFoundError):
    """Raised when the Codex CLI cannot be located on the host."""

    cli_name = "codex"
    _INSTALL_HINT = (
        "Codex CLI not found. Install it with:\n"
        "    npm install -g @openai/codex\n"
        "or set MOBAIDE_CODEX_BIN to its absolute path in the agent's env file."
    )


class CodexAuthRequiredError(CliAuthRequiredError):
    """Raised when the Codex CLI is installed but not authenticated.

    Guards the spawn path: launching an unauthenticated ``codex`` would surface
    its interactive login screen inside the PTY relay. The router/relay map this
    to a ``codex_auth_required`` marker so the app can prompt for an API-key
    login instead.
    """

    cli_name = "codex"
    _AUTH_HINT = (
        "Codex is not authenticated. Sign in from the app with an OpenAI API "
        "key, or run 'codex login' on the agent host."
    )


def _posix_fallback_candidates() -> list[str]:
    return posix_npm_fallbacks("codex")


def _windows_fallback_candidates() -> list[str]:
    return windows_npm_fallbacks("codex")


def _resolve_codex_binary(override: str | None = None) -> str:
    """Locate the Codex CLI executable via the shared resolver (mirrors Claude)."""
    if sys.platform == "win32":
        which_names = ("codex", "codex.cmd", "codex.exe")
        fallbacks = _windows_fallback_candidates()
    else:
        which_names = ("codex",)
        fallbacks = _posix_fallback_candidates()
    return resolve_cli_binary(
        override=override,
        env_var=_CODEX_BIN_ENV_VAR,
        which_names=which_names,
        fallbacks=fallbacks,
        error_cls=CodexBinaryNotFoundError,
    )


def _run_codex_models(binary: str, json_flag: bool) -> str | None:
    """Run ``codex debug models`` and return stdout, ``None`` on non-zero exit.

    Codex CLI >= 0.148 prints JSON by default and rejects the historical
    ``--json`` flag with exit 2; ``json_flag=True`` is the backward-compat retry
    for older CLIs that required the flag. Module-level so tests can monkeypatch
    the subprocess seam (mirrors ``_resolve_codex_binary``). Blocking — callers
    offload via ``asyncio.to_thread`` (see ``codex_auth`` for the
    Windows-event-loop rationale).
    """
    args = ["debug", "models"]
    if json_flag:
        args.append("--json")
    # The npm launcher runs ``#!/usr/bin/env node``: give it the PATH a
    # session gets, so a Codex found in an nvm/fnm/mise/asdf folder finds the
    # ``node`` beside it under a service PATH.
    env = os.environ.copy()
    prepend_path_dir(env, os.path.dirname(binary))
    completed = subprocess.run(
        shim_safe_argv(binary, *args),
        capture_output=True,
        timeout=_MODELS_TIMEOUT,
        creationflags=WINDOWS_NO_WINDOW,
        env=env,
    )
    if completed.returncode != 0:
        return None
    return completed.stdout.decode(errors="replace") if completed.stdout else ""


@dataclass(frozen=True)
class CodexModelInfo:
    """Per-model reasoning-effort capabilities extracted from the catalog."""

    id: str
    efforts: tuple[str, ...]
    default_effort: str | None


def _parse_reasoning_levels(item: dict) -> tuple[tuple[str, ...], str | None]:
    """Extract (efforts, default_effort) from one catalog entry, best-effort.

    ``supported_reasoning_levels`` elements are ``{"effort": ...}`` dicts in the
    current catalog but bare strings are tolerated too; ``default_reasoning_level``
    is tolerated in both shapes as well.
    """
    efforts: list[str] = []
    levels = item.get("supported_reasoning_levels")
    if isinstance(levels, list):
        for level in levels:
            effort = level.get("effort") if isinstance(level, dict) else level
            if isinstance(effort, str) and effort.strip():
                efforts.append(effort.strip())
    default = item.get("default_reasoning_level")
    if isinstance(default, dict):
        default = default.get("effort")
    if not (isinstance(default, str) and default.strip()):
        default = None
    else:
        default = default.strip()
    return tuple(efforts), default


def _parse_codex_models(output: str) -> tuple[list[str], list[CodexModelInfo]] | None:
    """Best-effort parse of ``codex debug models`` JSON output.

    A debug-namespace command carries no output-stability promise, so every
    plausible shape is accepted: a bare JSON list of strings, a list of objects
    (first of ``id``/``name``/``model``/``slug`` wins), or an object wrapping
    either under ``"models"``. Object entries whose ``visibility`` is ``"hide"``
    (internal models like ``codex-auto-review``) are skipped. Returns the model
    names plus per-model :class:`CodexModelInfo` for entries that advertise
    reasoning levels (bare-string and id-only entries contribute none). Anything
    unusable yields ``None`` and the caller serves the curated fallback list.
    """
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    if isinstance(payload, dict):
        payload = payload.get("models")
    if not isinstance(payload, list):
        return None
    models: list[str] = []
    details: list[CodexModelInfo] = []
    for item in payload:
        name = ""
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            if item.get("visibility") == "hide":
                continue
            for key in ("id", "name", "model", "slug"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    name = value.strip()
                    break
        if not name:
            continue
        models.append(name)
        if isinstance(item, dict):
            efforts, default = _parse_reasoning_levels(item)
            if efforts:
                details.append(
                    CodexModelInfo(id=name, efforts=efforts, default_effort=default)
                )
    if not models:
        return None
    return models, details


# Codex 0.149 dropped the ``untrusted`` approval policy and rejects it at
# launch. Released clients and saved Auto Scan options still carry it;
# ``on-request`` is the nearest policy that still asks, in every Codex version.
RETIRED_CODEX_APPROVALS = {"untrusted": "on-request"}


def current_codex_approval(approval: str) -> str:
    """``approval`` with a retired Codex policy replaced by its successor."""
    return RETIRED_CODEX_APPROVALS.get(approval, approval)


@dataclass(frozen=True)
class CodexOptions:
    """Codex CLI launch options.

    Defaults reproduce the app's chosen v1 preset — sandboxed but non-interactive
    (``--sandbox workspace-write --ask-for-approval never``), because the mobile
    client cannot yet mediate Codex approval prompts (deferred to the control-key
    work). ``full_auto`` maps to ``--dangerously-bypass-approvals-and-sandbox``
    (Codex's ``--yolo``), the equivalent of Claude's ``--dangerously-skip-permissions``;
    when set, the sandbox/approval flags are omitted (they conflict with full bypass).
    ``auto_review`` maps to ``--approve-for-me``: the workspace-write sandbox
    with ``on-request`` approvals that a Codex reviewer agent answers instead
    of a person. The flag sets both itself and Codex rejects ``--sandbox`` with
    it, so ``sandbox`` and ``approval`` are not sent. ``full_auto`` wins over it.
    """

    model: str | None = None
    sandbox: str = "workspace-write"
    approval: str = "never"
    reasoning_effort: str | None = "high"
    full_auto: bool = False
    auto_review: bool = False
    initial_prompt: str | None = None
    # Worktree intent for a stored git workspace, resolved by ``_resolve_cwd``
    # exactly like Claude's Standard mode; ignored for ad-hoc launches.
    worktree: bool = False
    branch_name: str | None = None
    base_branch: str | None = None


class CodexLauncher:
    """Build a ``codex`` invocation (argv / env / cwd) from a target and options."""

    def __init__(
        self,
        codex_bin_override: str | None = None,
        worktree_mgr: WorktreeManager | None = None,
    ) -> None:
        self._codex_bin_override = codex_bin_override
        self._worktree_mgr = worktree_mgr
        self._resolved_binary: str | None = None
        self._cached_models: tuple[str, ...] | None = None
        self._cached_model_details: tuple[CodexModelInfo, ...] | None = None
        # monotonic() of the last enumeration attempt, successful or not.
        self._models_checked_at: float | None = None
        # The cache holds a parsed catalog, not the curated fallback.
        self._models_enumerated = False

    def _resolve_binary(self) -> str:
        if self._resolved_binary is None or not os.path.isfile(self._resolved_binary):
            self._resolved_binary = _resolve_codex_binary(
                override=self._codex_bin_override,
            )
        return self._resolved_binary

    def resolve_binary(self) -> str:
        """Public access to the resolved Codex binary (honours the configured
        override) so the login endpoint runs the same ``codex`` sessions use."""
        return self._resolve_binary()

    @property
    def capability_flags(self) -> dict[str, object]:
        """Launch options of this agent that clients show only behind a
        ``capabilities.cli.codex`` key (see ``build_cli_capabilities``)."""
        return {"auto_review": True}

    @property
    def cached_models(self) -> tuple[str, ...] | None:
        """Model names enumerated by a prior :meth:`list_models` — never spawns."""
        return self._cached_models

    @property
    def cached_model_details(self) -> tuple[dict[str, object], ...] | None:
        """Wire-ready per-model detail dicts from a prior :meth:`list_models`.

        Returns ``None`` when enumeration failed or the catalog carried no
        reasoning levels — the ``model_details`` capability key is then omitted
        and clients use their static effort lists. ``default_effort`` is present
        only when known (omitted, never null, on the wire). Dicts rather than
        :class:`CodexModelInfo` so ``build_cli_capabilities`` stays CLI-agnostic
        and the relay proxy can ``json.dumps`` the body untouched.
        """
        if self._cached_model_details is None:
            return None
        entries: list[dict[str, object]] = []
        for info in self._cached_model_details:
            entry: dict[str, object] = {"id": info.id, "efforts": list(info.efforts)}
            if info.default_effort is not None:
                entry["default_effort"] = info.default_effort
            entries.append(entry)
        return tuple(entries)

    @property
    def models_stale(self) -> bool:
        """The last enumeration attempt is older than ``MODEL_CACHE_TTL``."""
        return model_cache_stale(self._models_checked_at)

    async def list_models(self) -> list[str]:
        """Enumerate Codex models, memoized for ``MODEL_CACHE_TTL``.

        Run from the model-warm task (``warm_cli_model_caches``, started at
        boot and restarted by ``refresh_stale_model_caches``) — never directly
        from the ``/api/version`` request path. A still-fresh cache returns
        without spawning. The plain invocation is retried once with ``--json``
        for pre-0.148 CLIs (which printed a human-readable table with exit 0
        when the flag was omitted, so a parse failure triggers the retry too).
        When both attempts fail for any reason (missing binary, non-zero exit,
        timeout, unparseable output) a previously enumerated catalog is kept;
        with none, the curated ``_CODEX_FALLBACK_MODELS`` is memoized instead —
        with no per-model details, since the fallback models' capabilities are
        unknown — so capabilities from a new agent always carry a Codex model
        list.
        """
        if self._cached_models is not None and not self.models_stale:
            return list(self._cached_models)
        try:
            parsed = await self._enumerate_models()
        finally:
            self._models_checked_at = time.monotonic()
        if parsed:
            models, details = parsed
            self._cached_models = tuple(models)
            self._cached_model_details = tuple(details) or None
            self._models_enumerated = True
        elif not self._models_enumerated:
            self._cached_models = _CODEX_FALLBACK_MODELS
        return list(self._cached_models)

    async def _enumerate_models(
        self,
    ) -> tuple[list[str], list[CodexModelInfo]] | None:
        try:
            binary = self._resolve_binary()
        except CliBinaryNotFoundError:
            return None
        for json_flag in (False, True):
            try:
                output = await asyncio.to_thread(_run_codex_models, binary, json_flag)
            except (OSError, subprocess.SubprocessError):
                continue
            parsed = _parse_codex_models(output) if output is not None else None
            if parsed:
                return parsed
        return None

    async def build(
        self,
        target: LaunchTarget,
        options: CodexOptions,
        session_id: str | None = None,
        *,
        require_auth: bool = True,
    ) -> LaunchSpec:
        # ``session_id`` is accepted for ``CliLauncher`` parity but unused: Codex
        # has no per-session hooks. Build argv (resolves the binary) and verify
        # auth before any cwd work, so a missing CLI (503) or an unauthenticated
        # one (409) aborts before a worktree is created. The auth check reads the
        # built launch env (same CODEX_HOME / OPENAI_API_KEY / keyring the session
        # would use) and may probe ``codex login status``, so it needs the binary.
        # A chat session skips it: the chat offers the sign-in itself.
        argv = self._build_argv(options)
        env = self._build_env(target)
        if options.auto_review and not options.full_auto:
            await self.check_auto_review_version(env)
        if require_auth and not await codex_auth_present(self._resolve_binary(), env):
            raise CodexAuthRequiredError()
        cwd = await self._resolve_cwd(target, options)
        return LaunchSpec(argv=argv, cwd=cwd, env=env, created_files=[])

    def _build_argv(self, options: CodexOptions) -> list[str]:
        argv: list[str] = [self._resolve_binary()]
        if options.model:
            argv += ["--model", options.model]
        if options.full_auto:
            argv.append("--dangerously-bypass-approvals-and-sandbox")
        elif options.auto_review:
            argv.append("--approve-for-me")
        else:
            argv += ["--sandbox", options.sandbox]
            argv += ["--ask-for-approval", current_codex_approval(options.approval)]
        if options.reasoning_effort:
            # ``-c key=value`` config override; the value parses as TOML, else as
            # a literal string — so no quoting is needed for a bare word, and the
            # argv is exec'd directly (never through a shell).
            argv += ["-c", f"model_reasoning_effort={options.reasoning_effort}"]
        if options.initial_prompt:
            # Codex takes the initial prompt as a trailing positional argument;
            # after ``--`` a prompt that starts with ``-`` stays a prompt.
            argv += ["--", options.initial_prompt]
        return argv

    async def check_auto_review_version(self, env: dict[str, str]) -> None:
        """Fail with a clear message on a Codex too old for ``--approve-for-me``.
        A version that cannot be read does not block the launch."""
        await require_feature_version(
            self._resolve_binary(),
            env,
            CODEX_AUTO_REVIEW_MIN_VERSION,
            feature="Auto review",
            product="Codex",
            update_command="codex update",
            alternative="pick another preset",
        )

    async def check_auto_review(self, target: LaunchTarget) -> None:
        """:meth:`check_auto_review_version` with the environment a session
        for ``target`` gets."""
        await self.check_auto_review_version(self._build_env(target))

    async def ensure_auth(self, target: LaunchTarget) -> None:
        """Raise ``CodexAuthRequiredError`` when a session for ``target`` would
        start at Codex's login screen — the same check ``build`` runs."""
        if not await codex_auth_present(self._resolve_binary(), self._build_env(target)):
            raise CodexAuthRequiredError()

    async def _resolve_cwd(self, target: LaunchTarget, options: CodexOptions) -> str:
        # A workspace session runs in the workspace root, or — when worktree=True — in
        # a freshly created git worktree (the same Standard-mode resolution Claude
        # uses); an ad-hoc session always runs in its bare cwd. Shared guards live
        # in cli_launcher so the per-CLI modules stay thin.
        return await resolve_standard_worktree_cwd(
            target,
            worktree=options.worktree,
            branch_name=options.branch_name,
            base_branch=options.base_branch,
            worktree_mgr=self._worktree_mgr,
            fallback_prefix="codex-session",
        )

    def _build_env(self, target: LaunchTarget) -> dict[str, str]:
        env = session_env()
        env.setdefault("TERM", "xterm-256color")
        env["PYTHONIOENCODING"] = "utf-8"

        if isinstance(target, WorkspaceConfig) and target.conda_env:
            conda_bin = conda_env_bin(target.conda_env)
            if conda_bin:
                sep = os.pathsep
                env["PATH"] = f"{conda_bin}{sep}{env.get('PATH', '')}"

        try:
            codex_dir = os.path.dirname(self._resolve_binary())
        except CliBinaryNotFoundError:
            codex_dir = ""
        prepend_path_dir(env, codex_dir)
        return env
