from __future__ import annotations

import enum
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from .shell import build_custom_argv

if TYPE_CHECKING:
    from .antigravity_launcher import AntigravityOptions  # noqa: F401
    from .claude_launcher import ClaudeOptions  # noqa: F401
    from .codex_launcher import CodexOptions  # noqa: F401
    from .opencode_launcher import OpenCodeOptions  # noqa: F401
    from .copilot_launcher import CopilotOptions  # noqa: F401
    from .cursor_launcher import CursorOptions  # noqa: F401
    from .junie_launcher import JunieOptions  # noqa: F401
    from .pi_launcher import PiOptions  # noqa: F401

# Wire pattern for custom AI agent type kinds. The 12-hex id comes from the
# computer's own list (or, for an agent without one, the account registry);
# the raw string is the wire kind (never a SessionKind member).
CUSTOM_KIND_PATTERN = re.compile(r"^custom_[0-9a-f]{12}$")


class CustomCommandUnresolvedError(ValueError):
    """A ``custom_<id>`` cli reached spawn resolution without a command:
    a malformed id, or an id that neither the computer's list nor the relay
    resolved."""


class SessionState(enum.Enum):
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    CRASHED = "crashed"


class SessionKind(enum.Enum):
    """Classifies what runs inside a session for UI/icon routing.

    ``CLAUDE`` — Claude CLI launched via ``ClaudeLauncher`` (create with
    ``claude_options``). ``CODEX`` — Codex CLI launched via ``CodexLauncher``
    (create with ``cli="codex"`` / ``codex_options``). ``ANTIGRAVITY`` —
    Antigravity CLI (``agy``) launched via ``AntigravityLauncher`` (create with
    ``cli="antigravity"`` / ``antigravity_options``). ``OPENCODE`` — OpenCode
    CLI launched via ``OpenCodeLauncher`` (create with ``cli="opencode"`` /
    ``opencode_options``). ``COPILOT`` — GitHub Copilot CLI launched via
    ``CopilotLauncher`` (create with ``cli="copilot"`` /
    ``copilot_options``). ``CURSOR`` — Cursor CLI launched via
    ``CursorLauncher`` (create with ``cli="cursor"`` / ``cursor_options``).
    ``JUNIE`` — Junie CLI launched via ``JunieLauncher`` (create with
    ``cli="junie"`` / ``junie_options``).
    ``PI`` — Pi coding agent launched via ``PiLauncher``
    (create with ``cli="pi"`` / ``pi_options``). ``AUTO_SCAN`` —
    sub-sessions spawned by the Linear scanner; argv/cwd/env pre-built by the
    scanner. ``SHELL`` — the user's login shell anchored to a workspace's cwd;
    bypasses the managed-CLI launchers entirely.

    Account-scoped custom AI agent types are NOT members: their wire kind is
    the raw string ``custom_<12hex>`` (``CUSTOM_KIND_PATTERN``), carried
    through ``SessionConfig.kind`` / ``SessionInfo.kind`` as ``str`` and
    emitted verbatim by ``session_to_wire_dict``. They behave like ``SHELL``
    sessions running a relay-resolved stored command.
    """

    CLAUDE = "claude"
    CODEX = "codex"
    ANTIGRAVITY = "antigravity"
    OPENCODE = "opencode"
    COPILOT = "copilot"
    CURSOR = "cursor"
    JUNIE = "junie"
    PI = "pi"
    AUTO_SCAN = "auto_scan"
    SHELL = "shell"


@dataclass
class SessionConfig:
    session_id: str
    command: list[str]
    cwd: str | None = None
    # Kept out of repr: create_session logs the config, and the launch env
    # carries the user's secrets and the per-session hook token.
    env: dict[str, str] | None = field(default=None, repr=False)
    rows: int = 24
    cols: int = 80
    scrollback_size: int = 10_000
    # Sliding-window cap (bytes) on the raw PTY ring buffer replayed to
    # clients on WS (re)connect. The default ~4 MB covers tens of minutes
    # of dense Ink/React TUI output; tests override this with a small cap
    # to exercise the overflow path without producing megabytes of bytes.
    ring_buffer_bytes: int = 4 * 1024 * 1024
    # When set, ``SessionManager`` resolves the workspace and uses
    # ``ClaudeLauncher`` to build argv/cwd/env, overwriting the raw
    # fields above before the PTY is spawned.
    project_name: str | None = None
    claude_options: ClaudeOptions | None = None
    # Set when the session runs the Codex CLI. Mutually exclusive with
    # ``claude_options`` (the entry layers normalise via ``resolve_spawn_args``);
    # ``SessionManager`` dispatches to ``CodexLauncher`` when this is set.
    codex_options: CodexOptions | None = None
    # Set when the session runs the Antigravity CLI. Mutually exclusive with the
    # other options blocks; ``SessionManager`` dispatches to ``AntigravityLauncher``.
    antigravity_options: AntigravityOptions | None = None
    # Set when the session runs the OpenCode CLI. Mutually exclusive with the
    # other options blocks; ``SessionManager`` dispatches to ``OpenCodeLauncher``.
    opencode_options: OpenCodeOptions | None = None
    # Set when the session runs the GitHub Copilot CLI. Mutually exclusive with
    # the other options blocks; ``SessionManager`` dispatches to ``CopilotLauncher``.
    copilot_options: CopilotOptions | None = None
    # Set when the session runs the Cursor CLI. Mutually exclusive with
    # the other options blocks; ``SessionManager`` dispatches to ``CursorLauncher``.
    cursor_options: CursorOptions | None = None
    # Set when the session runs the Junie CLI. Mutually exclusive with
    # the other options blocks; ``SessionManager`` dispatches to ``JunieLauncher``.
    junie_options: JunieOptions | None = None
    # Set when the session runs the Pi coding agent. Mutually exclusive with
    # the other options blocks; ``SessionManager`` dispatches to ``PiLauncher``.
    pi_options: PiOptions | None = None
    # A SessionKind member, or the raw ``custom_<12hex>`` wire string for
    # account-scoped custom agent types.
    kind: SessionKind | str = SessionKind.CLAUDE
    # Snapshot of the custom agent type's display name taken at session
    # creation (relay-injected ``resolved_name``), so session lists render
    # correctly even after the type is renamed or deleted. None for
    # built-in kinds.
    kind_label: str | None = None
    # Terminal-mode worktree request. Consumed only on the SHELL+workspace path
    # (``SessionManager._resolve_workspace_cwd``); kept separate from
    # ``claude_options`` so a Terminal session can create a worktree while
    # staying ``SessionKind.SHELL`` (Claude sessions use claude_options.worktree).
    worktree: bool = False
    branch_name: str | None = None
    base_branch: str | None = None
    # Set by ``SessionManager`` when it ran the session in a worktree it made
    # (or reused) for a ``worktree`` request: the branch checked out there.
    # Auto Scan sets it for the issue worktree it made.
    worktree_branch: str | None = None
    # The workspace that owns the worktree when ``project_name`` is not set
    # (Auto Scan sessions launch without one). Clients group the session
    # under it.
    worktree_workspace: str | None = None
    # Seconds after spawn before flagging a near-silent session (< STARTUP_STALL_MIN_BYTES)
    # as stalled, almost always an invisible macOS file-access (TCC) modal. ``None``
    # picks the default (macOS only, except ``session.STALL_EXEMPT_KINDS``); ``0``
    # disables it.
    startup_stall_seconds: float | None = None
    # Debounce before a finished turn (``Stop`` hook or OSC 7501 ``done``/``error``)
    # becomes an attention. ``None`` takes each gate's default; ``0`` alerts
    # without waiting.
    attention_quiet_seconds: float | None = None
    # The command is meant to run to its end (a sign-in, not an agent): its
    # own exit is a normal stop, not a crash.
    exits_when_done: bool = False
    # Set from the launch, never from a client: whether this session's
    # attention comes from CLI hooks (True) or OSC 7501 reports (False).
    # ``None`` decides by kind (``session.HOOK_DRIVEN_KINDS``).
    hook_driven: bool | None = None
    # ``"chat"`` runs the agent over ACP (``mobaide.acp``) and renders the
    # structured chat UI; ``"terminal"`` is the classic PTY session.
    ui: str = "terminal"
    # Chat sessions only: an earlier session the agent stored (for example
    # one started by running the CLI in a terminal) to open instead of a new
    # one. The value is the agent's own session id from ``session/list``.
    chat_resume_id: str | None = None
    # Chat sessions only, set in the agent (never from a client): the workspace
    # to launch against instead of the stored one (Auto Scan moves its path to
    # the issue's worktree), and whether the folder is trusted without asking.
    chat_launch_target: object | None = None
    trust_folder: bool = False
    # Chat sessions only, set in the agent: a folder to add at the end of the
    # agent's PATH (Auto Scan's ``gh``).
    chat_path_append: str | None = None
    # Chat sessions only, set in the agent for a fork (``chat_resume_id``):
    # the config values of the chat it was forked from, in place of the
    # launch choices (a list of ``ConfigIntent``), and the fingerprint of the
    # answer its replay must end with.
    chat_initial_config: list[Any] | None = None
    chat_fork_answer: str | None = None
    # Chat sessions only: the chat opens again after a restart of this agent
    # (``acp.restore``). Set where a user makes a chat. Auto Scan leaves it off:
    # it follows its own sessions across a restart.
    restorable: bool = False
    # Put before the chat's title (a fork's "Fork: "), so it reads apart from its
    # source: at the start, as lists cut long titles at the end.
    chat_title_prefix: str | None = None
    # Chat sessions only, the user's choice at create time: lend the agent the
    # ``show_card`` tool (``ChatLaunchPlan.rich_answers``). Ignored for an
    # agent kind without support. Auto Scan never sets it.
    rich_answers: bool = False


@dataclass
class SessionInfo:
    session_id: str
    state: SessionState
    created_at: datetime
    pid: int | None
    command: list[str]
    cwd: str | None
    title: str | None = None
    project_name: str | None = None
    # A SessionKind member, or the raw ``custom_<12hex>`` wire string.
    kind: SessionKind | str = SessionKind.CLAUDE
    # Custom-type display-name snapshot from creation time; None for
    # built-in kinds. See ``SessionConfig.kind_label``.
    kind_label: str | None = None
    # Attention state: ``awaiting_permission`` | ``awaiting_os_permission`` |
    # ``turn_finished`` | ``turn_failed`` | ``ended`` | ``None``.
    # ``awaiting_os_permission`` is the agent's own startup-stall heuristic (a
    # child silent because of an invisible macOS TCC modal); the rest come from
    # hooks, OSC 7501 reports or the chat. Stamped on the wire DTO so a client
    # that missed the one-shot ``session.attention`` still resyncs.
    # ``exit_reason`` is the end cause (``SessionEnd`` reason or ``process_exited``).
    attention: str | None = None
    # Chat sessions: the one open request a notification can answer while
    # ``attention`` is ``awaiting_permission``, as
    # ``{id, title, tool_kind, choices}``; None otherwise. See
    # ``ChatSession._attention_request``.
    attention_request: dict[str, Any] | None = None
    exit_reason: str | None = None
    # ``"terminal"`` (PTY) or ``"chat"`` (ACP); clients pick the screen by it.
    ui: str = "terminal"
    # What the agent is doing: ``working`` (mid-turn, or a background agent
    # runs) | ``waiting`` (parked on a background shell, monitor or scheduled
    # wakeup; Claude Code terminal sessions only) | ``idle`` | ``None``. Unlike
    # ``attention`` (a one-shot alert the user clears by answering) this is
    # always current, so a list can show which sessions are still busy. Only a
    # running session with a source for it reports a value: Claude Code hooks
    # (terminal) and the turn state (chat). ``None`` means unknown.
    activity: str | None = None
    # The local branch of the linked worktree the agent made for this session
    # (see ``SessionConfig.worktree_branch``); ``None`` otherwise. Clients offer
    # to remove the worktree and this branch when the session stops.
    worktree_branch: str | None = None
    # See ``SessionConfig.worktree_workspace``. Clients group a session that
    # names no ``project_name`` under this workspace, because its worktree
    # folder lies outside the workspace folder.
    worktree_workspace: str | None = None
    # Whether an automatic update waits for this session. Agent-side only,
    # never on the wire. False for a chat that comes back after the restart
    # as it is now.
    blocks_update: bool = True


@dataclass
class SessionEvent:
    # "output", "chat", "started", "stopped", "error", "title", "attention",
    # "activity" (``SessionInfo.activity`` changed; refreshes the session row),
    # "requests" (``SessionInfo.attention_request`` changed to none; refreshes the row)
    event_type: str
    session_id: str
    # Output events carry raw PTY bytes and chat events one encoded chat
    # frame payload; other event types leave this None.
    data: bytes | None = None
    timestamp: float = field(default_factory=time.time)
    # For ``attention`` events: the trigger reason (``awaiting_permission`` |
    # ``awaiting_os_permission`` | ``turn_finished`` | ``turn_failed`` |
    # ``ended``). ``None`` marks a *clear* (user responded), which refreshes the
    # snapshot but is not a notification trigger.
    attention: str | None = None
    # For ``output`` events whose bytes went into the replay ring unchanged:
    # their number in the session. A replay taken when the session's
    # ``output_seq`` was N already holds every such event up to N.
    seq: int | None = None


def _resolve_session_kind(
    cli: str | None,
    claude_options: "ClaudeOptions | None",
    codex_options: "CodexOptions | None",
    antigravity_options: "AntigravityOptions | None",
    opencode_options: "OpenCodeOptions | None" = None,
    copilot_options: "CopilotOptions | None" = None,
    cursor_options: "CursorOptions | None" = None,
    junie_options: "JunieOptions | None" = None,
    pi_options: "PiOptions | None" = None,
) -> SessionKind:
    """Pick the managed CLI from an explicit ``cli`` plus options presence.

    Explicit ``cli`` wins; otherwise the kind is inferred from whichever options
    object the client sent (back-compat: a legacy ``claude_options``-only payload
    with no ``cli`` still resolves to ``CLAUDE``). Anything else is ``SHELL``.
    """
    if cli == SessionKind.OPENCODE.value or (cli is None and opencode_options is not None):
        return SessionKind.OPENCODE
    if cli == SessionKind.COPILOT.value or (cli is None and copilot_options is not None):
        return SessionKind.COPILOT
    if cli == SessionKind.CURSOR.value or (cli is None and cursor_options is not None):
        return SessionKind.CURSOR
    if cli == SessionKind.JUNIE.value or (cli is None and junie_options is not None):
        return SessionKind.JUNIE
    if cli == SessionKind.PI.value or (cli is None and pi_options is not None):
        return SessionKind.PI
    if cli == SessionKind.ANTIGRAVITY.value or (
        cli is None and antigravity_options is not None
    ):
        return SessionKind.ANTIGRAVITY
    if cli == SessionKind.CODEX.value or (cli is None and codex_options is not None):
        return SessionKind.CODEX
    if cli == SessionKind.CLAUDE.value or (cli is None and claude_options is not None):
        return SessionKind.CLAUDE
    return SessionKind.SHELL


def resolve_spawn_args(
    cli: str | None,
    claude_options: "ClaudeOptions | None",
    codex_options: "CodexOptions | None",
    antigravity_options: "AntigravityOptions | None",
    command_hint: list[str] | None,
    env_hint: dict[str, str] | None,
    default_shell: list[str],
    resolved_command: str | None = None,
    *,
    opencode_options: "OpenCodeOptions | None" = None,
    copilot_options: "CopilotOptions | None" = None,
    cursor_options: "CursorOptions | None" = None,
    junie_options: "JunieOptions | None" = None,
    pi_options: "PiOptions | None" = None,
) -> tuple[
    SessionKind | str,
    list[str],
    dict[str, str] | None,
    "ClaudeOptions | None",
    "CodexOptions | None",
    "AntigravityOptions | None",
    "OpenCodeOptions | None",
    "CopilotOptions | None",
    "CursorOptions | None",
    "JunieOptions | None",
    "PiOptions | None",
]:
    """Resolve ``(kind, command, env, claude_options, codex_options,
    antigravity_options, opencode_options, copilot_options, cursor_options,
    junie_options, pi_options)``.

    The single source of truth for the Terminal-mode security guard: for a
    non-managed (shell) request the spawn always uses ``default_shell`` with a
    clean env, regardless of any client-supplied ``command``/``env`` hints. This
    prevents an authenticated client from piggybacking arbitrary argv into a
    workspace's cwd via the Terminal path. Managed
    (Claude/Codex/Antigravity/OpenCode/Copilot/Cursor/Junie/Pi) requests honour
    the hints
    (overwritten later by the launcher inside ``SessionManager``).

    Custom agent types (``cli`` matching ``CUSTOM_KIND_PATTERN``) keep the
    same guard posture: the client hints are discarded and the spawn argv is
    built exclusively from ``resolved_command``. The caller resolves it: the
    computer's own list first, then (plaintext relay paths in compatible mode
    only) the command the relay added. A custom ``cli`` without
    ``resolved_command`` raises ``CustomCommandUnresolvedError`` — never a
    silent bare-shell downgrade.

    Also normalises the options so exactly the chosen CLI's object is set —
    defaulted when the client gave an explicit ``cli`` but omitted the options
    block — and the others are cleared, keeping ``kind`` / options / launcher
    choice consistent for ``SessionManager`` dispatch.
    """
    if cli is not None and cli.startswith("custom_"):
        if CUSTOM_KIND_PATTERN.fullmatch(cli) is None:
            raise CustomCommandUnresolvedError(
                f"Invalid custom agent type kind: {cli!r}"
            )
        if resolved_command is None:
            raise CustomCommandUnresolvedError("Custom agent type not found")
        return _spawn_args(cli, build_custom_argv(resolved_command), None)
    kind = _resolve_session_kind(
        cli,
        claude_options,
        codex_options,
        antigravity_options,
        opencode_options,
        copilot_options,
        cursor_options,
        junie_options,
        pi_options,
    )
    command = command_hint or default_shell
    if kind is SessionKind.OPENCODE:
        from .opencode_launcher import OpenCodeOptions

        return _spawn_args(kind, command, env_hint, opencode=opencode_options or OpenCodeOptions())
    if kind is SessionKind.COPILOT:
        from .copilot_launcher import CopilotOptions

        return _spawn_args(kind, command, env_hint, copilot=copilot_options or CopilotOptions())
    if kind is SessionKind.CURSOR:
        from .cursor_launcher import CursorOptions

        return _spawn_args(kind, command, env_hint, cursor=cursor_options or CursorOptions())
    if kind is SessionKind.JUNIE:
        from .junie_launcher import JunieOptions

        return _spawn_args(kind, command, env_hint, junie=junie_options or JunieOptions())
    if kind is SessionKind.PI:
        from .pi_launcher import PiOptions

        return _spawn_args(kind, command, env_hint, pi=pi_options or PiOptions())
    if kind is SessionKind.ANTIGRAVITY:
        from .antigravity_launcher import AntigravityOptions

        return _spawn_args(
            kind, command, env_hint, antigravity=antigravity_options or AntigravityOptions()
        )
    if kind is SessionKind.CODEX:
        from .codex_launcher import CodexOptions

        return _spawn_args(kind, command, env_hint, codex=codex_options or CodexOptions())
    if kind is SessionKind.CLAUDE:
        from .claude_launcher import ClaudeOptions

        return _spawn_args(kind, command, env_hint, claude=claude_options or ClaudeOptions())
    return _spawn_args(SessionKind.SHELL, default_shell, None)


# The options slots of a ``resolve_spawn_args`` result, in tuple order.
_OPTION_SLOTS = ("claude", "codex", "antigravity", "opencode", "copilot", "cursor", "junie", "pi")


def _spawn_args(
    kind: SessionKind | str,
    command: list[str],
    env: dict[str, str] | None,
    **options: Any,
) -> tuple[Any, ...]:
    return (kind, command, env, *(options.get(slot) for slot in _OPTION_SLOTS))


def session_to_wire_dict(info: SessionInfo) -> dict[str, Any]:
    """Canonical wire shape for a single session, shared by every producer.

    Every websocket envelope that contains a session object (``sessions.changed``,
    ``session.updated``, the ``/ws/sessions`` snapshot, the ``/sessions`` REST
    list, the SessionManager publish path) MUST build the dict through this
    helper. Adding or renaming a field here updates every producer in one
    place, preventing the drift that previously hid behind five duplicated
    literal dict-comprehensions.
    """
    kind = info.kind
    return {
        "session_id": info.session_id,
        "state": info.state.value,
        "created_at": info.created_at.isoformat(),
        "pid": info.pid,
        "command": info.command,
        "cwd": info.cwd,
        "title": info.title,
        "project_name": info.project_name,
        "kind": kind.value if isinstance(kind, SessionKind) else kind,
        "kind_label": info.kind_label,
        "attention": info.attention,
        "attention_request": info.attention_request,
        "exit_reason": info.exit_reason,
        "ui": info.ui,
        "activity": info.activity,
        "worktree_branch": info.worktree_branch,
        "worktree_workspace": info.worktree_workspace,
    }
