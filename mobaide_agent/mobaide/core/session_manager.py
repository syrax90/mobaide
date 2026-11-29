from __future__ import annotations

import asyncio
import functools
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

try:
    from mobaide.agent.logging import audit_event, get_logger, log_call
except Exception:  # pragma: no cover - logging package optional during isolated tests
    import logging
    def get_logger(name): return logging.getLogger(name)
    def log_call(*args, **kwargs):
        def deco(fn): return fn
        return deco
    def audit_event(*args, **kwargs): pass

from .antigravity_launcher import AntigravityLauncher, AntigravityOptions
from .attention_dedupe import SharedTurnDedupe
from .claude_launcher import (
    AdHocLaunch,
    ClaudeLauncher,
    ClaudeOptions,
    check_cwd_exists,
)
from .cli_launcher import CliLauncher, append_path_dir
from .codex_launcher import CodexLauncher, CodexOptions
from .copilot_launcher import CopilotLauncher, CopilotOptions
from .cursor_launcher import CursorLauncher, CursorOptions
from .held_pty import (
    HOLDER_POOL,
    SUPPORTED_PROTOCOLS,
    HeldSessions,
    HolderProbe,
    valid_session_id,
)
from .pty_holder import SOCKET_SUFFIX
from .junie_launcher import JunieLauncher, JunieOptions
from .models import (
    SessionConfig,
    SessionInfo,
    SessionKind,
    SessionState,
    session_to_wire_dict,
)
from .opencode_launcher import OpenCodeLauncher, OpenCodeOptions
from .pi_launcher import PiLauncher, PiOptions
from .workspaces_config import WorkspaceConfig
from .workspaces_store import WorkspacesStore, safe_path_exists
from .pty_backend import PtyBackend, create_pty_backend
from .session import TerminalSession

if TYPE_CHECKING:
    from mobaide.acp.agents import ChatAgentSpec
    from mobaide.acp.session import ChatSession
    from mobaide.linear.worktree import WorktreeManager

logger = get_logger(__name__)


class MaxSessionsError(RuntimeError):
    """Raised when the session limit has been reached."""


def _restore_session(
    meta: Mapping[str, Any], session_id: str,
) -> tuple[SessionConfig, dict[str, Any]]:
    """Rebuild a session's config, and the state to restore, from what its
    holder stored. Raises ``KeyError``, ``TypeError`` or ``ValueError`` when
    the stored data cannot describe a session."""
    if meta["session_id"] != session_id:
        raise ValueError("metadata of another session")
    command = meta["command"]
    if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
        raise TypeError("command is not a list of strings")
    kind_value = meta["kind"]
    if not isinstance(kind_value, str):
        raise TypeError("kind is not a string")
    try:
        kind: SessionKind | str = SessionKind(kind_value)
    except ValueError:
        # An account's custom agent type: the raw ``custom_<id>`` wire value.
        kind = kind_value
    created_at = datetime.fromisoformat(meta["created_at"])
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    defaults = SessionConfig(session_id=session_id, command=command)
    quiet = meta.get("attention_quiet_seconds")
    config = SessionConfig(
        session_id=session_id,
        command=command,
        cwd=_optional_str(meta.get("cwd")),
        kind=kind,
        kind_label=_optional_str(meta.get("kind_label")),
        project_name=_optional_str(meta.get("project_name")),
        worktree_branch=_optional_str(meta.get("worktree_branch")),
        worktree_workspace=_optional_str(meta.get("worktree_workspace")),
        ring_buffer_bytes=int(meta.get("ring_buffer_bytes") or defaults.ring_buffer_bytes),
        scrollback_size=int(meta.get("scrollback_size") or defaults.scrollback_size),
        attention_quiet_seconds=float(quiet) if isinstance(quiet, (int, float)) else None,
        # The CLI started long ago: a quiet terminal is not a stalled start.
        startup_stall_seconds=0,
    )
    restored = {
        "created_at": created_at,
        "title": _optional_str(meta.get("title")),
        "attention": _optional_str(meta.get("attention")),
        "exit_reason": _optional_str(meta.get("exit_reason")),
        "hook_token": _optional_str(meta.get("hook_token")),
    }
    return config, restored


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


class SessionManager:
    """Manages multiple TerminalSession instances with liveness monitoring."""

    def __init__(
        self,
        max_sessions: int = 32,
        workspaces_store: WorkspacesStore | None = None,
        launcher: ClaudeLauncher | None = None,
        codex_launcher: CodexLauncher | None = None,
        antigravity_launcher: AntigravityLauncher | None = None,
        opencode_launcher: OpenCodeLauncher | None = None,
        copilot_launcher: CopilotLauncher | None = None,
        cursor_launcher: CursorLauncher | None = None,
        junie_launcher: JunieLauncher | None = None,
        pi_launcher: PiLauncher | None = None,
        worktree_mgr: WorktreeManager | None = None,
        event_bus: Any | None = None,
        on_session_created: Callable[[TerminalSession], Awaitable[None] | None] | None = None,
        on_session_removed: Callable[[str], Awaitable[None] | None] | None = None,
        session_dto_factory: Callable[[SessionInfo], dict] | None = None,
        backend_factory: Callable[[], PtyBackend] = create_pty_backend,
        chat_agents: Mapping[str, ChatAgentSpec] | None = None,
        held_sessions: HeldSessions | None = None,
    ) -> None:
        self._sessions: dict[str, TerminalSession | ChatSession] = {}
        self._lock = asyncio.Lock()
        self._max_sessions = max_sessions
        self._liveness_task: asyncio.Task[None] | None = None
        self._workspaces_store = workspaces_store
        # ``launcher`` keeps its historical name (the Claude launcher); the
        # Codex, Antigravity, OpenCode, Copilot, Cursor, Junie and Pi launchers are
        # siblings.
        # Dispatch picks between them per session.
        self._launcher = launcher
        self._codex_launcher = codex_launcher
        self._antigravity_launcher = antigravity_launcher
        self._opencode_launcher = opencode_launcher
        self._copilot_launcher = copilot_launcher
        self._cursor_launcher = cursor_launcher
        self._junie_launcher = junie_launcher
        self._pi_launcher = pi_launcher
        self._worktree_mgr = worktree_mgr
        self._event_bus = event_bus
        self._on_session_created = on_session_created
        self._on_session_removed = on_session_removed
        self._session_dto_factory = session_dto_factory or session_to_wire_dict
        # Per-session PTY backend constructor. Defaults to the real
        # platform backend; ``create_app`` swaps in ``FakePtyBackend`` when
        # ``MOBAIDE_ENV=test`` so a disposable agent spawns no real shells.
        self._backend_factory = backend_factory
        # Set when terminal sessions run in holder processes and so outlive
        # this agent process (``PERSIST_TERMINAL_SESSIONS``). ``None``: every
        # session uses ``backend_factory``.
        self._held = held_sessions
        # Agents that can run a session in the chat UI (over ACP), by kind.
        self._chat_agents: Mapping[str, ChatAgentSpec] = chat_agents or {}
        # Shared by every session so a chat and a terminal showing one live
        # Codex thread raise one alert per event, not two.
        self._attention_dedupe = SharedTurnDedupe()

    @property
    def chat_agents(self) -> Mapping[str, ChatAgentSpec]:
        return self._chat_agents

    async def _publish_sessions_changed(self) -> None:
        if self._event_bus is None:
            return
        sessions_now = self.list_sessions()
        try:
            self._event_bus.publish(
                "sessions.changed",
                {"sessions": [self._session_dto_factory(s) for s in sessions_now]},
            )
        except Exception:
            logger.exception("session_manager.publish_failed")

    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    @log_call(name="session_manager.create_session", log_args=("config",))
    async def create_session(self, config: SessionConfig) -> TerminalSession | ChatSession:
        """Create, start, and register a new terminal session.

        Dispatch matrix on (``project_name``, managed-CLI options). A session is
        "managed" when it carries ``claude_options``, ``codex_options``,
        ``antigravity_options``, ``opencode_options``, ``copilot_options``,
        ``cursor_options``, ``junie_options`` or ``pi_options`` — the entry layers normalise exactly one of them via
        ``resolve_spawn_args``, so a raw shell session (none set) keeps its
        caller-supplied argv:

        * stored workspace + managed → ``_apply_workspace_launch`` builds full
          argv/cwd/env via the matching launcher against ``WorkspacesStore``.
        * stored workspace + shell → ``_resolve_workspace_cwd`` only fills ``cwd`` so
          the caller's login-shell (or custom-type) argv stays intact.
        * no workspace + managed → ``_apply_adhoc_launch`` builds a launch against
          the bare ``config.cwd`` (custom-path mode); never touches
          ``WorkspacesStore``.
        * no workspace + shell → raw Terminal session in ``config.cwd`` (or the
          default cwd if ``cwd`` is also ``None``); no resolution required.

        ``config.ui == "chat"`` takes the ACP path instead
        (:meth:`_create_chat_session`).
        """
        if config.opencode_options is not None and config.opencode_options.connect:
            # ``opencode auth login`` is an interactive terminal program that
            # ends when the sign-in does.
            config.ui = "terminal"
            config.exits_when_done = True
        if config.ui == "chat":
            return await self._create_chat_session(config)
        managed = (
            config.claude_options is not None
            or config.codex_options is not None
            or config.antigravity_options is not None
            or config.opencode_options is not None
            or config.copilot_options is not None
            or config.cursor_options is not None
            or config.junie_options is not None
            or config.pi_options is not None
        )
        if config.project_name is not None:
            if managed:
                await self._apply_workspace_launch(config)
            else:
                await self._resolve_workspace_cwd(config)
        elif managed:
            await self._apply_adhoc_launch(config)
        async with self._lock:
            if len(self._sessions) >= self._max_sessions:
                raise MaxSessionsError(
                    f"Maximum session limit ({self._max_sessions}) reached",
                )
            if config.session_id in self._sessions:
                raise ValueError(
                    f"Session with id '{config.session_id}' already exists",
                )
            session = self._new_terminal_session(config)
            await session.start()
            self._sessions[config.session_id] = session
            logger.info(
                "session.created",
                session_id=config.session_id,
                active=len(self._sessions),
                max_sessions=self._max_sessions,
            )
        await self._after_create(session)
        return session

    def _new_terminal_session(self, config: SessionConfig) -> TerminalSession:
        held = self._held
        held_backend = held.backend_for(config) if held is not None else None
        if held is None or held_backend is None:
            return TerminalSession(
                config,
                backend=self._backend_factory(),
                attention_dedupe=self._attention_dedupe,
            )
        return TerminalSession(
            config,
            backend=held_backend,
            attention_dedupe=self._attention_dedupe,
            hook_token=held.hook_token,
        )

    def find_chat_session(self, kind: str, chat_resume_id: str) -> ChatSession | None:
        """The live chat session already showing the agent session
        ``chat_resume_id``, if any."""
        for session in self._sessions.values():
            if getattr(session, "is_chat", False) is not True:
                continue
            info_kind = session.to_info().kind
            info_kind = info_kind.value if isinstance(info_kind, SessionKind) else info_kind
            if info_kind == kind and session.acp_session_id == chat_resume_id:  # type: ignore[union-attr]
                return session  # type: ignore[return-value]
        return None

    async def _create_chat_session(self, config: SessionConfig) -> TerminalSession | ChatSession:
        """Create a chat (ACP) session; reuses the open one for a resume."""
        from mobaide.acp.session import ChatSession

        kind = config.kind.value if isinstance(config.kind, SessionKind) else config.kind
        spec = self._chat_agents.get(kind)
        if spec is None:
            raise ValueError(f"The chat view is not available for {kind} sessions")
        if config.chat_resume_id:
            existing = self.find_chat_session(kind, config.chat_resume_id)
            if existing is not None:
                return existing
        options = (
            config.claude_options
            or config.codex_options
            or config.antigravity_options
            or config.opencode_options
            or config.copilot_options
            or config.cursor_options
            or config.junie_options
            or config.pi_options
        )
        if config.chat_resume_id and options is not None and getattr(options, "worktree", False):
            options = replace(options, worktree=False)
        if config.chat_launch_target is not None:
            target = config.chat_launch_target
        elif config.project_name is not None:
            if self._workspaces_store is None:
                raise ValueError("workspace_name set but agent has no workspaces store")
            workspace = self._workspaces_store.get(config.project_name)
            if workspace is None:
                raise KeyError(f"Workspace '{config.project_name}' not found")
            target = workspace
        else:
            if config.cwd is None:
                raise ValueError("cwd is required for a session without a workspace")
            target = AdHocLaunch(cwd=config.cwd)
        plan = await spec.prepare(target, options)
        if config.chat_initial_config is not None:
            # A fork goes on with the settings of the chat it came from.
            plan.initial_config = list(config.chat_initial_config)
        if config.trust_folder:
            plan.trust = None
        if config.chat_path_append:
            append_path_dir(plan.env, config.chat_path_append)
        if config.project_name is not None and options is not None and getattr(options, "worktree", False):
            self._remember_worktree_base(config.project_name, options.base_branch)
            config.worktree_branch = await self._worktree_branch(target.path, plan.cwd)
        config.command = plan.argv
        config.cwd = plan.cwd
        config.env = plan.env
        async with self._lock:
            # Again under the lock: a concurrent resume of the same stored
            # session may have registered while ``prepare`` awaited.
            if config.chat_resume_id:
                existing = self.find_chat_session(kind, config.chat_resume_id)
                if existing is not None:
                    return existing
            if len(self._sessions) >= self._max_sessions:
                raise MaxSessionsError(
                    f"Maximum session limit ({self._max_sessions}) reached",
                )
            if config.session_id in self._sessions:
                raise ValueError(
                    f"Session with id '{config.session_id}' already exists",
                )
            session = ChatSession(
                config,
                plan,
                agent_title=spec.display_name,
                load_session_id=config.chat_resume_id,
                attention_dedupe=self._attention_dedupe,
                fork_opener=functools.partial(self._open_chat_fork, config, target),
            )
            await session.start()
            self._sessions[config.session_id] = session
            logger.info(
                "session.created",
                session_id=config.session_id,
                ui="chat",
                active=len(self._sessions),
                max_sessions=self._max_sessions,
            )
        await self._after_create(session)
        return session

    async def _open_chat_fork(
        self,
        source: SessionConfig,
        target: object,
        acp_session_id: str,
        answer: str | None,
        initial_config: list[Any],
    ) -> dict[str, Any]:
        """Open the fork ``acp_session_id`` of the chat ``source`` as a new
        chat session, the way Continue a session opens a stored one: the same
        agent, workspace and options, in the folder the source runs in (its
        worktree, never a new one). Returns the new session's row."""
        cwd = source.cwd
        if cwd is None:
            raise ValueError("The chat has no folder")
        launch = (
            replace(target, path=cwd) if isinstance(target, WorkspaceConfig) else AdHocLaunch(cwd=cwd)
        )
        fork = SessionConfig(
            session_id=uuid.uuid4().hex[:12],
            command=[],
            cwd=cwd,
            project_name=source.project_name,
            claude_options=source.claude_options,
            codex_options=source.codex_options,
            antigravity_options=source.antigravity_options,
            opencode_options=source.opencode_options,
            copilot_options=source.copilot_options,
            cursor_options=source.cursor_options,
            junie_options=source.junie_options,
            pi_options=source.pi_options,
            kind=source.kind,
            kind_label=source.kind_label,
            worktree_branch=source.worktree_branch,
            worktree_workspace=source.worktree_workspace,
            attention_quiet_seconds=source.attention_quiet_seconds,
            ui="chat",
            chat_resume_id=acp_session_id,
            chat_launch_target=launch,
            # The source chat opened this folder already.
            trust_folder=True,
            chat_path_append=source.chat_path_append,
            chat_initial_config=initial_config,
            chat_fork_answer=answer,
            chat_title_prefix="Fork: ",
        )
        session = await self.create_session(fork)
        return self._session_dto_factory(session.to_info())

    async def _after_create(self, session: TerminalSession | ChatSession) -> None:
        # Eager hook (e.g. attach SessionEventFanout) so headless sessions
        # — like Auto Scan subsessions — start fanning out events without
        # requiring a /ws/session/{id} client to first attach.
        if self._on_session_created is not None:
            try:
                result = self._on_session_created(session)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("session_manager.on_created_hook_failed")
        # Single source of truth for sessions.changed.
        await self._publish_sessions_changed()

    def _launcher_and_options(
        self, config: SessionConfig,
    ) -> tuple[
        CliLauncher,
        ClaudeOptions
        | CodexOptions
        | AntigravityOptions
        | OpenCodeOptions
        | CopilotOptions
        | CursorOptions
        | JunieOptions
        | PiOptions,
    ]:
        """Pick the launcher + options for a managed session.

        ``resolve_spawn_args`` guarantees exactly one of ``claude_options`` /
        ``codex_options`` / ``antigravity_options`` / ``opencode_options`` /
        ``copilot_options`` / ``cursor_options`` / ``junie_options`` / ``pi_options`` is set, so presence is the
        discriminator. Raises if the requested CLI's launcher was not wired into
        this manager.
        """
        if config.opencode_options is not None:
            if self._opencode_launcher is None:
                raise ValueError(
                    "opencode session requested but agent has no OpenCode launcher",
                )
            return self._opencode_launcher, config.opencode_options
        if config.copilot_options is not None:
            if self._copilot_launcher is None:
                raise ValueError(
                    "copilot session requested but agent has no Copilot launcher",
                )
            return self._copilot_launcher, config.copilot_options
        if config.cursor_options is not None:
            if self._cursor_launcher is None:
                raise ValueError(
                    "cursor session requested but agent has no Cursor launcher",
                )
            return self._cursor_launcher, config.cursor_options
        if config.junie_options is not None:
            if self._junie_launcher is None:
                raise ValueError(
                    "junie session requested but agent has no Junie launcher",
                )
            return self._junie_launcher, config.junie_options
        if config.pi_options is not None:
            if self._pi_launcher is None:
                raise ValueError(
                    "pi session requested but agent has no Pi launcher",
                )
            return self._pi_launcher, config.pi_options
        if config.antigravity_options is not None:
            if self._antigravity_launcher is None:
                raise ValueError(
                    "antigravity session requested but agent has no Antigravity launcher",
                )
            return self._antigravity_launcher, config.antigravity_options
        if config.codex_options is not None:
            if self._codex_launcher is None:
                raise ValueError(
                    "codex session requested but agent has no Codex launcher",
                )
            return self._codex_launcher, config.codex_options
        if self._launcher is None:
            raise ValueError(
                "claude session requested but agent has no Claude launcher",
            )
        return self._launcher, config.claude_options or ClaudeOptions()

    async def _apply_workspace_launch(self, config: SessionConfig) -> None:
        """Resolve a workspace via the matching launcher and overwrite command/cwd/env in place.

        The lookup goes through the live ``WorkspacesStore`` so callers always
        see post-mutation state (e.g. a workspace added via the REST CRUD API
        is launchable without a restart).
        """
        if self._workspaces_store is None:
            raise ValueError(
                "workspace_name set but agent has no workspaces store",
            )
        workspace = self._workspaces_store.get(config.project_name or "")
        if workspace is None:
            raise KeyError(f"Workspace '{config.project_name}' not found")
        launcher, options = self._launcher_and_options(config)
        spec = await launcher.build(workspace, options, session_id=config.session_id)
        config.command = spec.argv
        config.cwd = spec.cwd
        config.env = spec.env
        if options.worktree:
            self._remember_worktree_base(workspace.name, options.base_branch)
            config.worktree_branch = await self._worktree_branch(workspace.path, spec.cwd)

    def _remember_worktree_base(self, workspace_name: str, base: str | None) -> None:
        if self._workspaces_store is None:
            return
        base = (base or "").strip() or None
        try:
            self._workspaces_store.set_last_worktree_base(workspace_name, base)
        except OSError:
            logger.warning("session_manager.remember_worktree_base_failed", exc_info=True)

    async def _worktree_branch(self, workspace_path: str, cwd: str | None) -> str | None:
        """The branch of the linked worktree a ``worktree`` request put the
        session in; ``None`` when it fell back to the workspace root."""
        if cwd is None or self._worktree_mgr is None:
            return None
        try:
            return await self._worktree_mgr.linked_worktree_branch(workspace_path, cwd)
        except Exception:
            logger.warning("session_manager.worktree_branch_failed", exc_info=True)
            return None

    async def _apply_adhoc_launch(self, config: SessionConfig) -> None:
        """Build an ad-hoc managed-CLI launch against ``config.cwd`` and overwrite command/cwd/env in place.

        Never touches ``WorkspacesStore`` — a custom-path session is not a
        workspace. Router/relay layers are expected to pre-validate that
        ``cwd`` is non-empty, absolute, exists, and is a directory; the
        ``ValueError`` raised here is defense-in-depth.
        """
        if config.cwd is None:
            raise ValueError("cwd is required for ad-hoc launch")
        launcher, options = self._launcher_and_options(config)
        target = AdHocLaunch(cwd=config.cwd)
        spec = await launcher.build(target, options, session_id=config.session_id)
        config.command = spec.argv
        config.cwd = spec.cwd
        config.env = spec.env

    async def _resolve_workspace_cwd(self, config: SessionConfig) -> None:
        """Resolve the workspace ``cwd`` (optionally a worktree) without invoking ``ClaudeLauncher``.

        Used by the Terminal mode path (and custom agent types): caller has
        set ``config.command`` to the login shell or the resolved custom
        command and we just need the PTY to spawn in the workspace's
        working directory — or, when ``config.worktree`` is set, in a freshly
        created git worktree of that workspace. Raises the same ``ValueError`` /
        ``KeyError`` shapes ``_apply_workspace_launch`` uses so router/relay
        error mapping stays unchanged.
        """
        if self._workspaces_store is None:
            raise ValueError(
                "workspace_name set but agent has no workspaces store",
            )
        workspace = self._workspaces_store.get(config.project_name or "")
        if workspace is None:
            raise KeyError(f"Workspace '{config.project_name}' not found")
        if config.worktree:
            config.cwd = await self._resolve_worktree_cwd(
                workspace.path, config.branch_name, config.base_branch,
            )
            self._remember_worktree_base(workspace.name, config.base_branch)
            config.worktree_branch = await self._worktree_branch(workspace.path, config.cwd)
        else:
            config.cwd = workspace.path

    async def _resolve_worktree_cwd(
        self,
        workspace_path: str,
        branch_name: str | None,
        base_branch: str | None = None,
    ) -> str:
        """Create a git worktree for a Terminal (SHELL) session and return its path.

        Mirrors ``ClaudeLauncher._resolve_cwd``'s Standard-mode guards: a stale
        client requesting a worktree for a non-git workspace is downgraded to the
        workspace root (logged), and a missing ``WorktreeManager`` is a server
        misconfiguration. ``WorktreeCreationError`` propagates for the
        router/relay to map to a clean HTTP 400.
        """
        if not safe_path_exists(Path(workspace_path) / ".git"):
            logger.warning(
                "worktree=true requested for non-git workspace %r; ignoring",
                workspace_path,
            )
            return workspace_path
        if self._worktree_mgr is None:
            raise RuntimeError(
                "worktree=true requested but no WorktreeManager is configured; "
                "this is a server misconfiguration"
            )
        from mobaide.linear.worktree import create_standard_worktree

        result = await create_standard_worktree(
            self._worktree_mgr,
            workspace_path,
            branch_name,
            fallback_prefix="terminal-session",
            base_branch=base_branch,
        )
        return check_cwd_exists(result.path)

    async def get_session(self, session_id: str) -> TerminalSession | ChatSession | None:
        """Look up a session by ID."""
        return self._sessions.get(session_id)

    def list_sessions(self) -> list[SessionInfo]:
        """Return lightweight DTOs for all sessions."""
        return [s.to_info() for s in self._sessions.values()]

    def _discard_launch_files(self, session: TerminalSession | ChatSession) -> None:
        """Remove a gone Junie session's hook config.

        Junie fires ``SessionEnd`` on ``/restart`` too, and the shim then
        relaunches it with the same ``--config-location``, so the file must
        live as long as the session, not end with that hook.
        """
        if self._junie_launcher is None:
            return
        kind = session.to_info().kind
        if (kind.value if isinstance(kind, SessionKind) else kind) == SessionKind.JUNIE.value:
            self._junie_launcher.discard_session_hooks(session.session_id)

    @staticmethod
    def _end_holder_of(session: TerminalSession | ChatSession) -> None:
        """A session that ended by itself is dropped with no ``stop()``. If a
        holder still has its CLI (the session failed in the agent, not in the
        CLI), end both: the row is gone, so the CLI must not run on unseen and
        come back at the next agent start."""
        if getattr(session, "is_held", False) is True:
            HOLDER_POOL.submit(session._backend.close)  # type: ignore[union-attr]

    @log_call(name="session_manager.stop_session", log_args=("session_id", "force"))
    async def stop_session(self, session_id: str, force: bool = False) -> None:
        """Stop and remove a session."""
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            raise KeyError(f"Session '{session_id}' not found")
        await session.stop(force=force)
        self._discard_launch_files(session)
        logger.info("session.removed", session_id=session_id)
        audit_event(
            "audit.session.terminated",
            target=session_id,
            outcome="ok",
            force=force,
            via="session_manager",
        )
        if self._on_session_removed is not None:
            try:
                result = self._on_session_removed(session_id)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("session_manager.on_removed_hook_failed")
        await self._publish_sessions_changed()

    async def stop_all(self, *, detach_held: bool = False) -> None:
        """Stop all sessions concurrently.

        With ``detach_held``, a session whose CLI runs in a holder process is
        let go instead: its CLI keeps running for the next agent process.
        """
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        if sessions:
            detached = {
                id(s) for s in sessions if detach_held and getattr(s, "is_held", False) is True
            }
            await asyncio.gather(
                *(
                    s.detach() if id(s) in detached else s.stop(force=True)  # type: ignore[union-attr]
                    for s in sessions
                ),
                return_exceptions=True,
            )
            logger.info(
                "All %d sessions stopped (%d left running in their holders)",
                len(sessions), len(detached),
            )

    async def adopt_held_sessions(self) -> frozenset[str]:
        """Take over the terminal sessions an earlier agent process left
        running in their holders. Returns their ids.

        Run it before anything can list or attach sessions: a client that
        asks first would get "gone" for a session that is alive. Each holder
        gets a bounded time to answer, so one that hangs cannot hold up the
        start. A live session is never ended to fit ``max_sessions``; new
        ones are refused until there is room.
        """
        if self._held is None:
            return frozenset()
        if not self._held.claim():
            # A second agent process on the same state folder and port (or a
            # holder folder that cannot be used): the sessions there are not
            # this process's to take.
            logger.warning("session.adoption_skipped", reason="holder_dir_not_claimed")
            return frozenset()
        loop = asyncio.get_running_loop()
        try:
            probes = await loop.run_in_executor(HOLDER_POOL, self._held.probe)
        except Exception:
            # The agent must start even when the holder folder is unreadable.
            logger.exception("session.adoption_failed")
            return frozenset()
        results = await asyncio.gather(
            *(self._adopt_one(probe) for probe in probes), return_exceptions=True
        )
        taken: list[TerminalSession] = []
        for probe, result in zip(probes, results):
            if isinstance(result, BaseException):
                logger.error(
                    "session.adopt_failed",
                    socket=probe.path.name,
                    error=repr(result),
                )
            elif result is not None:
                taken.append(result)
        # In creation order, as before the restart: the session list keeps
        # the order in which sessions are registered.
        taken.sort(key=lambda session: session.created_at)
        adopted: set[str] = set()
        for session in taken:
            if await self._register_adopted(session):
                adopted.add(session.session_id)
        if probes:
            logger.info(
                "session.adoption_done", found=len(probes), adopted=len(adopted),
            )
        return frozenset(adopted)

    async def _register_adopted(self, session: TerminalSession) -> bool:
        session_id = session.session_id
        async with self._lock:
            if session_id in self._sessions:
                await session.detach()
                logger.error(
                    "session.adopt_failed", session_id=session_id, error="duplicate id",
                )
                return False
            self._sessions[session_id] = session
        logger.info(
            "session.adopted",
            session_id=session_id,
            pid=session.pid,
            active=len(self._sessions),
            max_sessions=self._max_sessions,
        )
        audit_event(
            "audit.session.adopted",
            target=session_id,
            outcome="ok",
            via="session_manager",
        )
        await self._after_create(session)
        return True

    async def _adopt_one(self, probe: HolderProbe) -> TerminalSession | None:
        """Take the session of one holder over, not yet registered; ``None``
        when it is not taken."""
        assert self._held is not None
        held = self._held
        loop = asyncio.get_running_loop()
        hello = probe.hello
        if hello is None or probe.link is None:
            if probe.error == "stale":
                # Nothing listens: a file a killed holder left behind.
                await loop.run_in_executor(HOLDER_POOL, held.end, probe)
            else:
                logger.warning(
                    "session.adopt_skipped", reason="no_hello", socket=probe.path.name,
                )
            return None
        session_id = hello.session_id
        if hello.protocol not in SUPPORTED_PROTOCOLS:
            await loop.run_in_executor(HOLDER_POOL, held.end, probe)
            logger.warning(
                "session.adopt_refused",
                reason="holder_version",
                socket=probe.path.name,
                protocol=hello.protocol,
            )
            return None
        if not valid_session_id(session_id) or probe.path.name != session_id + SOCKET_SUFFIX:
            # The id names files (the hook settings): take it only when it
            # is the one the socket was made for.
            await loop.run_in_executor(HOLDER_POOL, held.end, probe)
            logger.warning(
                "session.adopt_refused",
                reason="session_id_mismatch",
                socket=probe.path.name,
            )
            return None
        if hello.namespace != held.runtime.namespace:
            probe.link.close()
            logger.warning(
                "session.adopt_skipped", reason="other_agent", session_id=session_id,
            )
            return None
        if hello.exit_status is not None:
            # The CLI ended while no agent ran: the session is gone, as it
            # would be had the agent seen the exit.
            await loop.run_in_executor(HOLDER_POOL, held.end, probe)
            held.discard_hooks(session_id)
            logger.info(
                "session.adopt_skipped",
                reason="child_ended",
                session_id=session_id,
                exit_status=hello.exit_status,
            )
            return None
        try:
            config, restored = _restore_session(hello.meta, session_id)
        except Exception as exc:  # whatever the stored data holds, the link must not leak
            await loop.run_in_executor(HOLDER_POOL, held.end, probe)
            held.discard_hooks(session_id)
            logger.warning(
                "session.adopt_refused",
                reason="bad_metadata",
                session_id=session_id,
                error=repr(exc),
            )
            return None
        session = TerminalSession(
            config,
            backend=held.adopted_backend(probe),
            attention_dedupe=self._attention_dedupe,
            hook_token=restored["hook_token"],
        )
        try:
            await session.adopt(
                created_at=restored["created_at"],
                title=restored["title"],
                attention=restored["attention"],
                exit_reason=restored["exit_reason"],
            )
        except Exception:
            # The CLI may be fine: leave it to the next start, or to the
            # holder's own time limit, rather than end a live session.
            probe.link.close()
            raise
        return session

    async def start_liveness_monitor(self, interval: float = 5.0) -> None:
        """Start a background task that checks session liveness periodically."""
        if self._liveness_task is not None and not self._liveness_task.done():
            return
        self._liveness_task = asyncio.create_task(
            self._liveness_loop(interval),
            name="session-liveness-monitor",
        )
        logger.info("Liveness monitor started (interval=%.1fs)", interval)

    async def _liveness_loop(self, interval: float) -> None:
        """Periodically check all sessions for crashed processes."""
        while True:
            await asyncio.sleep(interval)
            try:
                await self._check_liveness()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error("Liveness check failed", exc_info=True)

    async def _check_liveness(self) -> None:
        """Detect sessions whose underlying process has died unexpectedly."""
        dead_ids: list[str] = []
        # Snapshot under the lock: concurrent create_session/stop_session mutate
        # _sessions (under the same lock), so iterating the live dict here would
        # risk "dictionary changed size during iteration".
        async with self._lock:
            snapshot = list(self._sessions.items())
        for sid, session in snapshot:
            if session.state == SessionState.RUNNING and not session.is_alive():
                if getattr(getattr(session, "_config", None), "exits_when_done", False):
                    # The exit is the normal end of that command. Its reader
                    # ends the session once it has read the last output; a
                    # state change here would cut that short.
                    continue
                runtime_seconds = None
                try:
                    from datetime import UTC, datetime
                    runtime_seconds = (
                        datetime.now(UTC) - session.created_at
                    ).total_seconds()
                except Exception:
                    pass
                logger.warning(
                    "session.crashed",
                    session_id=sid,
                    pid=session.pid,
                    command=getattr(session, "_config", None)
                    and session._config.command,
                    runtime_seconds=runtime_seconds,
                )
                session._state = SessionState.CRASHED
                # Record a reason for the snapshot when the process died without
                # a Claude Code SessionEnd hook (real crash / kill). Never
                # overwrite a hook-supplied reason that may already be set.
                session._exit_reason = session._exit_reason or "process_exited"
                dead_ids.append(sid)

        # Clean up STOPPED/CRASHED sessions
        finished: list[str] = []
        async with self._lock:
            for sid in list(self._sessions):
                state = self._sessions[sid].state
                if state in (SessionState.STOPPED, SessionState.CRASHED):
                    gone = self._sessions.pop(sid)
                    self._discard_launch_files(gone)
                    self._end_holder_of(gone)
                    logger.info("Cleaned up dead session: %s", sid)
                    if state is SessionState.STOPPED:
                        finished.append(sid)
        # A session that ended on its own (``exits_when_done``) leaves like one
        # the user stopped: its row goes from every client's list.
        for sid in finished:
            if self._on_session_removed is not None:
                try:
                    result = self._on_session_removed(sid)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    logger.exception("session_manager.on_removed_hook_failed")
        if finished:
            await self._publish_sessions_changed()

    async def shutdown(self) -> None:
        """Stop the liveness monitor and all sessions."""
        if self._liveness_task is not None and not self._liveness_task.done():
            self._liveness_task.cancel()
            try:
                await self._liveness_task
            except asyncio.CancelledError:
                pass
            self._liveness_task = None
        await self.stop_all(detach_held=True)
        if self._held is not None:
            self._held.release()
        logger.info("SessionManager shut down")
