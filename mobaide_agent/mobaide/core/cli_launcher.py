"""CLI-agnostic launcher primitives shared by every managed CLI integration.

The agent can launch more than one coding CLI (Claude Code, Codex CLI,
Antigravity CLI, GitHub Copilot CLI, Cursor CLI, Junie CLI, Pi). Each gets its own launcher
module (``claude_launcher`` / ``codex_launcher`` / ``antigravity_launcher`` /
``copilot_launcher`` / ``cursor_launcher`` / ``junie_launcher`` / ``pi_launcher``), but the generic scaffolding —
the ``LaunchSpec`` result shape, the ad-hoc launch target,
binary resolution (override → env → PATH → npm fallbacks), and the
``CliBinaryNotFoundError`` base — lives here so the per-CLI modules stay thin and
do not duplicate the platform-probing logic.
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import platform
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .host_path import which_first
from .workspaces_config import WorkspaceConfig

if TYPE_CHECKING:
    from mobaide.linear.worktree import WorktreeManager

logger = logging.getLogger(__name__)

# CREATE_NO_WINDOW on Windows so one-shot CLI probes never flash a console.
WINDOWS_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def shim_safe_argv(cli_bin: str, *args: str) -> list[str]:
    """``<cli> <args>`` argv, wrapping a Windows ``.cmd``/``.bat`` shim in
    ``cmd /c`` (a shim is not directly CreateProcess-able). Shared by the Codex
    auth/login probes and the per-CLI model-enumeration probes; secrets are
    never passed as argv elements.

    The ``@`` keeps the line from starting with a quote: ``cmd /c`` drops the
    first and last quote of such a line when it holds more than two quotes or
    the quoted path holds ``&()@^|<>``, so a shim under ``C:\\Program Files``
    given one more quoted argument would run as ``C:\\Program``.
    """
    base = [cli_bin, *args]
    if sys.platform == "win32" and cli_bin.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", "@", *base]
    return base


class CliBinaryNotFoundError(RuntimeError):
    """Base error when a managed CLI's executable cannot be located.

    Subclasses set ``cli_name`` (the wire/log discriminator) and
    ``_INSTALL_HINT`` (the CLI-specific, actionable install message). The
    router/relay layers catch this base type and derive their
    ``<cli>_cli_missing`` marker from ``cli_name`` so Claude and Codex map to a
    uniform 503 without duplicated per-CLI handlers.
    """

    cli_name: str = "cli"
    _INSTALL_HINT: str = "CLI not found."

    def __init__(self, searched_paths: list[str]) -> None:
        self.searched_paths = list(searched_paths)
        searched = ", ".join(self.searched_paths) if self.searched_paths else "(none)"
        super().__init__(f"{self._INSTALL_HINT}\nSearched: {searched}")


class CliAuthRequiredError(RuntimeError):
    """Base error when a managed CLI is installed but not authenticated.

    Parallel to :class:`CliBinaryNotFoundError`: subclasses set ``cli_name`` and
    an actionable ``_AUTH_HINT``, and the router/relay layers derive a uniform
    ``<cli>_auth_required`` marker from ``cli_name`` so the mobile client can
    surface a login prompt instead of spawning a session that would hang on the
    CLI's interactive login screen. Distinct from a missing binary (503): an
    unauthenticated-but-present CLI is client-actionable and surfaced as 409 (not
    401, which the app's JWT-refresh interceptor would intercept and retry).
    """

    cli_name: str = "cli"
    _AUTH_HINT: str = "CLI authentication required."

    def __init__(self) -> None:
        super().__init__(self._AUTH_HINT)


@dataclass
class LaunchSpec:
    """Result of building a launch — argv/cwd/env ready to hand to a PTY."""

    argv: list[str]
    cwd: str
    env: dict[str, str]
    created_files: list[str] = field(default_factory=list)
    # Whether the session's attention comes from CLI hooks (True) or from
    # OSC 7501 reports (False). ``None`` leaves the choice to the session kind.
    hook_driven: bool | None = None


@dataclass(frozen=True)
class AdHocLaunch:
    """Ad-hoc launch target: a bare cwd with no stored workspace context.

    Used by the custom-path entry on the mobile picker to spawn a one-off
    session against an arbitrary folder. No Linear key, no conda env, no workspace
    files written. The log "source" is recorded as ``<ad-hoc>`` rather than
    synthesising a fake :class:`WorkspaceConfig`.
    """

    cwd: str


LaunchTarget = WorkspaceConfig | AdHocLaunch


class CliLauncher(Protocol):
    """Structural contract every managed-CLI launcher satisfies.

    A launcher turns a :class:`LaunchTarget` plus a CLI-specific options object
    into a :class:`LaunchSpec` (argv/cwd/env). ``ClaudeLauncher``,
    ``CodexLauncher``, ``AntigravityLauncher``, ``CopilotLauncher``,
    ``CursorLauncher``, ``JunieLauncher`` and ``PiLauncher`` all conform;
    ``SessionManager`` keeps a registry keyed by CLI name and dispatches by
    ``SessionKind``. Launchers MAY additionally expose model enumeration
    (``list_models()``, a non-spawning ``cached_models``, optionally
    ``cached_model_details``, and a ``models_stale`` property — see
    :func:`model_cache_stale` — without which a cached list is never
    refreshed) — discovered by duck-typing in :func:`warm_cli_model_caches` /
    :func:`refresh_stale_model_caches` / :func:`build_cli_capabilities` rather
    than widening this Protocol, so launchers without it stay untouched.
    """

    async def build(
        self,
        target: LaunchTarget,
        options: Any,
        session_id: str | None = None,
    ) -> LaunchSpec: ...

    def resolve_binary(self) -> str:
        """Resolve the managed CLI's executable path (override → env → PATH →
        fallbacks), raising :class:`CliBinaryNotFoundError` when absent. Lets
        callers probe availability without building a full launch."""
        ...


def check_cwd_exists(cwd: str) -> str:
    """Raise ``FileNotFoundError`` with a clean ``filename`` if ``cwd`` is missing.

    Pre-empts ``pywinpty.PtyProcess.spawn`` / ``subprocess.Popen`` on bad paths
    so the session router/relay can map the error to a 400 with a readable,
    unescaped path — rather than letting Starlette's default 500 handler surface
    a ``repr``-escaped filename. Shared by the CLI launchers' cwd resolution and
    ``SessionManager`` Terminal-mode worktree resolution.
    """
    if not Path(cwd).exists():
        raise FileNotFoundError(2, "No such file or directory", cwd)
    return cwd


async def resolve_standard_worktree_cwd(
    target: LaunchTarget,
    *,
    worktree: bool,
    branch_name: str | None,
    worktree_mgr: WorktreeManager | None,
    fallback_prefix: str,
    base_branch: str | None = None,
) -> str:
    """Worktree-aware cwd resolution shared by the managed CLI launchers.

    Centralises the guard sequence both ``ClaudeLauncher`` (Standard mode) and
    ``CodexLauncher`` apply: an ad-hoc launch, a ``worktree=False`` request, or a
    worktree request against a non-git workspace all resolve to the bare cwd (a
    requested-but-unhonorable worktree is logged as a downgrade); a worktree
    request on a git workspace creates one via ``create_standard_worktree`` under
    ``fallback_prefix`` (e.g. ``claude-session`` / ``codex-session``). A missing
    ``WorktreeManager`` is a server misconfiguration and fails loud.

    Claude's Auto Scan (``identifier``) path is NOT routed here — it derives the
    branch from a Linear slug and calls the manager directly — so that launcher
    keeps its slug branch and delegates only the non-identifier case.
    """
    from .workspaces_store import safe_path_exists

    if isinstance(target, AdHocLaunch):
        if worktree:
            logger.warning(
                "worktree=true requested for ad-hoc launch %r; ignoring", "<ad-hoc>",
            )
        return check_cwd_exists(target.cwd)
    if not worktree:
        return check_cwd_exists(target.path)
    if not safe_path_exists(Path(target.path) / ".git"):
        logger.warning(
            "worktree=true requested for non-git workspace %r; ignoring", target.name,
        )
        return check_cwd_exists(target.path)
    if worktree_mgr is None:
        raise RuntimeError(
            "worktree=true requested but no WorktreeManager is configured; "
            "this is a server misconfiguration"
        )
    from mobaide.linear.worktree import create_standard_worktree

    result = await create_standard_worktree(
        worktree_mgr,
        target.path,
        branch_name,
        fallback_prefix=fallback_prefix,
        base_branch=base_branch,
    )
    return check_cwd_exists(result.path)


def _is_executable_file(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _normalise_user_path(path: str) -> str:
    return os.path.abspath(os.path.expandvars(os.path.expanduser(path)))


def _version_key(version_dir: str) -> tuple[int, ...]:
    """Parse a ``vX.Y.Z`` (or ``X.Y.Z``) folder name into a comparable tuple.

    Lexicographic sort would rank ``v9.x`` after ``v10.x`` because
    ``'1' < '9'``. Unparseable names (``latest``, ``lts``) get ``(0,)``, below
    any real version, instead of raising.
    """
    try:
        return tuple(int(p) for p in version_dir.lstrip("v").split("."))
    except ValueError:
        return (0,)


def _newest_version(pattern: str, version_dir_up: int) -> str | None:
    """The match of ``pattern`` with the highest version, where the version
    folder is ``version_dir_up`` levels above the matched file."""
    matches = glob.glob(pattern)
    if not matches:
        return None
    return max(matches, key=lambda m: _version_key(Path(m).parents[version_dir_up - 1].name))


def _env_dir(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value).expanduser() if value else default


def _node_version_manager_fallbacks(bin_name: str, home: Path) -> list[str]:
    """Where nvm, Volta, fnm, mise and asdf keep Node.js and its npm-global
    CLIs. A launchd or systemd service does not run the shell profile that
    puts them on PATH, so the agent looks in their folders. Without a default
    to follow, the newest installed Node.js wins."""
    data_home = _env_dir("XDG_DATA_HOME", home / ".local" / "share")
    candidates = [
        _newest_version(str(home / ".nvm" / "versions" / "node" / "*" / "bin" / bin_name), 2),
    ]
    fnm_dirs = (
        _env_dir("FNM_DIR", data_home / "fnm"),
        home / "Library" / "Application Support" / "fnm",
        home / ".fnm",
    )
    for fnm_dir in dict.fromkeys(fnm_dirs):
        candidates.append(str(fnm_dir / "aliases" / "default" / "bin" / bin_name))
        candidates.append(
            _newest_version(
                str(fnm_dir / "node-versions" / "*" / "installation" / "bin" / bin_name), 3
            )
        )
    mise_dir = _env_dir("MISE_DATA_DIR", data_home / "mise")
    candidates.append(
        _newest_version(str(mise_dir / "installs" / "node" / "*" / "bin" / bin_name), 2)
    )
    asdf_dir = _env_dir("ASDF_DATA_DIR", home / ".asdf")
    candidates.append(
        _newest_version(str(asdf_dir / "installs" / "nodejs" / "*" / "bin" / bin_name), 2)
    )
    # Volta's installer creates its node and npm shims before any Node.js is
    # installed, and such a shim only fails: last, and only with a Node.js.
    volta_dir = _env_dir("VOLTA_HOME", home / ".volta")
    if glob.glob(str(volta_dir / "tools" / "image" / "node" / "*")):
        candidates.append(str(volta_dir / "bin" / bin_name))
    return [candidate for candidate in candidates if candidate]


def posix_npm_fallbacks(bin_name: str) -> list[str]:
    """Common POSIX install locations for an npm-global CLI ``bin_name``."""
    home = Path.home()
    candidates = [
        str(home / ".npm-global" / "bin" / bin_name),
        str(home / ".local" / "bin" / bin_name),
        f"/usr/local/bin/{bin_name}",
        f"/opt/homebrew/bin/{bin_name}",
    ]
    return candidates + _node_version_manager_fallbacks(bin_name, home)


def windows_npm_fallbacks(bin_name: str) -> list[str]:
    """Common Windows install locations for an npm-global CLI ``bin_name``.

    Last-ditch guess for environments where neither the operator override nor
    PATH resolves ``<bin_name>.cmd``: probe the default ``%APPDATA%\\npm\\``
    landing site for ``npm install -g``, plus the relocated variants under
    ``%LOCALAPPDATA%`` / ``%USERPROFILE%`` and the machine-scope
    ``%ProgramData%\\npm`` / ``%ProgramFiles%\\nodejs`` locations some operators
    use.
    """
    candidates: list[str] = []
    for var in ("APPDATA", "LOCALAPPDATA", "USERPROFILE"):
        base = os.environ.get(var)
        if not base:
            continue
        if var == "USERPROFILE":
            for suffix in (
                rf"AppData\Roaming\npm\{bin_name}.cmd",
                rf"AppData\Roaming\npm\{bin_name}.exe",
            ):
                candidates.append(os.path.join(base, suffix))
        else:
            for suffix in (rf"npm\{bin_name}.cmd", rf"npm\{bin_name}.exe"):
                candidates.append(os.path.join(base, suffix))
    program_data = os.environ.get("ProgramData") or r"C:\ProgramData"
    candidates.append(os.path.join(program_data, "npm", f"{bin_name}.cmd"))
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(os.path.join(program_files, "nodejs", f"{bin_name}.cmd"))
    return candidates


def resolve_cli_binary(
    *,
    override: str | None,
    env_var: str,
    which_names: tuple[str, ...],
    fallbacks: list[str],
    error_cls: type[CliBinaryNotFoundError],
) -> str:
    """Locate a managed-CLI executable via override → env → PATH → fallbacks.

    Resolution order (high → low):
      1. ``override`` arg (config-supplied bin path).
      2. ``env_var`` (a direct shell export, e.g. ``MOBAIDE_CODEX_BIN``).
      3. PATH, for each of ``which_names``, including folders added to the
         saved PATH since the agent started (:func:`which_first`).
      4. ``fallbacks`` (platform-specific candidate paths the caller built).

    Stateless — caching is the caller's responsibility (each launcher caches the
    result until that file disappears). Raises ``error_cls`` with every probed path tagged
    by source (``override:`` / ``env:`` / ``PATH:name`` / ``fallback:``) so the
    mobile client can tell the operator which lookup channel was tried.
    """
    searched: list[str] = []

    typed_candidates: list[tuple[str, str]] = []
    if override:
        typed_candidates.append(("override", _normalise_user_path(override)))
    env_val = os.environ.get(env_var)
    if env_val:
        typed_candidates.append(("env", _normalise_user_path(env_val)))

    for label, path in typed_candidates:
        searched.append(f"{label}:{path}")
        if _is_executable_file(path):
            return path

    searched.extend(f"PATH:{name}" for name in which_names)
    hit = which_first(which_names)
    if hit:
        return hit

    for candidate in fallbacks:
        searched.append(f"fallback:{candidate}")
        if _is_executable_file(candidate):
            return candidate

    raise error_cls(searched)


def probe_cli_available(launcher: CliLauncher) -> bool:
    """Whether ``launcher``'s managed CLI binary resolves on this host.

    Wraps the launcher's own ``resolve_binary`` (override → env → PATH →
    fallbacks) so the verdict matches what a real session spawn would resolve —
    an enabled mode in the UI therefore implies a spawnable CLI. Never raises
    and never spawns a subprocess: resolution only reads PATH (and, on Windows,
    the saved PATH in the registry) and stats candidate files, so a missing
    binary returns ``False``.
    """
    try:
        launcher.resolve_binary()
        return True
    except CliBinaryNotFoundError:
        return False


def build_cli_capabilities(
    launchers: Mapping[str, CliLauncher],
    *,
    models_pending: bool = False,
) -> dict[str, dict[str, object]]:
    """Map each registered CLI launcher to its capability entry.

    Every entry carries ``{"available": <bool>}``. Launchers whose model list
    has been enumerated (see :func:`warm_cli_model_caches`) additionally carry
    ``{"models": [...]}``, and — when the CLI's catalog exposes per-model
    reasoning levels — ``{"model_details": [{"id", "efforts", "default_effort"?},
    ...]}``. Both keys are omitted — never emitted empty — when enumeration is
    unsupported or produced nothing, so clients fall back to their hardcoded
    lists on the same absent/empty signal for old and new agents alike. Reads
    only in-memory caches: never spawns a subprocess, so ``GET /api/version``
    latency is unaffected.

    ``models_pending=True`` (the caller saw the model warm task still
    running after its bounded wait) additionally marks each enumeration-
    capable launcher whose own cache is still cold with
    ``{"models_pending": true}`` — omitted, never false, otherwise. The marker
    tells clients the absence of ``models`` / ``model_details`` in that entry
    is a cache still warming, NOT an agent without enumeration: they keep
    persisted catalog selections instead of reconciling them away, and may
    re-probe. The per-entry cold-cache condition matters because the warm task
    probes launchers sequentially: a CLI that already memoized its result
    (Codex always does, fallback included) must not read as pending — and
    therefore un-reconciled — merely because a sibling's probe is still
    running. Gating on the running task (not cache state alone) is what keeps
    a CLI whose enumeration deliberately memoizes nothing on failure
    (Antigravity) from ever being reported as eternally pending.

    A launcher's ``capability_flags`` (a mapping of feature keys, such as
    Codex's ``{"auto_review": true}``) joins its entry: clients show a
    launch option only behind its key, because an older agent drops an
    option field it does not know.

    Shared by both transports that answer ``GET /api/version`` — the FastAPI
    handler (direct) and the relay client's proxy branch (relay) — so they
    report identical availability; one source here is what stops the two
    hand-maintained handlers drifting apart. Driven off the agent's
    ``cli_launchers`` registry, so a newly registered CLI is reported with no
    further change.
    """
    capabilities: dict[str, dict[str, object]] = {}
    for cli_id, launcher in (launchers or {}).items():
        entry: dict[str, object] = {"available": probe_cli_available(launcher)}
        models = getattr(launcher, "cached_models", None)
        if models:
            entry["models"] = list(models)
        details = getattr(launcher, "cached_model_details", None)
        if details:
            entry["model_details"] = [dict(detail) for detail in details]
        if (
            models_pending
            and models is None
            and callable(getattr(launcher, "list_models", None))
        ):
            entry["models_pending"] = True
        flags = getattr(launcher, "capability_flags", None)
        if isinstance(flags, Mapping):
            entry.update(flags)
        capabilities[cli_id] = entry
    return capabilities


# Upper bound on how long a version handler waits for the model warm task.
# Generous vs the observed ~100ms enumeration, deliberately SHORTER than one
# legitimate probe attempt (each subprocess gets 10s, and the old-CLI path may
# take two): waiting out the full legitimate worst case (~30s across CLIs)
# would run ``GET /api/version`` into the mobile clients' 30s read deadlines.
# A warm task still running after this wait is not lied about — the response
# carries ``models_pending`` so clients treat the cold shape as provisional.
_MODEL_WARMUP_WAIT = 3.0


async def await_model_cache_warmup(
    warm_task: asyncio.Task | None, timeout: float = _MODEL_WARMUP_WAIT
) -> None:
    """Briefly await the model-cache warm task (startup or TTL refresh) before answering
    ``GET /api/version``.

    A version probe that lands while the warm task is still running would see
    cold caches and emit no ``models`` / ``model_details`` keys — on the wire
    indistinguishable from an old agent without enumeration, which makes
    clients reconcile a persisted catalog reasoning effort down to the static
    default. Bounded and best-effort: a finished or absent task returns
    immediately, a wedged one falls through after ``timeout`` to today's
    absent-keys shape, and ``shield`` keeps the timeout from cancelling the
    warm task itself. Shared by both ``/api/version`` transports (direct
    FastAPI handler and relay proxy) so they stay in lockstep.
    """
    if warm_task is None or warm_task.done():
        return
    try:
        await asyncio.wait_for(asyncio.shield(warm_task), timeout=timeout)
    except TimeoutError:
        pass
    except asyncio.CancelledError:
        # The warm task dying at shutdown must not error the handler; the
        # handler's own cancellation still propagates.
        if not warm_task.cancelled():
            raise
    except Exception:
        # warm_cli_model_caches isolates per-CLI failures, so this is a bug
        # guard: never let it break the version endpoint.
        logger.warning("model warmup wait failed", exc_info=True)


# How long a model list is served before the next ``GET /api/version``
# re-enumerates it; a CLI's catalog changes under a running agent (remote
# catalog refresh, CLI upgrade).
MODEL_CACHE_TTL = 300.0


def model_cache_stale(checked_at: float | None, ttl: float = MODEL_CACHE_TTL) -> bool:
    """Whether a model list last enumerated at ``checked_at`` (a
    ``time.monotonic()`` reading, ``None`` = never) is due for re-enumeration."""
    return checked_at is None or time.monotonic() - checked_at >= ttl


def refresh_stale_model_caches(state: Any) -> asyncio.Task | None:
    """Return the model-warm task a ``GET /api/version`` should wait on.

    Single-flight: a running warm task is returned as-is; once finished, a
    launcher with ``models_stale`` triggers one new :func:`warm_cli_model_caches`
    run, stored on ``state.cli_models_warmup`` so direct and relay probes share
    it. A refresh running longer than ``_MODEL_WARMUP_WAIT`` returns ``None`` so
    a wedged CLI costs no later request a wait.
    """
    task = getattr(state, "cli_models_warmup", None)
    if task is None:
        return None
    if not task.done():
        started = getattr(state, "cli_models_refresh_started", None)
        if started is not None and time.monotonic() - started >= _MODEL_WARMUP_WAIT:
            return None
        return task
    launchers = getattr(state, "cli_launchers", None) or {}
    if not any(getattr(launcher, "models_stale", False) for launcher in launchers.values()):
        return task
    task = asyncio.create_task(warm_cli_model_caches(launchers), name="cli-models-warmup")
    state.cli_models_warmup = task
    state.cli_models_refresh_started = time.monotonic()
    return task


async def warm_cli_model_caches(launchers: Mapping[str, CliLauncher]) -> None:
    """Populate each launcher's model-list cache, off the request path.

    Kicked as a background task at agent startup, and again by
    :func:`refresh_stale_model_caches` once a cached list outlives
    :data:`MODEL_CACHE_TTL`, so :func:`build_cli_capabilities` (and therefore
    ``GET /api/version``) only ever reads an in-memory cache. Duck-typed:
    launchers advertise support by exposing ``list_models()``, which itself
    returns a still-fresh cache without spawning; each probe is isolated so
    one broken CLI cannot stop the others from warming.
    """
    for cli_id, launcher in (launchers or {}).items():
        list_models = getattr(launcher, "list_models", None)
        if list_models is None:
            continue
        try:
            await list_models()
        except Exception:
            logger.warning("model enumeration failed for %s", cli_id, exc_info=True)


_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_VERSION_TIMEOUT = 10.0
# (path, mtime_ns) → parsed version: an update replaces the file, so a new
# mtime asks again.
_version_cache: dict[tuple[str, int], tuple[int, int, int] | None] = {}


def cli_version(
    cli_bin: str, env: Mapping[str, str] | None = None
) -> tuple[int, int, int] | None:
    """``<cli> --version`` parsed to ``(major, minor, patch)``; None when the
    CLI cannot run or prints no version. Blocking: call it off the event loop.
    ``env`` should be the launch environment: an npm install is a Node script
    that finds ``node`` only on the PATH the launcher builds."""
    try:
        key = (cli_bin, os.stat(cli_bin).st_mtime_ns)
    except OSError:
        return None
    if key in _version_cache:
        return _version_cache[key]
    try:
        done = subprocess.run(
            shim_safe_argv(cli_bin, "--version"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_VERSION_TIMEOUT,
            creationflags=WINDOWS_NO_WINDOW,
            env=dict(env) if env is not None else None,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    match = _VERSION_RE.search(done.stdout.decode("utf-8", "replace"))
    version = (
        (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))
        if done.returncode == 0 and match is not None
        else None
    )
    _version_cache[key] = version
    return version


def fresh_cli_version(
    cli_bin: str, env: Mapping[str, str] | None = None
) -> tuple[int, int, int] | None:
    """:func:`cli_version` read again, past its cache: an npm install of
    Copilot updates itself behind a loader file that never changes. A read
    that fails leaves the cached version in place."""
    cached = {key: old for key, old in list(_version_cache.items()) if key[0] == cli_bin}
    for key in cached:
        _version_cache.pop(key, None)
    version = cli_version(cli_bin, env)
    if version is None:
        _version_cache.update(cached)
    return version


def cli_help_text(
    cli_bin: str, env: Mapping[str, str] | None = None, timeout: float = _VERSION_TIMEOUT,
) -> str | None:
    """``<cli> --help`` output (stdout and stderr), or None when the CLI
    cannot run. Not cached. Blocking: call it off the event loop."""
    try:
        done = subprocess.run(
            shim_safe_argv(cli_bin, "--help"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            creationflags=WINDOWS_NO_WINDOW,
            env=dict(env) if env is not None else None,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace")


def version_text(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def checked_version(
    cli_bin: str, env: Mapping[str, str], minimum: tuple[int, int, int]
) -> tuple[int, int, int] | None:
    """:func:`cli_version`, read past its cache before the CLI counts as
    older than ``minimum``: an update can leave the file's time as it was."""
    version = cli_version(cli_bin, env)
    if version is not None and version < minimum:
        version = fresh_cli_version(cli_bin, env) or version
    return version


def outdated_version(
    cli_bin: str, env: Mapping[str, str], minimum: tuple[int, int, int]
) -> tuple[int, int, int] | None:
    """The version of a CLI older than ``minimum``; None for a newer one and
    for one that cannot be read. Blocking, as :func:`cli_version`."""
    version = checked_version(cli_bin, env, minimum)
    return version if version is not None and version < minimum else None


async def require_feature_version(
    cli_bin: str,
    env: Mapping[str, str],
    minimum: tuple[int, int, int],
    *,
    feature: str,
    product: str,
    update_command: str,
    alternative: str,
) -> None:
    """Refuse ``feature`` with a clear message on a CLI older than
    ``minimum``; ``alternative`` ends the message ("turn Code Mode off").
    A version that cannot be read does not block the launch."""
    version = await asyncio.to_thread(outdated_version, cli_bin, env, minimum)
    if version is not None:
        raise ValueError(
            f"{feature} needs {product} {version_text(minimum)} or later. "
            f"This PC has {version_text(version)}: run `{update_command}` there, "
            f"or {alternative}."
        )


async def require_code_mode_version(
    cli_bin: str,
    env: Mapping[str, str],
    minimum: tuple[int, int, int],
    *,
    product: str,
    update_command: str,
) -> None:
    """:func:`require_feature_version` for Code Mode."""
    await require_feature_version(
        cli_bin,
        env,
        minimum,
        feature="Code Mode",
        product=product,
        update_command=update_command,
        alternative="turn Code Mode off",
    )


def prepend_path_dir(env: dict[str, str], directory: str) -> None:
    """Prepend ``directory`` to ``env['PATH']`` in place, skipping no-ops.

    Does nothing when ``directory`` is empty or already on PATH — so a launcher
    can unconditionally surface its resolved-binary dir without duplicating an
    entry. Shared by the per-CLI launchers' ``_build_env``.
    """
    if not directory:
        return
    sep = os.pathsep
    existing = env.get("PATH", "")
    parts = existing.split(sep) if existing else []
    if directory in parts:
        return
    env["PATH"] = f"{directory}{sep}{existing}" if existing else directory


def append_path_dir(env: dict[str, str], directory: str) -> None:
    """Append ``directory`` to ``env['PATH']`` in place, unless it is empty or
    already there. Last, not first: the folder must not change which
    ``python3``, ``node`` or ``git`` the session resolves."""
    if not directory:
        return
    existing = env.get("PATH", "")
    parts = existing.split(os.pathsep) if existing else []
    if directory not in parts:
        env["PATH"] = os.pathsep.join([*parts, directory])


def _conda_env_dirs(conda_env: str) -> list[Path]:
    """The folders of a conda env given by name or absolute path, best first."""
    path = Path(conda_env)
    if path.is_absolute():
        return [path]
    active = [
        Path(value)
        for variable in ("CONDA_PREFIX", "CONDA_ROOT")
        if (value := os.environ.get(variable))
    ]
    # An agent that runs as a service has no ``CONDA_*`` variable. Conda lists
    # every env it creates in this file.
    try:
        registry = (Path.home() / ".conda" / "environments.txt").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        registry = ""
    known = [Path(line.strip()) for line in registry.splitlines()]
    dirs: list[Path] = []
    if conda_env == "base":
        # The install itself, the only env folder with a ``condabin``.
        for prefix in active:
            dirs += [prefix, prefix.parent.parent]
        dirs = [env_dir for env_dir in dirs + known if os.path.isdir(env_dir / "condabin")]
    else:
        for prefix in active:
            # The base env holds the named ones; a named one is their sibling.
            dirs += [prefix / "envs" / conda_env, prefix.parent / conda_env]
        name = os.path.normcase(conda_env)
        dirs += [env_dir for env_dir in known if os.path.normcase(env_dir.name) == name]
    return [env_dir for env_dir in dirs if os.path.isdir(env_dir / "conda-meta")]


def conda_env_bin(conda_env: str) -> str | None:
    """The PATH entries, joined, of a conda env given by name or absolute path.

    Returns None if it cannot be resolved — the caller skips the PATH prepend
    rather than break the launch.
    """
    # On Windows ``python.exe`` is in the env's own folder, not in ``Scripts``.
    subfolders = ("", "Library/bin", "Scripts") if platform.system() == "Windows" else ("bin",)
    for env_dir in _conda_env_dirs(conda_env):
        entries = [str(env_dir / sub) for sub in subfolders if os.path.isdir(env_dir / sub)]
        if entries:
            return os.pathsep.join(entries)
    logger.warning(
        "conda environment %r not found; the session starts without it", conda_env,
    )
    return None
