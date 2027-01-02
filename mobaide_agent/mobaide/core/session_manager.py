from __future__ import annotations

import asyncio
import functools
import os
import uuid
from collections.abc import Coroutine, Mapping
from dataclasses import replace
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
from .host_path import login_path_pending, login_path_settled, refresh_login_path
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
from .pty_io import PtyIoMode
from .session import TerminalSession
from .terminal_size import TerminalSizeMemory

if TYPE_CHECKING:
    from mobaide.acp.agents import ChatAgentSpec, ChatLaunchPlan
    from mobaide.acp.restore import ChatRecord, ChatRecordStore
    from mobaide.acp.session import ChatSession
    from mobaide.linear.worktree import WorktreeManager

logger = get_logger(__name__)

# How long the agent's start waits for the saved chats to enter the session
# list. A client that connects first closes the screen of a chat that is not listed.
RESTORE_WAIT_SECONDS = 10.0
# Restored chats whose agents start at the same time.
RESTORE_STARTS = 2
# After this long, a chat that still starts lets the next one begin.
RESTORE_SLOT_SECONDS = 60.0


class MaxSessionsError(RuntimeError):
    """Raised when the session limit has been reached."""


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
        on_session_released: Callable[[str], Awaitable[None] | None] | None = None,
        session_dto_factory: Callable[[SessionInfo], dict] | None = None,
        backend_factory: Callable[[], PtyBackend] = create_pty_backend,
        chat_agents: Mapping[str, ChatAgentSpec] | None = None,
        terminal_sizes: TerminalSizeMemory | None = None,
        pty_io_mode: PtyIoMode | None = None,
        chat_records: ChatRecordStore | None = None,
        continue_interrupted: Callable[[], bool] | None = None,
    ) -> None:
        self._sessions: dict[str, TerminalSession | ChatSession] = {}
        # Stops in progress: their sessions left ``_sessions`` already, but the
        # agent must not end before their processes do, and a Force stop can
        # still cut one short.
        self._stops: dict[str, tuple[TerminalSession | ChatSession, asyncio.Task[None]]] = {}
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
        # Runs instead of ``on_session_removed`` for a crashed session, which
        # leaves the registry without an announcement.
        self._on_session_released = on_session_released
        # Crashed sessions the last liveness pass kept listed.
        self._crashed_seen: set[str] = set()
        self._session_dto_factory = session_dto_factory or session_to_wire_dict
        # Per-session PTY backend constructor. Defaults to the real
        # platform backend; ``create_app`` swaps in ``FakePtyBackend`` when
        # ``MOBAIDE_ENV=test`` so a disposable agent spawns no real shells.
        self._backend_factory = backend_factory
        # How terminal sessions read and write their PTYs (``PTY_IO_MODE``);
        # ``None`` lets each session read the environment.
        self._pty_io_mode = pty_io_mode
        # Agents that can run a session in the chat UI (over ACP), by kind.
        self._chat_agents: Mapping[str, ChatAgentSpec] = chat_agents or {}
        # Shared by every session so a chat and a terminal showing one live
        # Codex thread raise one alert per event, not two.
        self._attention_dedupe = SharedTurnDedupe()
        # Fed by every terminal's client resizes; sizes the sessions the
        # agent starts with no client attached.
        self._terminal_sizes = terminal_sizes or TerminalSizeMemory(None)
        # The relay's kill switch for rich answers (``auth_ok.capabilities``).
        # Off, no chat session that starts or loads gets the card tool, and
        # ``capabilities.chat`` reports ``rich_answers: false``. An agent that
        # never hears from a relay keeps it on.
        self.rich_answers_allowed = True
        # Keeps the open chats for the next start of the agent.
        self._chat_records = chat_records
        # Whether a chat may send a continue after a restart cut its turn.
        self._continue_interrupted = continue_interrupted
        self._restore_gate = asyncio.Event()
        self._restore_slots = asyncio.Semaphore(RESTORE_STARTS)
        self._restore_tasks: set[asyncio.Task[None]] = set()

    @property
    def chat_agents(self) -> Mapping[str, ChatAgentSpec]:
        return self._chat_agents

    @property
    def terminal_sizes(self) -> TerminalSizeMemory:
        return self._terminal_sizes

    async def _publish_sessions_changed(self) -> None:
        self._chats_changed()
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
        # Checked before the launch step too: that step can create a worktree,
        # a branch and a hook settings file that a refusal would strand.
        self.check_session_limit()
        if managed:
            await refresh_login_path()
        try:
            if config.project_name is not None:
                if managed:
                    await self._apply_workspace_launch(config)
                else:
                    await self._resolve_workspace_cwd(config)
            elif managed:
                await self._apply_adhoc_launch(config)
            async with self._lock:
                self.check_session_limit()
                if config.session_id in self._sessions:
                    raise ValueError(
                        f"Session with id '{config.session_id}' already exists",
                    )
                session = TerminalSession(
                    config,
                    backend=self._backend_factory(),
                    attention_dedupe=self._attention_dedupe,
                    size_memory=self._terminal_sizes,
                    pty_io_mode=self._pty_io_mode,
                )
                await session.start()
                self._sessions[config.session_id] = session
                logger.info(
                    "session.created",
                    session_id=config.session_id,
                    active=len(self._sessions),
                    max_sessions=self._max_sessions,
                )
        except BaseException:
            # A live session with this id still owns the hook file.
            if config.session_id not in self._sessions:
                self._discard_unspawned_hooks(config)
            raise
        await self._after_create(session)
        return session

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
        from mobaide.acp.install import PROBE_POOL

        kind = config.kind.value if isinstance(config.kind, SessionKind) else config.kind
        spec = self._chat_agents.get(kind)
        if spec is None:
            raise ValueError(f"The chat view is not available for {kind} sessions")
        if config.chat_resume_id:
            existing = self.find_chat_session(kind, config.chat_resume_id)
            if existing is not None:
                return existing
        options = getattr(config, f"{kind}_options", None)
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
        await refresh_login_path()
        await asyncio.get_running_loop().run_in_executor(PROBE_POOL, spec.check_ready)
        plan = await spec.prepare(target, options)
        plan.rich_answers = config.rich_answers and spec.rich_answers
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
            session = self._new_chat(config, plan, spec, target)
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

    def _new_chat(
        self,
        config: SessionConfig,
        plan: ChatLaunchPlan,
        spec: ChatAgentSpec,
        target: object,
        restored: ChatRecord | None = None,
    ) -> ChatSession:
        from mobaide.acp.session import ChatSession

        return ChatSession(
            config,
            plan,
            agent_title=spec.display_name,
            load_session_id=config.chat_resume_id,
            attention_dedupe=self._attention_dedupe,
            fork_opener=functools.partial(self._open_chat_fork, config, target),
            records=self._chat_records if config.restorable else None,
            restored=restored,
            continue_allowed=self._continue_interrupted,
            cards_allowed=self._cards_allowed,
        )

    def _chats_changed(self) -> None:
        if self._chat_records is not None:
            self._chat_records.changed()

    def _saved_chats(self) -> list[ChatSession]:
        return [
            session  # type: ignore[misc]
            for session in self._sessions.values()
            if getattr(session, "is_chat", False) is True
            and session._config.restorable
            and session.state in (SessionState.STARTING, SessionState.RUNNING)
        ]

    def _open_chat_records(self) -> list[ChatRecord]:
        return [chat.to_record() for chat in self._saved_chats()]

    async def restore_chats(self) -> None:
        """Bring back the chats that were open when the agent last stopped.

        They enter the session list here, before any client can connect. Their
        agents start later (:meth:`start_restored_chats`), so an install or a
        slow agent never holds up the start of this one.
        """
        if self._chat_records is None:
            return
        records = await self._chat_records.open(self._open_chat_records)
        if not records:
            return
        # The chats that were at work come first.
        records.sort(key=lambda record: (record.cut is None, -record.created_at))
        opening = [
            self._run_restore(self._restore_chat(record), record.session_id) for record in records
        ]
        _, late = await asyncio.wait(opening, timeout=RESTORE_WAIT_SECONDS)
        if late:
            logger.warning("chat.restore_slow", chats=len(late))

    def start_restored_chats(self) -> None:
        self._restore_gate.set()

    def hold_chats(self) -> None:
        """The agent got a stop signal. Call it at once: a service stop signals
        the coding agents too, and they end their turns within milliseconds."""
        if self._chat_records is None:
            return
        for chat in self._saved_chats():
            chat.hold()

    async def save_chats(self) -> None:
        """The agent stops: open no more chats, start no more turns, and save
        what is open. Call it before anything else of the shutdown, which can
        take long enough for the PC to kill the agent before :meth:`shutdown`."""
        restores = list(self._restore_tasks)
        for restore in restores:
            restore.cancel()
        await asyncio.gather(*restores, return_exceptions=True)
        if self._chat_records is None:
            return
        self.hold_chats()
        await self._chat_records.flush()

    def _run_restore(self, work: Coroutine[Any, Any, None], session_id: str) -> asyncio.Task[None]:
        task = asyncio.create_task(work, name=f"chat-restore-{session_id}")
        self._restore_tasks.add(task)
        task.add_done_callback(self._restore_tasks.discard)
        return task

    async def _restore_chat(self, record: ChatRecord) -> None:
        assert self._chat_records is not None
        reason: str | None = "error"
        try:
            reason = await self._reopen_chat(record)
        except Exception:
            logger.exception("chat.restore_failed", session_id=record.session_id)
        self._chat_records.settle(record.session_id)
        if reason is not None:
            logger.warning(
                "chat.restore_skipped",
                reason=reason,
                session_id=record.session_id,
                kind=record.kind,
            )

    async def _reopen_chat(self, record: ChatRecord) -> str | None:
        """Register the saved chat, in the folder it ran in (its worktree,
        never a new one). Returns why it was skipped, or None."""
        from mobaide.acp.agents import ChatAgentUnavailableError, ConfigIntent
        from mobaide.acp.install import PROBE_POOL
        from mobaide.acp.restore import load_options

        spec = self._chat_agents.get(record.kind)
        if spec is None:
            return "agent_not_available"
        await refresh_login_path()
        loop = asyncio.get_running_loop()
        if not await loop.run_in_executor(PROBE_POOL, spec.available):
            return "agent_not_available"
        if not await loop.run_in_executor(PROBE_POOL, os.path.isdir, record.cwd):
            return "folder_gone"
        # A first turn that never ended well may be stored or not: opening it tells.
        maybe_stored = record.stored or record.running or bool(record.first_prompt)
        resume_id = record.acp_session_id if maybe_stored else None
        if resume_id is not None and not spec.supports_resume:
            return "agent_cannot_reopen"
        workspace = (
            self._workspaces_store.get(record.project_name)
            if self._workspaces_store is not None and record.project_name is not None
            else None
        )
        target = (
            replace(workspace, path=record.cwd)
            if workspace is not None
            else AdHocLaunch(cwd=record.cwd)
        )
        options = load_options(record.kind, record.options)

        async def prepare() -> ChatLaunchPlan:
            plan = await spec.prepare(target, options)
            plan.rich_answers = record.rich_answers and spec.rich_answers
            if record.chat_path_append:
                append_path_dir(plan.env, record.chat_path_append)
            return plan

        path_pending = login_path_pending()
        try:
            plan = await prepare()
        except ChatAgentUnavailableError:
            return "agent_not_available"
        plan.initial_config = [
            ConfigIntent(
                saved["value"],
                option_id=saved.get("option_id"),
                category=saved.get("category"),
                required=saved.get("required") is True,
            )
            for saved in record.config
        ]
        config = SessionConfig(
            session_id=record.session_id,
            command=plan.argv,
            cwd=plan.cwd,
            env=plan.env,
            project_name=record.project_name,
            kind=SessionKind(record.kind),
            kind_label=record.kind_label,
            worktree_branch=record.worktree_branch,
            worktree_workspace=record.worktree_workspace,
            attention_quiet_seconds=record.attention_quiet_seconds,
            ui="chat",
            chat_resume_id=resume_id,
            chat_path_append=record.chat_path_append,
            chat_title_prefix=record.title_prefix,
            rich_answers=record.rich_answers,
            restorable=True,
        )
        setattr(config, f"{record.kind}_options", options)
        async with self._lock:
            if record.session_id in self._sessions or (
                resume_id is not None
                and self.find_chat_session(record.kind, resume_id) is not None
            ):
                return "already_open"
            if len(self._sessions) >= self._max_sessions:
                return "session_limit"
            session = self._new_chat(config, plan, spec, target, restored=record)
            session.open_restored()
            self._sessions[record.session_id] = session
        await self._after_create(session)
        self._run_restore(
            self._start_restored(session, prepare if path_pending else None), record.session_id
        )
        return None

    async def _start_restored(
        self,
        session: ChatSession,
        prepare_again: Callable[[], Awaitable[ChatLaunchPlan]] | None,
    ) -> None:
        await self._restore_gate.wait()
        if prepare_again is not None:
            # Right after the PC started, the login shell can take longer than
            # the list may wait: the user's own tools were not on PATH yet.
            await login_path_settled()
            try:
                session.renew_plan(await prepare_again())
            except Exception:
                logger.warning(
                    "chat.restore_not_prepared_again", session_id=session.session_id, exc_info=True
                )
        async with self._restore_slots:
            await session.start_restored()
            await session.wait_settled(RESTORE_SLOT_SECONDS)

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
            rich_answers=source.rich_answers,
            restorable=True,
        )
        session = await self.create_session(fork)
        return self._session_dto_factory(session.to_info())

    def _cards_allowed(self) -> bool:
        return self.rich_answers_allowed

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
        if spec.hook_driven is not None:
            config.hook_driven = spec.hook_driven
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
        if spec.hook_driven is not None:
            config.hook_driven = spec.hook_driven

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

    def check_session_limit(self) -> None:
        """Raise ``MaxSessionsError`` when no more session can be created."""
        if len(self._sessions) >= self._max_sessions:
            raise MaxSessionsError(
                f"Maximum session limit ({self._max_sessions}) reached",
            )

    def _discard_unspawned_hooks(self, config: SessionConfig) -> None:
        """Remove the hook settings file of a launch that never spawned: its
        ``SessionEnd`` hook, which normally deletes the file, never fires."""
        if config.claude_options is not None and self._launcher is not None:
            self._launcher.discard_session_hooks(config.session_id)
        if config.junie_options is not None and self._junie_launcher is not None:
            self._junie_launcher.discard_session_hooks(config.session_id)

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

    @log_call(name="session_manager.stop_session", log_args=("session_id", "force"))
    async def stop_session(self, session_id: str, force: bool = False) -> None:
        """Stop and remove a session. With ``force``, also hurry a stop of it
        that is already running."""
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        self._chats_changed()
        if session is None:
            running = self._stops.get(session_id)
            if running is None or not force:
                raise KeyError(f"Session '{session_id}' not found")
            await running[0].stop(force=True)
            await asyncio.wait({running[1]})
            return
        stop = asyncio.create_task(session.stop(force=force), name=f"session-stop-{session_id}")
        self._stops[session_id] = (session, stop)
        stop.add_done_callback(lambda _stop: self._stops.pop(session_id, None))
        await stop
        self._discard_launch_files(session)
        logger.info("session.removed", session_id=session_id)
        audit_event(
            "audit.session.terminated",
            target=session_id,
            outcome="ok",
            force=force,
            via="session_manager",
        )
        await self._run_hook(self._on_session_removed, session_id)
        await self._publish_sessions_changed()

    @staticmethod
    async def _run_hook(
        hook: Callable[[str], Awaitable[None] | None] | None, session_id: str,
    ) -> None:
        if hook is None:
            return
        try:
            result = hook(session_id)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.exception("session_manager.hook_failed", session_id=session_id)

    async def stop_all(self) -> None:
        """Stop all sessions concurrently, for the end of the agent. Also
        waits for the stops that are already running."""
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        stops = [stop for _session, stop in self._stops.values()]
        if sessions or stops:
            await asyncio.gather(
                *(s.shutdown() for s in sessions),
                *stops,
                return_exceptions=True,
            )
            logger.info("All %d sessions stopped", len(sessions) + len(stops))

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
                session.mark_process_exited()

        # Clean up STOPPED/CRASHED sessions. A crashed one stays for the pass
        # after the one that first finds it crashed, whether this poller or
        # the reader at EOF saw the exit: its fanout publishes the crash and
        # the ``ended`` attention only while the session is still listed.
        seen, self._crashed_seen = self._crashed_seen, set()
        finished: list[str] = []
        crashed: list[TerminalSession | ChatSession] = []
        async with self._lock:
            for sid in list(self._sessions):
                session = self._sessions[sid]
                state = session.state
                if state is SessionState.CRASHED and sid not in seen:
                    self._crashed_seen.add(sid)
                    continue
                if state in (SessionState.STOPPED, SessionState.CRASHED):
                    self._discard_launch_files(self._sessions.pop(sid))
                    logger.info("Cleaned up dead session: %s", sid)
                    if state is SessionState.STOPPED:
                        finished.append(sid)
                    else:
                        crashed.append(session)
        # A crashed session leaves without an announcement, so the clients
        # keep its row to show how it ended. Its PTY and fanout go all the same.
        for session in crashed:
            if isinstance(session, TerminalSession):
                try:
                    await session.release()
                except Exception:
                    logger.exception(
                        "session_manager.release_failed", session_id=session.session_id,
                    )
            await self._run_hook(self._on_session_released, session.session_id)
        # A session that ended on its own (``exits_when_done``) leaves like one
        # the user stopped: its row goes from every client's list.
        for sid in finished:
            await self._run_hook(self._on_session_removed, sid)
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
        await self.save_chats()
        if self._chat_records is not None:
            await self._chat_records.freeze()
        await self.stop_all()
        if self._chat_records is not None:
            await self._chat_records.close()
        logger.info("SessionManager shut down")
