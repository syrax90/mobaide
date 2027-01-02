"""A chat session: one ACP agent process driving one ACP session.

``ChatSession`` duck-types :class:`mobaide.core.session.TerminalSession` for
the parts the session manager, the event fan-out and the relay use
(``state``, ``event_queue``, ``to_info``, ``stop`` …), so chat sessions share
the sessions list, attention notifications and the per-session WebSocket
with terminal sessions. Its traffic on that socket is JSON: commands in
``'c'`` frames, timeline events in ``'a'`` frames (see PROTOCOL.md).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import collections
import functools
import itertools
import logging
import math
import mimetypes
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

import orjson

from mobaide import __version__
from mobaide.core.attention_dedupe import SharedTurnDedupe, real_cwd
from mobaide.core.attention_gate import AttentionGate, HookKind, is_subagent_call
from mobaide.core.hook_settings import chat_hook_settings
from mobaide.core.interrupt_watch import INTERRUPT_MARKER
from mobaide.core.models import (
    SessionConfig,
    SessionEvent,
    SessionInfo,
    SessionKind,
    SessionState,
)

from . import cursor_ext as cx
from . import fork as fk
from . import normalize as nz
from . import restore as rs
from . import subagents as sa
from . import wake as wk
from .agents import ChatAgentUnavailableError, ChatLaunchPlan, ConfigIntent
from .authenticate import (
    advertised_methods,
    authenticate,
    env_with_key,
    key_auth_for,
    open_with_key,
    wants_key_in_env,
)
from .cards import calls as card_calls
from .cards import lend as card_lend
from .cards.forms import CardCall
from .install import INSTALL_POOL, PROBE_POOL, AdapterInstallError
from .presence import PresenceHold
from .rpc import (
    CANCEL_REQUEST_METHOD,
    ERR_AUTH_REQUIRED,
    ERR_INVALID_PARAMS,
    ERR_METHOD_NOT_FOUND,
    ERR_QUOTA_EXCEEDED,
    AcpConnection,
    AcpProcessError,
    AcpRpcError,
)
from .signin import SignInError, SignInFlow
from .timeline import ChatTimeline

logger = logging.getLogger(__name__)

# Opens a forked conversation as a new chat session: (ACP session id of the
# fork, fingerprint of the answer it should end with, config to apply) → the
# new session's row, as ``sessions.changed`` sends it.
ForkOpener = Callable[[str, str | None, list[ConfigIntent]], Awaitable[dict[str, Any]]]

EVENT_QUEUE_MAXSIZE = 256
INITIALIZE_TIMEOUT = 120.0
SETUP_TIMEOUT = 180.0
CONFIG_TIMEOUT = 20.0
TITLE_LOOKUP_TIMEOUT = 20.0
CLOSE_TIMEOUT = 2.0
PROMPT_TEXT_MAX = 100_000
IMAGES_MAX = 4
IMAGE_B64_MAX = 1_500_000
# One 'c' frame must stay under the relay's 4 MiB frame limit.
IMAGES_B64_TOTAL_MAX = 3_500_000
IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
# Files a prompt mentions with ``@``: each one goes to the agent as a
# ``resource_link`` next to the text, which keeps the ``@path`` too.
MENTIONS_MAX = 10
MENTION_PATH_MAX = 4096
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_LINK_MIMES = frozenset({"application/pdf", "application/json"})
QUEUE_MAX = 10
CANCEL_GRACE = 15.0
# How long closing a session on a shared host waits for its own turn to stop.
SHARED_CANCEL_WAIT = 3.0
STEER_TIMEOUT = 30.0
STEER_METHOD = "_session/steering"
# claude-agent-acp pushes the login it found; ``kind: "none"`` = signed out.
AUTH_STATUS_METHOD = "_auth/status_update"
# ACP "Quotas and limits" RFD (draft), for an agent that advertises ``quota``:
# the account's usage limits, for the whole connection.
QUOTA_STATUS_METHOD = "quota/status"
QUOTA_STATUS_UPDATE_METHOD = "quota/status_update"
QUOTA_STATUS_TIMEOUT = 10.0
LOGIN_COMMAND = "login"
# Agents have no ``/clear`` over ACP (claude-agent-acp hides it): unless the
# agent lists its own, the chat starts a new conversation for it.
CLEAR_COMMAND = "clear"
# Command output of a running tool is re-rendered at most this often.
CONSOLE_RENDER_INTERVAL = 0.3
CONSOLE_TOOLS_MAX = 64
# Copilot follows a file tool with a message that only names the file again.
TOOL_PATH_NOTE = "Info: "
ACP_PROTOCOL_VERSION = 1
# A usage limit whose reset time the agent sent: a continue waits first in the
# queue and goes out this long after the reset.
LIMIT_WAIT_MARGIN = 60.0
# Only a reset at most this far away is waited for (the five-hour window);
# a weekly limit only shows its reset time.
LIMIT_WAIT_MAX = 6 * 3600.0
# The wall clock is read this often: the monotonic clock behind
# asyncio.sleep stops while the PC sleeps on macOS.
LIMIT_WAIT_TICK = 30.0
# Automatic continues in a row without a prompt from the user (Claude Code's
# own terminal rule).
AUTO_CONTINUE_MAX = 3
AUTO_CONTINUE_PROMPT = "Continue from where you stopped. The usage limit has reset."
# After a restart of the PC agent cut a turn, or the work a turn left behind.
RESTART_CONTINUE_PROMPT = (
    "Continue from where you stopped. The PC agent restarted during your last turn."
)
BACKGROUND_CONTINUE_PROMPT = (
    "Continue from where you stopped. The PC agent restarted and your background work stopped."
)
RESTARTS_ERROR = (
    "Mobaide stopped reopening this chat because the PC agent restarted several times. "
    "Tap Restart to open it."
)
# A service stop or a PC shutdown ends the agent's process a moment before
# Mobaide itself: for this long, what is saved is the chat before that exit.
EXIT_RECORD_SECONDS = 10.0
# The state keys behind the saved record (see :meth:`ChatSession.to_record`).
_SAVED_STATE = frozenset(
    {
        "status", "config", "queue", "limit_wait", "acp_session_id", "title", "requests",
        "cancelling", "background",
    }
)
# Timeline status → the session row's ``activity``; the other statuses
# (``starting``, ``loading``, ``error``, ``stopped``) are no turn at all.
_ACTIVITY_BY_STATUS = {"running": "working", "ready": "idle"}
# The hooks a chat session reads (see ``hook_settings.chat_hook_settings``).
_TURN_HOOKS = frozenset(
    {HookKind.PROMPT_SUBMIT, HookKind.TOOL, HookKind.STOP, HookKind.STOP_FAILURE}
)
# Quiet time after a ``Stop`` hook with nothing in flight before the session
# reads idle and alerts. It absorbs a task notification that is already on its
# way, which would start the next turn a moment later. Shorter than a terminal
# session's window: the chat row shows "working" until it ends.
CHAT_ATTENTION_QUIET_SECONDS = 2.0
# An agent with no hooks (see ``ChatLaunchPlan.wakes_after_turn``): a turn it
# started by itself ends after this long with no content update. Long, as a
# woken model can think quietly for a while: a late alert beats a missed one.
WAKE_QUIET_SECONDS = 20.0
# Content updates this soon after a prompt's answer still belong to that turn.
WAKE_GRACE_SECONDS = 1.0
# A self turn with no content update for this long ends even while one of its
# tools still runs (a dev server, a watcher) or Copilot sent no end: it must
# not hold the queue for good.
WAKE_MAX_SILENT_SECONDS = 600.0
# A model-retry wait (``retry`` state) with no word from the agent clears
# this long after its retry time: OpenCode keeps it after an interrupt.
RETRY_STALE_SECONDS = 60.0
# Longest retry wait the timers trust (OpenCode caps a provider's
# ``retry-after`` at 15 minutes).
RETRY_HOLD_MAX_SECONDS = 1800.0

CLIENT_CAPABILITIES: dict[str, Any] = {
    "session": {
        "notices": {},
        "compaction": {},
        "configOptions": {"boolean": {}},
        "promptSuggestions": {},
    },
    "elicitation": {"form": {}},
}

FORK_BUSY = "Wait for the turn to end, or stop it, then fork the chat."

STOP_REASON_TEXT = {
    "cancelled": "Stopped",
    "max_tokens": "Stopped: the response reached the token limit",
    "max_turn_requests": "Stopped: the turn reached its request limit",
    "refusal": "The agent refused to continue",
}


@dataclass
class _PendingRequest:
    key: str
    kind: str
    future: asyncio.Future[Any]
    public: dict[str, Any]
    tool_call_id: str | None = None
    fields: list[dict[str, Any]] = field(default_factory=list)
    # The child session that asked (see :mod:`.subagents`).
    subagent_id: str | None = None
    # A plain tool permission a notification can answer: the option id for
    # each of ``nz.QUICK_CHOICES`` (see ``nz.quick_choices``). None otherwise.
    quick: dict[str, str] | None = None


@dataclass(frozen=True)
class _Mention:
    # Relative to the session folder, ``/`` separators, no trailing one.
    path: str
    # Under the session folder as the agent was given it (not resolved), so
    # an agent that checks the project root sees its own prefix.
    abs_path: str
    is_dir: bool


@dataclass
class _QueuedPrompt:
    key: str
    text: str
    images: list[dict[str, str]]
    # A steer request for it is in flight: the queue must not send it too.
    steering: bool = False
    # The agent mode to switch to before the message is sent.
    mode: str | None = None
    # Wall-clock time before which the queue must not send it: an automatic
    # continue that waits for a usage limit to reset. It holds the whole queue.
    not_before: float | None = None
    # Mobaide sent it, not the user: it does not reset the automatic-continue count.
    auto: bool = False
    mentions: Sequence[_Mention] = ()


@dataclass
class _Console:
    """Command output of one tool call (``_meta.terminal_output*``)."""

    output: str = ""
    exit_code: int | None = None
    part: dict[str, Any] | None = None
    render: asyncio.TimerHandle | None = None
    # The final render ran and ``output`` was released.
    final: bool = False


class ChatCommandError(Exception):
    """A client command that cannot be applied; the text goes to the client."""


class RequestGoneError(ChatCommandError):
    """The request is not pending: answered, cancelled, or never sent."""


class ChatSession:
    is_chat = True

    def __init__(
        self,
        config: SessionConfig,
        plan: ChatLaunchPlan,
        *,
        agent_title: str,
        load_session_id: str | None = None,
        attention_dedupe: SharedTurnDedupe | None = None,
        fork_opener: ForkOpener | None = None,
        cards_allowed: Callable[[], bool] | None = None,
        records: rs.ChatRecordStore | None = None,
        restored: rs.ChatRecord | None = None,
        continue_allowed: Callable[[], bool] | None = None,
    ) -> None:
        """``records``: keeps this chat for the next start of the agent.
        ``restored``: the chat as an earlier agent process saved it; it then
        starts with ``open_restored`` and ``start_restored``, not ``start``.
        ``continue_allowed``: whether an interrupted turn may go on by itself."""
        self._config = config
        self._plan = plan
        # Read at each start: the relay's kill switch can stop the lending of
        # the card tool (``ChatLaunchPlan.rich_answers``) to a session that
        # starts, restarts or loads from then on.
        self._cards_allowed = cards_allowed or (lambda: True)
        # The name of the card server lent to the agent's current process, or None.
        self._card_server: str | None = None
        # Whether ``mcpServers`` names it (``CardStart.named``).
        self._card_server_named = True
        self._records = records
        self._continue_allowed = continue_allowed
        self._attention_dedupe = attention_dedupe
        self._real_cwd: str | None = None
        self._agent_title = agent_title
        self._load_session_id = load_session_id
        self._state = SessionState.STARTING
        self._created_at = datetime.now(UTC)
        self._event_queue: asyncio.Queue[SessionEvent] = asyncio.Queue(
            maxsize=EVENT_QUEUE_MAXSIZE
        )
        self._activity: str | None = None
        # Claude Code hooks report what the ``session/prompt`` answer cannot:
        # the work a turn leaves behind (a workflow, a sub-agent, a shell) and
        # the turns the agent starts by itself. None for an agent with no hooks.
        self._gate: AttentionGate | None = None
        if plan.hook_port is not None:
            quiet = config.attention_quiet_seconds
            self._gate = AttentionGate(
                on_alert=self._on_gate_alert,
                on_activity=self._on_gate_activity,
                is_running=lambda: self._state == SessionState.RUNNING,
                current_attention=lambda: self._attention,
                quiet_seconds=CHAT_ATTENTION_QUIET_SECONDS if quiet is None else quiet,
            )
        # False until this agent process sends its first hook: a CLI that runs
        # no hooks (an old one, a policy that blocks them) keeps the
        # prompt-answer behaviour.
        self._hooks_live = False
        # What the gate last reported, while hooks are live.
        self._gate_activity: str | None = None
        # An agent with no hooks that finished background work can wake after
        # a prompt's answer: the turns it then runs, and the work in flight.
        self._wakes = plan.wakes_after_turn and self._gate is None
        # Ends a self turn after its quiet window, or sends the alert held for
        # background work once that work ended and no woken turn followed.
        self._wake_timer: asyncio.TimerHandle | None = None
        self._wake_grace_until = 0.0
        # Clears a model-retry wait the agent never cleared (see ``_set_retry``).
        self._retry_timer: asyncio.TimerHandle | None = None
        # The last content update of the self turn that runs now.
        self._wake_last_update = 0.0
        # Copilot's ``assistant.turn_start`` opened the self turn that runs
        # now, so its ``session.idle`` will end it.
        self._wake_turn_signalled = False
        # Tool calls updated during the self turn that runs now: one still
        # running keeps the turn open.
        self._wake_tools: set[str] = set()
        # OpenCode subagents in flight: child session id → title.
        self._children: dict[str, str | None] = {}
        # A finished turn's "turn finished" alert waits for those subagents.
        self._alert_held = False
        # ACP subagent sessions of this conversation (``ChatLaunchPlan.subagents``).
        self._subagents = sa.Subagents()
        # A ``session/load`` replays the conversation: subagent updates until
        # its reply are history, the ones after it are current.
        self._replaying = False
        # Copilot sends its session events: they start and end self turns.
        self._copilot_events = False
        # Copilot: the foreground settled, but attached background work (an
        # async shell) still holds the prompt, or the self turn, open.
        self._foreground_idle = False
        # The last ``Stop`` hook of the prompt that runs now. The gate gets it
        # at the prompt's answer: only the answer ends a turn this session sent
        # (a ``Stop`` hook can force the turn to continue), so no "turn
        # finished" alert may come while that turn still runs.
        self._turn_stop: dict[str, Any] | None = None
        # The agent started its next turn (a task notification that was
        # already waiting) after that ``Stop`` and before the prompt's answer.
        self._turn_reopened = False
        self._timeline = ChatTimeline(
            self._emit_frame,
            on_status=self._on_timeline_status,
            on_state=self._on_timeline_state,
        )
        self._timeline.state["cwd"] = plan.cwd
        # A fork reads apart from its source; a new conversation in it drops this.
        self._title_prefix = config.chat_title_prefix or ""
        self._title: str | None = self._with_prefix(plan.title)
        self._attention: str | None = None
        # The request a notification could answer when the attention was last
        # raised: a different one raises it again (_follow_attention_request).
        self._alerted_request: str | None = None
        self._exit_reason: str | None = None
        self._conn: AcpConnection | None = None
        self._acp_session_id: str | None = None
        self._agent_caps: dict[str, Any] = {}
        self._caps_known = False
        self._uses_modes = False
        self._bootstrap_task: asyncio.Task[None] | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._requests: dict[str, _PendingRequest] = {}
        self._queue: list[_QueuedPrompt] = []
        self._counter = 0
        self._current_agent_item: str | None = None
        self._current_thought_item: str | None = None
        self._current_user_item: str | None = None
        self._last_tool_id: str | None = None
        self._last_agent_message_id: str | None = None
        self._last_thought_message_id: str | None = None
        self._last_user_message_id: str | None = None
        self._stopping = False
        self._ready = asyncio.Event()
        self._command_tasks: set[asyncio.Task[None]] = set()
        self._prompt_dispatched = False
        self._cancel_before_dispatch = False
        self._cancel_watchdog: asyncio.TimerHandle | None = None
        self._restarting = False
        self._cancel_forced = False
        self._trust_granted = False
        self._pending_config: list[ConfigIntent] = list(plan.initial_config)
        # Categories whose launch value must hold (a sandbox): a Restart keeps
        # them required, so it can never start wider than the user chose.
        self._required_categories = {
            i.category for i in plan.initial_config if i.required and i.category
        }
        # The same for a launch value set by option id (Junie's ``mode``,
        # which has no category).
        self._required_option_ids = {
            i.option_id for i in plan.initial_config if i.required and i.option_id
        }
        self._initial_prompt: str | None = plan.initial_prompt
        self._steering = False
        # Send now goes out as a second ``session/prompt`` (ChatLaunchPlan.steer_by_prompt).
        self._steer_by_prompt = False
        # Turns whose prompt a steering prompt took over: their prompt's
        # answer ends nothing, as the turn goes on under the new prompt.
        self._superseded_turns: set[asyncio.Task[None]] = set()
        # A steering prompt waits for the agent to take it.
        self._handover = False
        # A turn this session did not start: another client of a shared host
        # sent it (see thread_busy), or the agent started it by itself.
        self._external_turn = False
        # That turn is the agent's own (a task notification, a scheduled
        # wakeup): hooks report its start and end. Read only with _external_turn.
        self._self_turn = False
        # The last busy report that came while the session was opening.
        self._busy_before_ready = False
        self._consoles: collections.OrderedDict[str, _Console] = collections.OrderedDict()
        self._todos = cx.TodoList()
        # Replayed Cursor plans whose text is already shown: tool call id → title.
        self._stored_plans: dict[str, str] = {}
        # Code Mode scripts of tool calls still running: tool call id → code.
        # Later updates of the call do not repeat its input.
        self._scripts: dict[str, str] = {}
        # Card calls still running, by tool call id: later updates name
        # neither the tool nor its server.
        self._card_calls: dict[str, CardCall] = {}
        # Card calls that ended: their items keep what they show.
        self._shown_cards: set[str] = set()
        # Tool calls that only a permission request reported so far, with the
        # status that the user's answer gives them at the end of the turn.
        self._asked_tools: dict[str, str] = {}
        # Running commands whose latest output waits for its next frame.
        self._output_touches: dict[str, asyncio.TimerHandle] = {}
        self._presence_hold: PresenceHold | None = None
        # The conversation was open in another app when this session took it.
        self._presence_conflict = False
        # That app closed it, maybe after turns this process never saw: the
        # next message reloads the conversation before it goes out.
        self._presence_stale = False
        # A reload after that app closed it: say why once the chat is back.
        self._reload_notice = False
        self._sign_in = SignInFlow(
            plan.sign_in,
            agent_title,
            request_id="sign-in",
            on_change=self._publish_requests,
            on_signed_in=self._on_signed_in,
            choose_text=plan.sign_in_prompt,
        )
        self._signed_in_notice = False
        # The last start failed for a missing login.
        self._start_auth_failed = False
        # The agent refused the key in ``authenticate._meta``: its processes
        # get the key in their env instead (see :mod:`.authenticate`).
        self._key_in_env = False
        # The error item of the last failed start; the next start drops it.
        self._start_error_item: str | None = None
        # A sign-in finished while a turn or a restart ran.
        self._resume_pending = False
        # Messages the agent refused for a missing login: sent again once signed in.
        self._auth_retry: list[_QueuedPrompt] = []
        # A turn has finished, so the agent has stored the conversation.
        self._has_turns = False
        # Automatic continues sent since the user's last prompt.
        self._auto_continues = 0
        # Releases the queued continue once the usage limit has reset.
        self._limit_task: asyncio.Task[None] | None = None
        # Plan usage snapshots, numbered as they arrive, and the last one applied.
        self._plan_usage_arrivals = itertools.count(1)
        self._plan_usage_applied = 0
        # The slash commands the agent itself lists.
        self._agent_commands: set[str] = set()
        self._timeline.state["commands"] = self._with_own_commands([])
        self._fork_opener = fork_opener
        # ACP ``messageId`` of each agent item of this epoch: names a fork point.
        self._acp_message_ids: dict[str, str] = {}
        # The one fork point of an agent that copies the whole conversation.
        self._latest_fork_point: str | None = None
        # A ``fork`` command runs: messages sent meanwhile wait in the queue.
        self._forking = False
        # A ``session/fork`` that outlived its command: its copy is closed when it comes.
        self._late_fork: asyncio.Future[Any] | None = None
        # The process of a fork made aside (``ChatLaunchPlan.fork_aside``).
        self._fork_conn: AcpConnection | None = None
        # The answer that ended the chat before a turn it did not send: that
        # turn has no user message, so it must not mark this one as its own.
        self._external_floor_id: str | None = None
        # This chat opens a fork: the fingerprint of the answer its replay must end with.
        self._fork_answer: str | None = config.chat_fork_answer
        # The saved chat, until its conversation is open again.
        self._restored = restored
        # Agent restarts since the last finished turn.
        self._restarts = 0
        self._restarts_timer: asyncio.TimerHandle | None = None
        # What a restart cut (see ``ChatRecord.interrupted``), until the chat goes on.
        self._interrupted: str | None = None
        self._interruption_id: str | None = None
        # The queue waits for the user's next message: a restart cut the turn
        # it was queued behind, and the messages may no longer fit.
        self._queue_held = False
        # The PC agent stops soon (see :meth:`hold`).
        self._holding = False
        # The turn that runs on a shared host is this chat's own, sent before
        # the agent restarted. Read only with _external_turn.
        self._resumed_turn = False
        # The text of the last message, for a first turn that gets cut.
        self._turn_text: str | None = None
        # Codex's warning about another model: the item id and the model the
        # conversation ran on.
        self._model_note: tuple[str, str] | None = None
        # The reset time and type behind ``limit_wait``.
        self._limit: tuple[float, str | None] | None = None
        # The process id and start time of this chat's adapter, and of the one
        # an earlier agent process left.
        self._adapter: tuple[int, float] | None = None
        self._leftover: tuple[int, float] | None = None
        self._exit_record: rs.ChatRecord | None = None
        self._exit_record_timer: asyncio.TimerHandle | None = None
        # Set once the start is over: ready, failed, or waiting for the user.
        self._settled = asyncio.Event()
        if restored is not None:
            self._take_record(restored)

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def session_id(self) -> str:
        return self._config.session_id

    @property
    def created_at(self) -> datetime:
        return self._created_at

    @property
    def pid(self) -> int | None:
        return self._conn.pid if self._conn is not None else None

    @property
    def event_queue(self) -> asyncio.Queue[SessionEvent]:
        return self._event_queue

    @property
    def acp_session_id(self) -> str | None:
        return self._acp_session_id or self._load_session_id

    @property
    def timeline(self) -> ChatTimeline:
        return self._timeline

    def is_alive(self) -> bool:
        return self._state in (SessionState.STARTING, SessionState.RUNNING)

    def iter_ring_chunks(self) -> list[bytes]:
        return []

    def get_scrollback(self) -> list[str]:
        return []

    async def write(self, data: bytes) -> None:
        return None

    async def write_submit(self, data: bytes) -> None:
        return None

    async def write_execute(self, data: bytes) -> None:
        return None

    async def resize(self, rows: int, cols: int) -> None:
        return None

    def to_info(self) -> SessionInfo:
        return SessionInfo(
            session_id=self._config.session_id,
            state=self._state,
            created_at=self._created_at,
            pid=self.pid,
            command=list(self._plan.argv),
            cwd=self._plan.cwd,
            title=self._title,
            project_name=self._config.project_name,
            kind=self._config.kind,
            kind_label=self._config.kind_label,
            attention=self._attention,
            attention_request=self._attention_request(),
            exit_reason=self._exit_reason,
            ui="chat",
            activity=self._activity if self._state == SessionState.RUNNING else None,
            worktree_branch=self._config.worktree_branch,
            worktree_workspace=self._config.worktree_workspace,
            blocks_update=self._blocks_update(),
        )

    def _blocks_update(self) -> bool:
        """Whether a restart of the agent would cost the user something. An
        idle chat comes back by itself, so it does not hold an update back."""
        if self._records is None or not self._records.working:
            return True
        if self._stored() and self._caps_known and not self._agent_caps.get("loadSession"):
            return True
        return (
            self._timeline.state.get("status") not in ("ready", "error")
            or bool(self._requests)
            or self._sign_in.public is not None
            or bool(self._queue)
            or self._forking
            or self._activity in ("working", "waiting")
            or self._has_background_work()
        )

    def _has_background_work(self) -> bool:
        """Whether something a turn started still runs: also a dev server,
        which the chat header does not show as work."""
        if self._timeline.state.get("background") is not None:
            return True
        return self._gate is not None and self._hooks_live and self._gate.tasks_in_flight

    def _stored(self) -> bool:
        """Whether the coding agent has this conversation on its own disk."""
        return self._has_turns or self._load_session_id is not None

    def to_record(self) -> rs.ChatRecord:
        """This chat as the next agent process needs it to open it again."""
        if self._exit_record is not None:
            # A message can still join the queue of a chat on hold.
            return replace(self._exit_record, queue=self._saved_queue())
        pid, started = self._adapter or self._leftover or (None, None)
        if self._restored is not None:
            # Not open again yet: what it was cut from still holds.
            return replace(
                self._restored,
                queue=self._saved_queue(),
                attention=self._kept_attention(),
                restarts=self._restarts,
                adapter_pid=pid,
                adapter_started=started,
            )
        config, state = self._config, self._timeline.state
        kind = config.kind.value if isinstance(config.kind, SessionKind) else config.kind
        turn = self._own_turn_running() or self._in_self_turn() or self._resumed_turn
        running = turn and not state.get("cancelling")
        stored = self._stored()
        limit = self._limit
        return rs.ChatRecord(
            session_id=self.session_id,
            kind=kind,
            cwd=self._plan.cwd,
            created_at=self._created_at.timestamp(),
            options=rs.dump_options(kind, getattr(config, f"{kind}_options")),
            kind_label=config.kind_label,
            project_name=config.project_name,
            worktree_branch=config.worktree_branch,
            worktree_workspace=config.worktree_workspace,
            chat_path_append=config.chat_path_append,
            # A chat saved while the relay's kill switch was on comes back
            # without the tool: it starts before the relay is heard again.
            rich_answers=config.rich_answers and self._cards_allowed(),
            attention_quiet_seconds=config.attention_quiet_seconds,
            title=self._title,
            title_prefix=self._title_prefix or None,
            acp_session_id=self.acp_session_id,
            stored=stored,
            config=[
                {
                    "value": intent.value,
                    "option_id": intent.option_id,
                    "category": intent.category,
                    "required": intent.required,
                }
                for intent in self._pending_config or self._current_config()
            ],
            queue=self._saved_queue(),
            limit_wait=(
                {"resets_at": limit[0], "limit_type": limit[1]} if limit is not None else None
            ),
            auto_continues=self._auto_continues,
            running=running,
            request_open=bool(self._requests),
            # A message that waits for a sign-in is in the queue.
            first_prompt=None if stored or self._auth_retry else self._turn_text,
            # Another process of a shared host carries background work on.
            background=self._has_background_work() and not self._plan.shared_host,
            attention=self._kept_attention(),
            interrupted=self._interrupted,
            restarts=self._restarts,
            adapter_pid=pid,
            adapter_started=started,
        )

    def _kept_attention(self) -> str | None:
        return self._attention if self._attention in rs.KEPT_ATTENTION else None

    def _saved_queue(self) -> list[dict[str, Any]]:
        saved: list[dict[str, Any]] = []
        if self._initial_prompt:
            saved.append({"text": self._initial_prompt})
        room = rs.QUEUE_IMAGES_B64_MAX
        for queued in (*self._auth_retry, *self._queue):
            if queued.not_before is not None:
                # The continue of a usage limit: ``limit_wait`` makes it again.
                continue
            entry: dict[str, Any] = {
                "text": queued.text,
                "mode": queued.mode,
                "auto": queued.auto,
                "mentions": [mention.path for mention in queued.mentions],
            }
            size = sum(len(image["data"]) for image in queued.images)
            if size <= room:
                room -= size
                entry["images"] = queued.images
            else:
                entry["images_lost"] = len(queued.images)
            saved.append(entry)
        return saved

    def _take_record(self, record: rs.ChatRecord) -> None:
        self._created_at = record.created()
        self._title = self._with_prefix(record.title)
        self._auto_continues = record.auto_continues
        self._attention = record.attention
        self._restarts = record.restarts
        if record.adapter_pid is not None and record.adapter_started is not None:
            self._leftover = (record.adapter_pid, record.adapter_started)
        self._queue = [
            queued for entry in record.queue if (queued := self._saved_prompt(entry)) is not None
        ]
        self._queue_held = bool(self._queue) and record.cut is not None
        self._timeline.state.update(
            title=self._title, queue=self._public_queue(), queue_held=self._queue_held
        )

    def _saved_prompt(self, entry: Mapping[str, Any]) -> _QueuedPrompt | None:
        text = str(entry["text"])
        lost = entry.get("images_lost")
        if isinstance(lost, int) and lost > 0:
            what = "An image" if lost == 1 else f"{lost} images"
            text = f"{text}\n\n({what} of this message did not survive a restart of the PC agent.)".strip()
        raw_images = entry.get("images")
        images = [
            {"mime": image["mime"], "data": image["data"]}
            for image in (raw_images if isinstance(raw_images, list) else [])
            if isinstance(image, dict)
            and image.get("mime") in IMAGE_MIMES
            and isinstance(image.get("data"), str)
        ]
        if not text and not images:
            return None
        mode, mentions = entry.get("mode"), entry.get("mentions")
        return _QueuedPrompt(
            self._next_id("q"),
            text,
            images,
            mode=mode if isinstance(mode, str) else None,
            auto=entry.get("auto") is True,
            mentions=self._validated_mentions(mentions if isinstance(mentions, list) else None),
        )

    def open_restored(self) -> None:
        """Enter the session list with what was saved; no process runs yet."""
        self._state = SessionState.RUNNING
        self._put_event(SessionEvent("started", self.session_id))
        if self._restarts + 1 >= rs.RESTARTS_MAX:
            self._fail_start(RESTARTS_ERROR)
            self._set_attention("turn_failed")

    async def start_restored(self) -> None:
        """Start the agent and open the saved conversation in it."""
        if not self._waits_for_start():
            return
        self._restarts += 1
        if self._records is not None:
            # On disk before the spawn: a chat that brings the agent down must
            # find itself counted at the next start.
            await self._records.flush()
            if not self._waits_for_start():
                return
        self._bootstrap_task = asyncio.create_task(
            self._start_agent(load_id=self._load_session_id),
            name=f"chat-bootstrap-{self.session_id}",
        )

    def renew_plan(self, plan: ChatLaunchPlan) -> None:
        """Use ``plan``, the same launch prepared again, for the next start of
        the agent process."""
        self._plan = replace(plan, initial_config=self._plan.initial_config)

    def hold(self) -> None:
        """The PC agent stops soon: start no new turn. A message that still
        comes in waits in the queue, which is saved."""
        self._holding = True
        if self._exit_record_timer is not None:
            # The process ended in that same stop.
            self._exit_record_timer.cancel()
            self._exit_record_timer = None
        elif self._exit_record is None and self._records is not None:
            # The stop can reach the coding agent too, which then ends its
            # turn as cancelled or failed: only a real end drops this.
            record = self.to_record()
            if record.running:
                self._exit_record = record

    def _waits_for_start(self) -> bool:
        # The user can stop the chat, or start a new conversation in it, first.
        return (
            self._bootstrap_task is None
            and not self._holding
            and not self._restarting
            and not self._stopping
            and self._timeline.state.get("status") != "error"
        )

    async def wait_settled(self, timeout: float) -> None:
        """Until the chat is ready, failed to start, or waits for the user."""
        try:
            await asyncio.wait_for(self._settled.wait(), timeout)
        except TimeoutError:
            pass

    async def start(self) -> None:
        """Spawn the agent; the ACP handshake continues in the background.

        An adapter that is not installed yet is installed and spawned in the
        background too, so its errors show in the chat with Restart. So is an
        agent whose version must be read for the card tool: this runs under the
        lock of the session manager.
        """
        reads_version = self._plan.rich_answers and self._plan.card_start is not None
        if self._plan.ensure_argv is None and not reads_version:
            await self._spawn()
        self._state = SessionState.RUNNING
        self._put_event(SessionEvent("started", self.session_id))
        self._bootstrap_task = asyncio.create_task(
            self._start_agent(load_id=self._load_session_id),
            name=f"chat-bootstrap-{self.session_id}",
        )

    async def _start_agent(self, *, load_id: str | None) -> None:
        if self._conn is None or not self._conn.alive:
            if not await self._spawn_with_install():
                return
        await self._bootstrap(load_id=load_id)

    async def _spawn_with_install(self) -> bool:
        leftover, self._leftover = self._leftover, None
        if leftover is not None:
            await asyncio.get_running_loop().run_in_executor(
                PROBE_POOL, rs.end_leftover_adapter, *leftover
            )
        check = self._plan.check_start
        if check is not None:
            try:
                await asyncio.get_running_loop().run_in_executor(PROBE_POOL, check)
            except ChatAgentUnavailableError as exc:
                if self._restored is not None:
                    # No process ran: this start is none of those that
                    # RESTARTS_MAX counts.
                    self._restarts = max(0, self._restarts - 1)
                    self._save_soon()
                    self._set_attention("turn_failed")
                self._fail_start(str(exc))
                return False
        ensure = self._plan.ensure_argv
        if ensure is not None:
            self._timeline.patch_state(status="starting", error=None, urgent=True)
            notice_id = self._next_id("n")
            self._timeline.upsert(
                {
                    "id": notice_id,
                    "type": "notice",
                    "severity": "info",
                    "title": f"Setting up the {self._agent_title} chat on your PC",
                    "text": "This happens once and can take a few minutes.",
                }
            )
            try:
                argv = await asyncio.get_running_loop().run_in_executor(INSTALL_POOL, ensure)
            except AdapterInstallError as exc:
                self._timeline.remove(notice_id)
                self._fail_start(str(exc))
                return False
            except Exception as exc:
                logger.exception("chat.adapter_install_failed session=%s", self.session_id)
                self._timeline.remove(notice_id)
                self._fail_start(f"Could not set up the chat: {exc}")
                return False
            # The setup is done: the notice must not stay above the conversation.
            self._timeline.remove(notice_id, urgent=True)
            self._plan.argv[:] = argv
            self._plan.ensure_argv = None
        try:
            await self._spawn()
        except OSError as exc:
            self._fail_start(str(exc) or "The agent could not start")
            return False
        if self._stopping:
            if self._conn is not None:
                await self._conn.close(grace=0.5)
            return False
        return True

    async def stop(self, force: bool = False) -> None:
        await self._stop(quick=force, kill=force)

    async def shutdown(self) -> None:
        """Stop because the agent itself stops: quick, but the process keeps
        the plan's ``min_close_grace``, which the user's Force stop skips."""
        await self._stop(quick=True, kill=False)

    async def _stop(self, *, quick: bool, kill: bool) -> None:
        if self._state in (SessionState.STOPPED, SessionState.STOPPING):
            if kill and self._conn is not None:
                await self._conn.close(grace=0.5, force=True)
            return
        self._stopping = True
        self._state = SessionState.STOPPING
        self._disarm_cancel_watchdog()
        self._cancel_wake_timer()
        self._clear_retry()
        self._drop_exit_record()
        if self._restarts_timer is not None:
            self._restarts_timer.cancel()
        if self._plan.shared_host:
            await self._stop_own_turn()
        for task in (
            self._bootstrap_task,
            self._turn_task,
            *self._command_tasks,
            *self._superseded_turns,
        ):
            if task is not None and not task.done():
                task.cancel()
        self._sign_in.close()
        if self._limit_task is not None:
            self._limit_task.cancel()
        self._resolve_all_requests_cancelled()
        await self._close_fork_process(force=kill)
        conn = self._conn
        if conn is not None:
            # On a shared host, session/close would also stop a turn that
            # another app runs: dropping the connection leaves it to them.
            if (
                not quick
                and not self._plan.shared_host
                and conn.alive
                and self._acp_session_id
                and self._session_cap("close")
            ):
                try:
                    await conn.request(
                        "session/close", {"sessionId": self._acp_session_id}, CLOSE_TIMEOUT
                    )
                except Exception:
                    pass
            await conn.close(grace=0.5 if quick else CLOSE_TIMEOUT, force=kill)
        if self._plan.rich_answers and self._plan.card_cleanup is not None:
            # Also when this process lent nothing (the kill switch is on now):
            # an earlier one in this chat may have.
            await asyncio.to_thread(
                self._plan.card_cleanup, card_lend.server_name(self.session_id)
            )
        self._release_presence()
        self._drop_consoles()
        self._timeline.patch_state(status="stopped", urgent=True)
        self._timeline.close()
        self._state = SessionState.STOPPED
        self._put_event(SessionEvent("stopped", self.session_id))

    async def _stop_own_turn(self) -> None:
        """Cancel the turn this session started and give it a moment to end."""
        turn, conn = self._turn_task, self._conn
        if conn is None or not conn.alive or not self._acp_session_id:
            return
        if self._resumed_turn and self._external_turn:
            await self._stop_resumed_turn(conn)
            return
        if turn is None or turn.done():
            return
        if not self._prompt_dispatched:
            self._cancel_before_dispatch = True
        else:
            conn.notify("session/cancel", {"sessionId": self._acp_session_id})
        self._resolve_all_requests_cancelled()
        try:
            await asyncio.wait_for(asyncio.shield(turn), SHARED_CANCEL_WAIT)
        except (TimeoutError, asyncio.CancelledError, Exception):
            pass

    async def _stop_resumed_turn(self, conn: AcpConnection) -> None:
        """The same for a turn sent before the PC agent restarted: the host
        reports its end, as no prompt of this process waits for it."""
        conn.notify("session/cancel", {"sessionId": self._acp_session_id})
        self._resolve_all_requests_cancelled()
        give_up = time.monotonic() + SHARED_CANCEL_WAIT
        while self._resumed_turn and conn.alive and time.monotonic() < give_up:
            await asyncio.sleep(0.05)

    def sync_frame(self, epoch: Any, after_seq: Any) -> bytes:
        """The answer to a client ``sync``: missed events, or a snapshot."""
        if (
            isinstance(epoch, str)
            and epoch == self._timeline.epoch
            and isinstance(after_seq, int)
        ):
            frame = self._timeline.replay_frame(after_seq)
            if frame is not None:
                return frame
        return self._timeline.snapshot_frame()

    async def handle_command(self, raw: bytes) -> None:
        """Apply one client ``'c'`` frame payload."""
        try:
            cmd = orjson.loads(raw)
        except orjson.JSONDecodeError:
            return
        if not isinstance(cmd, dict):
            return
        op = cmd.get("op")
        cmd_id = cmd.get("id") if isinstance(cmd.get("id"), str) else None
        if op == "sync":
            self._emit_frame(self.sync_frame(cmd.get("epoch"), cmd.get("after_seq")))
            return
        if op == "new_conversation":
            # Claimed before the task runs: a prompt in the next frame must
            # wait for the new conversation, not start on the closing process.
            try:
                self._claim_new_conversation()
            except ChatCommandError as exc:
                self._send_result(cmd_id, ok=False, error=str(exc))
                return
        if op in ("set_config", "restart", "new_conversation", "steer", "sign_in", "fork"):
            # These wait on the agent; running them aside keeps a later
            # cancel or prompt from queueing behind them.
            task = asyncio.create_task(self._run_command(op, cmd, cmd_id))
            self._command_tasks.add(task)
            task.add_done_callback(self._command_tasks.discard)
            return
        await self._run_command(op, cmd, cmd_id)

    async def _run_command(self, op: Any, cmd: dict[str, Any], cmd_id: str | None) -> None:
        try:
            data = await self._dispatch_command(op, cmd)
        except ChatCommandError as exc:
            self._send_result(cmd_id, ok=False, error=str(exc))
            return
        except Exception as exc:
            logger.exception("chat.command_failed session=%s op=%s", self.session_id, op)
            self._send_result(cmd_id, ok=False, error=str(exc) or "Command failed")
            return
        self._send_result(cmd_id, ok=True, data=data)

    async def _dispatch_command(self, op: Any, cmd: dict[str, Any]) -> Any:
        if op == "prompt":
            return self._cmd_prompt(cmd)
        if op == "cancel":
            return await self._cmd_cancel()
        if op == "set_config":
            return await self._cmd_set_config(cmd)
        if op == "respond":
            return self._cmd_respond(cmd)
        if op == "dequeue":
            return self._cmd_dequeue(cmd)
        if op == "restart":
            return await self._cmd_restart()
        if op == "new_conversation":
            return await self._cmd_new_conversation()
        if op == "steer":
            return await self._cmd_steer(cmd)
        if op == "sign_in":
            return await self._cmd_sign_in(cmd)
        if op == "cancel_subagent":
            return self._cmd_cancel_subagent(cmd)
        if op == "fork":
            return await self._cmd_fork(cmd)
        raise ChatCommandError(f"Unknown command: {op}")

    async def _spawn(self) -> None:
        # Callbacks are bound to their connection: after a restart, late
        # messages or the exit of the replaced process must be ignored.
        holder: list[AcpConnection] = []

        def current() -> bool:
            return bool(holder) and holder[0] is self._conn

        def on_notification(method: str, params: Any) -> None:
            if current():
                self._on_notification(method, params)

        async def on_request(method: str, params: Any) -> Any:
            if not current():
                raise AcpRpcError(ERR_METHOD_NOT_FOUND, "Connection replaced")
            return await self._on_request(method, params)

        def on_exit(returncode: int | None) -> None:
            if current():
                self._on_exit(returncode)

        # Decided once for the process: an agent can need a start argument or a
        # variable for the card tool, and that must go with the tool itself.
        plan = self._plan
        self._card_server = None
        argv = plan.argv
        env = self._process_env()
        if plan.rich_answers and self._cards_allowed():
            start: card_lend.CardStart | None = card_lend.CardStart(env)
            if plan.card_start is not None:
                start = await asyncio.get_running_loop().run_in_executor(
                    PROBE_POOL, plan.card_start, card_lend.stdio_server(self.session_id), env
                )
            if start is None:
                logger.info("chat.cards_unavailable session=%s", self.session_id)
            else:
                env = start.env
                self._card_server = card_lend.server_name(self.session_id)
                self._card_server_named = start.named
                if plan.card_args is not None:
                    argv = [*argv, *plan.card_args(self._card_server)]
        conn = AcpConnection(
            argv,
            cwd=plan.process_cwd or os.path.expanduser("~"),
            env=env,
            on_notification=on_notification,
            on_request=on_request,
            on_exit=on_exit,
            name=f"acp-{self.session_id}",
            min_grace=plan.min_close_grace,
        )
        holder.append(conn)
        await conn.start()
        self._conn = conn
        if self._records is not None and conn.pid is not None:
            started = rs.process_started_at(conn.pid)
            self._adapter = (conn.pid, started) if started is not None else None

    def _process_env(self) -> dict[str, str]:
        auth = self._plan.authenticate() if self._plan.authenticate is not None else None
        if self._key_in_env and auth is not None:
            return env_with_key(self._plan.env, auth)
        return self._plan.env

    async def _initialize(self, conn: AcpConnection) -> Any:
        return await conn.request(
            "initialize",
            {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "clientCapabilities": self._client_capabilities(),
                "clientInfo": {"name": "mobaide", "title": "Mobaide", "version": __version__},
            },
            INITIALIZE_TIMEOUT,
        )

    async def _sign_in_with_key(self, conn: AcpConnection, init: Any) -> tuple[AcpConnection, Any]:
        """Send the key sign-in when one applies; an agent that refuses the key
        in ``_meta`` starts again with it in its env (once per session)."""
        self._sign_in.limit_to(advertised_methods(init))
        auth = key_auth_for(self._plan.authenticate, init)
        self._sign_in.key_sent = auth is not None
        if auth is None:
            return conn, init
        try:
            await authenticate(conn, auth, in_env=self._key_in_env)
            return conn, init
        except AcpRpcError as exc:
            if not wants_key_in_env(
                exc, in_env=self._key_in_env, allow_env=self._plan.key_env_fallback
            ):
                raise
        logger.warning("chat.key_auth_in_env session=%s", self.session_id)
        # _spawn reads the flag; it stays only when the env sign-in works.
        self._key_in_env = True
        restarting, self._restarting = self._restarting, True
        try:
            await conn.close(grace=0.5)
            await self._spawn()
            respawned = self._conn
            assert respawned is not None
            init = await self._initialize(respawned)
            await authenticate(respawned, auth, in_env=True)
        except BaseException:
            self._key_in_env = False
            raise
        finally:
            self._restarting = restarting
        self._timeline.upsert(
            {
                "id": self._next_id("n"),
                "type": "notice",
                "severity": "warning",
                "title": "Commands in this chat can read your Gemini API key",
                "text": (
                    "This Antigravity version takes the key only from its environment, "
                    "so the commands it runs can read it. Use a key with a spend cap."
                ),
            }
        )
        return respawned, init

    async def _bootstrap(self, *, load_id: str | None) -> None:
        conn = self._conn
        assert conn is not None
        tl = self._timeline
        self._drop_start_error()
        tl.patch_state(status="starting", error=None, prompt_suggestions=[], urgent=True)
        self._todos.clear()
        self._stored_plans.clear()
        self._scripts.clear()
        self._card_calls.clear()
        self._shown_cards.clear()
        self._asked_tools.clear()
        try:
            init = await self._initialize(conn)
            if isinstance(init, dict):
                conn, init = await self._sign_in_with_key(conn, init)
            if not isinstance(init, dict):
                raise AcpProcessError("The agent sent an invalid initialize reply")
            version = init.get("protocolVersion")
            if version != ACP_PROTOCOL_VERSION:
                raise AcpProcessError(
                    f"The agent speaks ACP version {version}; Mobaide supports version 1"
                )
            caps = init.get("agentCapabilities")
            self._agent_caps = caps if isinstance(caps, dict) else {}
            self._caps_known = True
            raw_info = init.get("agentInfo")
            info: dict[str, Any] = raw_info if isinstance(raw_info, dict) else {}
            raw_prompt_caps = self._agent_caps.get("promptCapabilities")
            prompt_caps: dict[str, Any] = raw_prompt_caps if isinstance(raw_prompt_caps, dict) else {}
            raw_meta = init.get("_meta")
            steering = raw_meta.get("steering") if isinstance(raw_meta, dict) else None
            advertised = isinstance(steering, dict) and steering.get("supported") is True
            # An agent that starts to advertise steering gets ``_session/steering``.
            self._steer_by_prompt = self._plan.steer_by_prompt and not advertised
            self._steering = advertised or self._steer_by_prompt
            # The fork opens in a new process with ``session/load``, and the
            # copy in this process is closed at once.
            can_fork = (
                self._fork_opener is not None
                and bool(self._agent_caps.get("loadSession"))
                and self._session_cap("fork")
                and self._session_cap("close")
            )
            tl.patch_state(
                # An agent that copies the whole conversation still forks at
                # the latest answer: there the copy ends.
                fork={"chat": can_fork, "at_answer": can_fork},
                agent={
                    "name": str(info.get("name") or ""),
                    "title": str(info.get("title") or self._agent_title),
                    "version": str(info.get("version") or ""),
                },
                prompt_caps={"image": bool(prompt_caps.get("image")), "mentions": True},
                steering=self._steering,
            )
            if not await self._ensure_trusted():
                return
            setup_params = self._setup_params(load_id)
            tl.patch_state(rich_answers=self._card_server is not None)
            result: Any = None
            if load_id:
                if not self._agent_caps.get("loadSession"):
                    raise AcpProcessError("This agent cannot open earlier sessions")
                tl.patch_state(status="loading")
                self._acp_session_id = load_id
                if self._plan.stored_cards is not None:
                    self._card_calls = await asyncio.to_thread(self._plan.stored_cards, load_id)
                self._replaying = True
                try:
                    result = await conn.request(
                        "session/load",
                        {**setup_params, "sessionId": load_id},
                        SETUP_TIMEOUT,
                        on_reply=self._end_replay,
                    )
                except AcpRpcError as exc:
                    if (
                        self._restored is None
                        or self._restored.stored
                        or exc.code == ERR_AUTH_REQUIRED
                    ):
                        raise
                    # A restart cut the first turn, and the agent had saved
                    # nothing yet: the chat starts over.
                    logger.info("chat.restore_not_stored session=%s: %s", self.session_id, exc)
                    load_id = self._load_session_id = self._acp_session_id = None
                finally:
                    self._end_replay()
            if not load_id:
                result = await conn.request("session/new", setup_params, SETUP_TIMEOUT)
                sid = result.get("sessionId") if isinstance(result, dict) else None
                if not isinstance(sid, str) or not sid:
                    raise AcpProcessError("The agent did not return a session id")
                self._acp_session_id = sid
            self._close_streaming_items()
            tl.patch_state(acp_session_id=self._acp_session_id)
            if load_id:
                self._check_fork_replay()
            setup_result = result if isinstance(result, dict) else {}
            self._apply_setup_result(setup_result)
            await self._hold_presence()
            pending = self._pending_config
            if self._plan.config_resolver is not None:
                pending = self._plan.config_resolver(setup_result, pending)
            # Applied on a resume too: the user picked these in the wizard.
            # Cleared only once applied: a Restart after a failure retries them.
            await self._apply_initial_config(pending)
            self._drop_model_note()
            self._pending_config = []
            self._finish_restore(reopened=bool(load_id))
            self._ready.set()
            tl.patch_state(status="ready", urgent=True)
            if load_id and self._title is None:
                self._run_aside(self._restore_title(conn, load_id))
            self._refresh_plan_usage()
            if self._start_auth_failed:
                # The start that needed the sign-in works now (signed in on the PC).
                self._start_auth_failed = False
                self._sign_in.withdraw()
            if self._reload_notice:
                self._reload_notice = False
                tl.upsert(
                    {
                        "id": self._next_id("n"),
                        "type": "notice",
                        "severity": "info",
                        "title": "Loaded the latest messages",
                        "text": (
                            "Another app on your PC had this conversation open and has closed "
                            "it. Mobaide opened it again here with the messages sent there."
                        ),
                    }
                )
            if self._signed_in_notice:
                self._signed_in_notice = False
                self._show_signed_in()
            busy_before, self._busy_before_ready = self._busy_before_ready, False
            if busy_before:
                self._on_agent_busy(True)
            initial_prompt, self._initial_prompt = self._initial_prompt, None
            if initial_prompt and not load_id:
                self._queue.insert(0, _QueuedPrompt(self._next_id("q"), initial_prompt, []))
            if self._external_turn:
                self._publish_queue()
            elif self._resume_if_pending():
                pass
            elif self._queue:
                self._start_next_prompt()
        except asyncio.CancelledError:
            raise
        except AcpRpcError as exc:
            self._fail_start(self._describe_rpc_error(exc, during_setup=True))
            if exc.code == ERR_AUTH_REQUIRED:
                self._start_auth_failed = True
                self._sign_in.offer()
        except (AcpProcessError, TimeoutError, OSError) as exc:
            self._fail_start(str(exc) or "The agent did not respond")

    def _setup_params(self, load_id: str | None) -> dict[str, Any]:
        """What ``session/new`` and ``session/load`` send, but the session id."""
        plan = self._plan
        params: dict[str, Any] = {"cwd": plan.cwd, "mcpServers": []}
        sdk_options = dict(plan.claude_sdk_options)
        settings = dict(sdk_options.pop("settings", None) or {})
        # Only a session with stored turns: one with none starts afresh.
        if load_id and (self._has_turns or self._load_session_id is not None):
            for key, value in plan.load_settings.items():
                if isinstance(value, Mapping) and isinstance(settings.get(key), Mapping):
                    value = {**settings[key], **value}
                settings[key] = value
        if plan.hook_port is not None:
            settings.update(
                chat_hook_settings(
                    self.session_id,
                    plan.hook_port,
                    fail_open=plan.hooks_fail_open,
                )
            )
        if settings:
            # claude-agent-acp gives these settings to the session's CLI over
            # stdin, for a new and for a loaded session, but to its short
            # ``claude auth status`` checks as a process argument, which every
            # local user can read: no secret may be in them.
            sdk_options["settings"] = settings
        if not self._cards_allowed():
            # Turned off since the process started.
            self._card_server = None
        if self._card_server is not None:
            # The agent starts the tool server itself, for this session only.
            server = card_lend.stdio_server(self.session_id)
            if self._card_server_named:
                params["mcpServers"] = [server]
            if plan.sdk_allowed_tools:
                sdk_options["allowedTools"] = [
                    *sdk_options.get("allowedTools", ()),
                    card_lend.claude_tool_name(server["name"]),
                ]
        if sdk_options:
            params["_meta"] = {"claudeCode": {"options": sdk_options}}
        if plan.additional_dirs and self._session_cap("additionalDirectories"):
            params["additionalDirectories"] = list(plan.additional_dirs)
        if plan.system_prompt_append and self._session_cap("systemPrompt"):
            params["systemPrompt"] = {
                "mode": "append",
                "content": [{"type": "text", "text": plan.system_prompt_append}],
            }
        return params

    def _finish_restore(self, *, reopened: bool) -> None:
        """The conversation of a restored chat is open for the first time
        since the restart: say what the restart cut, and hold back or go on
        with what waited. ``reopened``: the agent had it stored."""
        record, self._restored = self._restored, None
        if record is None:
            return
        self._restarts_timer = asyncio.get_running_loop().call_later(
            rs.RESTARTS_FORGET_SECONDS, self._forget_restarts
        )
        logger.info(
            "chat.restored session=%s cut=%s restarts=%d", self.session_id, record.cut, self._restarts
        )
        if self._busy_before_ready:
            # A shared host went on without this agent: nothing was cut, and
            # the queue follows the turn that runs.
            self._resumed_turn = record.running
            self._queue_held = False
            self._publish_queue()
            return
        # A message sent while the chat came back goes out now.
        answered = bool(self._queue) and not self._queue_held
        chip: str | None = None
        if not reopened and record.first_prompt:
            self._turn_text = record.first_prompt
            if record.limit_wait is None:
                self._show_user_message(record.first_prompt, [])
                if len(record.first_prompt) <= nz.PROMPT_SUGGESTION_TEXT_MAX:
                    chip = record.first_prompt
        if record.limit_wait is not None:
            self._arm_limit_wait(
                float(record.limit_wait["resets_at"]),
                record.limit_wait.get("limit_type"),
                text=(None if reopened else record.first_prompt) or AUTO_CONTINUE_PROMPT,
            )
        cut = record.cut
        if record.running and record.crashed and self._plan.shared_host:
            # The host outlived the PC agent and may have finished the turn.
            cut = "unsure"
        if cut is None:
            if chip and not answered:
                self._timeline.patch_state(prompt_suggestions=[{"text": chip}])
            return
        self._interrupted = cut
        self._mark_running_tools("cancelled")
        if reopened:
            chip = BACKGROUND_CONTINUE_PROMPT if cut == "background" else RESTART_CONTINUE_PROMPT
        if cut == "turn":
            self._show_stopped()
        goes_on = (
            cut == "turn" and reopened and not answered and self._goes_on_by_itself(record)
        )
        self._show_interruption(cut, reopened=reopened, goes_on=goes_on)
        if goes_on:
            self._queue_held = False
            self._queue.insert(
                0, _QueuedPrompt(self._next_id("q"), RESTART_CONTINUE_PROMPT, [], auto=True)
            )
            self._publish_queue()
            return
        if answered:
            return
        if chip:
            self._timeline.patch_state(prompt_suggestions=[{"text": chip}])
        if record.running or record.interrupted is None:
            # Once per cut, not again at each later restart.
            self._set_attention("turn_finished" if cut == "unsure" else "turn_failed")

    def _goes_on_by_itself(self, record: rs.ChatRecord) -> bool:
        """The opt-in setting: once, after a short restart, and only when the
        turn did not wait for the user."""
        return (
            record.running
            and not record.request_open
            and record.restarts == 0
            and record.cut_at is not None
            and time.time() - record.cut_at < rs.CONTINUE_WITHIN_SECONDS
            and self._continue_allowed is not None
            and self._continue_allowed()
        )

    def _show_interruption(self, cut: str, *, reopened: bool, goes_on: bool) -> None:
        if not reopened:
            title = "The PC agent restarted during your first message"
            text = (
                f"{self._agent_title} had not saved the conversation yet, so this chat starts "
                "over. Send the message again to go on."
            )
        elif cut == "turn":
            title = "The PC agent restarted during this turn"
            text = "The turn stopped. Work done before the stop is kept on the PC."
        elif cut == "unsure":
            title = "The PC agent restarted during this turn"
            text = "The turn may have finished or stopped. Check the last answer."
        else:
            title = "The PC agent restarted"
            text = "This chat no longer follows its background work, which may have stopped."
        if goes_on:
            text += " Mobaide asks the agent to continue."
        elif self._queue_held:
            text += " Your queued messages wait. They go out after your next message."
        self._interruption_id = self._next_id("n")
        self._timeline.upsert(
            {
                "id": self._interruption_id,
                "type": "notice",
                "severity": "warning",
                "title": title,
                "text": text,
            }
        )

    def _show_stopped(self) -> None:
        """End a turn that was cut, unless its end shows already."""
        last = next(self._timeline.items_reversed(), None)
        if last is not None and last.get("type") == "turn_end":
            return
        self._timeline.upsert(
            {
                "id": self._next_id("end"),
                "type": "turn_end",
                "stop_reason": "cancelled",
                "text": STOP_REASON_TEXT["cancelled"],
            }
        )

    def _forget_restarts(self) -> None:
        self._restarts_timer = None
        self._restarts = 0
        self._save_soon()

    def _client_capabilities(self) -> dict[str, Any]:
        caps = dict(CLIENT_CAPABILITIES)
        if self._plan.subagents:
            caps["subagents"] = {}
        if self._plan.client_meta:
            caps["_meta"] = dict(self._plan.client_meta)
        return caps

    async def _ensure_trusted(self) -> bool:
        """Ask the user to trust the folder unless the agent already does."""
        trust = self._plan.trust
        if trust is None or self._trust_granted:
            return True
        # Not the default executor: running terminal sessions hold its threads.
        loop = asyncio.get_running_loop()
        if await loop.run_in_executor(PROBE_POOL, trust.is_trusted):
            return True
        self._timeline.patch_state(status="starting")
        text = await loop.run_in_executor(PROBE_POOL, lambda: trust.prompt_text)
        outcome = await self._await_request(
            "permission",
            {
                "kind": "permission",
                "tool_call_id": None,
                "title": trust.prompt_title,
                "tool_kind": "other",
                "subtitle": self._plan.cwd,
                "content": [{"type": "text", "text": text}],
                "options": [
                    {"id": "trust", "name": "Trust this folder", "kind": "allow_once"},
                    {"id": "decline", "name": "Don't trust", "kind": "reject_once"},
                ],
            },
            None,
        )
        selected = outcome.get("outcome") if isinstance(outcome, dict) else None
        if not isinstance(selected, dict) or selected.get("optionId") != "trust":
            self._fail_start("The folder is not trusted, so the session did not start. Use Restart to choose again.")
            return False
        # Covers a Restart of this session even when the trust is not saved.
        self._trust_granted = True
        try:
            await loop.run_in_executor(PROBE_POOL, trust.grant)
        except (OSError, ValueError) as exc:
            logger.warning("chat.trust_grant_failed session=%s: %s", self.session_id, exc)
        return True

    async def _hold_presence(self) -> None:
        """Mark the conversation open, as the agent's own apps do, so they
        warn before a second app writes to it. When another app already has
        it open, say so once: both would overwrite each other's messages."""
        presence, sid = self._plan.presence, self._acp_session_id
        if presence is None or sid is None:
            return
        hold = self._presence_hold
        if hold is not None and hold.session_id == sid:
            return
        self._release_presence()
        loop = asyncio.get_running_loop()
        acquiring = loop.run_in_executor(PROBE_POOL, presence.acquire, sid)
        try:
            hold = await asyncio.shield(acquiring)
        except asyncio.CancelledError:
            # The thread still takes the lock: drop it once it has.
            acquiring.add_done_callback(_release_acquired)
            raise
        except Exception:
            logger.exception("chat.presence_failed session=%s", self.session_id)
            return
        if self._stopping:
            if hold is not None:
                hold.release()
            return
        self._presence_hold = hold
        if hold is not None:
            self._presence_conflict = False
            return
        if self._presence_conflict:
            return
        if await loop.run_in_executor(PROBE_POOL, presence.open_elsewhere, sid):
            self._presence_conflict = True
            self._timeline.upsert(
                {
                    "id": self._next_id("n"),
                    "type": "notice",
                    "severity": "warning",
                    "title": "This conversation is also open in another app on your PC",
                    "text": (
                        f"{self._agent_title} keeps a separate copy in each app, so messages "
                        "sent from both can overwrite each other. Close it in the other app "
                        "before you continue here."
                    ),
                }
            )

    def _release_presence(self) -> None:
        hold, self._presence_hold = self._presence_hold, None
        if hold is not None:
            hold.release()

    def _drop_start_error(self) -> None:
        """A new start answers the last one's failure: without this, the old
        error stays above a chat that works again."""
        stale, self._start_error_item = self._start_error_item, None
        if stale is not None:
            self._timeline.remove(stale)

    def _fail_start(self, message: str) -> None:
        logger.warning("chat.start_failed session=%s: %s", self.session_id, message)
        self._reload_notice = False
        self._signed_in_notice = False
        if self._timeline.state.get("status") == "error":
            return
        self._start_error_item = self._next_id("err")
        self._timeline.upsert({"id": self._start_error_item, "type": "error", "text": message})
        self._timeline.patch_state(status="error", error=message, urgent=True)

    def _describe_rpc_error(self, exc: AcpRpcError, *, during_setup: bool = False) -> str:
        if exc.code == ERR_AUTH_REQUIRED and self._sign_in.available:
            return f"{self._agent_title} is not signed in on your PC. Sign in to continue."
        if exc.code == ERR_AUTH_REQUIRED:
            return self._plan.sign_in_hint or (
                f"{self._agent_title} is not signed in on the PC. Sign in there "
                "(run it once in a terminal), then tap Restart."
            )
        if isinstance(exc.data, dict):
            hints = self._plan.error_hints
            hint = hints.get(str(exc.data.get("reason"))) or hints.get(str(exc.data.get("message")))
            if hint:
                return hint
        for text, hint in self._plan.error_text_hints.items():
            if text in exc.message:
                return hint
        detail = exc.message
        if isinstance(exc.data, dict):
            extra = exc.data.get("details") or exc.data.get("message")
            if isinstance(extra, str) and extra and extra not in detail:
                detail = f"{detail}: {extra}"
        if during_setup:
            return f"The agent could not start the session: {detail}"
        return detail

    async def _restore_title(self, conn: AcpConnection, acp_session_id: str) -> None:
        """The title of a stored session that the agent replayed without it
        (Copilot), from the agent's own session list."""
        if not self._session_cap("list"):
            return
        try:
            result = await conn.request(
                "session/list", {"cwd": self._plan.cwd}, TITLE_LOOKUP_TIMEOUT
            )
        except (AcpRpcError, AcpProcessError, TimeoutError, OSError):
            return
        sessions = result.get("sessions") if isinstance(result, dict) else None
        for entry in sessions if isinstance(sessions, list) else []:
            if not isinstance(entry, dict) or entry.get("sessionId") != acp_session_id:
                continue
            title = entry.get("title")
            # A title that arrived meanwhile, or a restart, wins.
            if conn is self._conn and self._title is None and isinstance(title, str) and title.strip():
                self._set_title(title)
            return

    def _reports_plan_usage(self) -> bool:
        return isinstance(self._agent_caps.get("quota"), dict)

    def _refresh_plan_usage(self) -> None:
        """Ask for the plan usage aside. The agent's own updates are not
        enough: Claude Code sends one only when the status of a limit changes."""
        if self._conn is not None and self._reports_plan_usage():
            self._run_aside(self._read_plan_usage(self._conn))

    async def _read_plan_usage(self, conn: AcpConnection) -> None:
        arrival = 0

        def on_reply() -> None:
            nonlocal arrival
            arrival = next(self._plan_usage_arrivals)

        try:
            snapshot = await conn.request(
                QUOTA_STATUS_METHOD, {}, QUOTA_STATUS_TIMEOUT, on_reply=on_reply
            )
        except (AcpRpcError, AcpProcessError, TimeoutError, OSError):
            return
        if conn is self._conn:
            self._show_plan_usage(snapshot, arrival)

    def _show_plan_usage(self, snapshot: Any, arrival: int) -> None:
        meters = nz.plan_usage(snapshot)
        # A reply waits for its task: an update or a reply read after it can be
        # applied first, and is newer.
        if meters is None or arrival < self._plan_usage_applied:
            return
        self._plan_usage_applied = arrival
        # Without data the key stays out of the state.
        if meters or self._timeline.state.get("plan_usage") is not None:
            self._timeline.patch_state(plan_usage={"meters": meters} if meters else None)

    def _session_cap(self, name: str) -> bool:
        caps = self._agent_caps.get("sessionCapabilities")
        return isinstance(caps, dict) and caps.get(name) is not None

    def _apply_setup_result(self, result: dict[str, Any]) -> None:
        options = nz.config_options(result.get("configOptions"))
        self._uses_modes = False
        if not options:
            mode = nz.modes_as_config(result.get("modes"))
            if mode is not None:
                options = [mode]
                self._uses_modes = True
        self._timeline.patch_state(config=options)

    async def _apply_initial_config(self, intents: list[ConfigIntent]) -> None:
        """Apply the wizard's choices. A ``required`` one (a sandbox) that
        cannot be applied stops the start: the agent's default may allow more."""
        for intent in intents:
            option = self._match_config(intent)
            refused = f"Could not set the {intent.value} mode, so the session did not start"
            if option is None:
                if intent.required:
                    raise AcpProcessError(refused)
                continue
            if option["type"] == "boolean":
                if not isinstance(intent.value, bool) or option["value"] == intent.value:
                    continue
            else:
                allowed = {v["value"] for v in option["options"]}
                if intent.value not in allowed:
                    if intent.required:
                        raise AcpProcessError(refused)
                    continue
                if option["value"] == intent.value:
                    continue
            try:
                await self._set_config(option, intent.value)
            except (AcpRpcError, TimeoutError) as exc:
                if intent.required:
                    raise AcpProcessError(f"{refused}: {exc}") from None
                logger.info(
                    "chat.initial_config_skipped session=%s option=%s: %s",
                    self.session_id,
                    option["id"],
                    exc,
                )

    def _match_config(self, intent: ConfigIntent) -> dict[str, Any] | None:
        options: list[dict[str, Any]] = self._timeline.state.get("config") or []
        if intent.option_id is not None:
            for opt in options:
                if opt["id"] == intent.option_id:
                    return opt
            return None
        for opt in options:
            if opt.get("category") == intent.category:
                return opt
        return None

    async def _set_config(self, option: dict[str, Any], value: str | bool) -> None:
        conn = self._require_conn()
        sid = self._acp_session_id
        if option["id"] == nz.MODE_CONFIG_ID:
            await conn.request("session/set_mode", {"sessionId": sid, "modeId": value}, CONFIG_TIMEOUT)
            self._replace_config_value(option["id"], value)
            return
        params: dict[str, Any] = {"sessionId": sid, "configId": option["id"], "value": value}
        if isinstance(value, bool):
            params["type"] = "boolean"
        result = await conn.request("session/set_config_option", params, CONFIG_TIMEOUT)
        options = nz.config_options(result.get("configOptions")) if isinstance(result, dict) else []
        if options:
            # Urgent: the client should see the new state before the result.
            self._timeline.patch_state(config=options, urgent=True)
        else:
            self._replace_config_value(option["id"], value)

    def _replace_config_value(self, option_id: str, value: Any) -> None:
        options = [
            {**opt, "value": value} if opt["id"] == option_id else opt
            for opt in self._timeline.state.get("config") or []
        ]
        self._timeline.patch_state(config=options, urgent=True)

    def _require_conn(self) -> AcpConnection:
        conn = self._conn
        if conn is None or not conn.alive or not self._acp_session_id:
            raise ChatCommandError("The agent is not running. Use Restart to start it again.")
        return conn

    def _cmd_prompt(self, cmd: dict[str, Any]) -> dict[str, Any]:
        text = cmd.get("text")
        text = text.strip() if isinstance(text, str) else ""
        images = self._validated_images(cmd.get("images"))
        mentions = self._validated_mentions(cmd.get("mentions"))
        if not text and not images:
            raise ChatCommandError("The message is empty")
        if len(text) > PROMPT_TEXT_MAX:
            raise ChatCommandError("The message is too long")
        if not images and text.lower() == f"/{LOGIN_COMMAND}" and self._sign_in.available:
            return self._cmd_login()
        if not images and text.lower() == f"/{CLEAR_COMMAND}" and CLEAR_COMMAND not in self._agent_commands:
            return self._cmd_clear()
        status = self._timeline.state.get("status")
        if status in ("error", "stopped"):
            raise ChatCommandError("The agent is not running. Use Restart to start it again.")
        # The user is back: their message goes out now, not a continue later.
        self._cancel_limit_wait()
        key = self._enqueue_or_send(text, images, mentions)
        return {"queued": key is not None, "queue_id": key}

    def _validated_images(self, raw: Any) -> list[dict[str, str]]:
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise ChatCommandError("Invalid images")
        if raw and not self._timeline.state.get("prompt_caps", {}).get("image"):
            raise ChatCommandError("This agent does not accept images")
        if len(raw) > IMAGES_MAX:
            raise ChatCommandError(f"Attach at most {IMAGES_MAX} images")
        images: list[dict[str, str]] = []
        for img in raw:
            if not isinstance(img, dict):
                raise ChatCommandError("Invalid image")
            mime = img.get("mime")
            data = img.get("data")
            if mime not in IMAGE_MIMES or not isinstance(data, str) or not data:
                raise ChatCommandError("Unsupported image type")
            if len(data) > IMAGE_B64_MAX:
                raise ChatCommandError("An image is too large")
            try:
                base64.b64decode(data, validate=True)
            except (binascii.Error, ValueError):
                raise ChatCommandError("An image is not valid base64") from None
            images.append({"mime": mime, "data": data})
        if sum(len(img["data"]) for img in images) > IMAGES_B64_TOTAL_MAX:
            raise ChatCommandError("The images are too large together")
        return images

    def _validated_mentions(self, raw: Any) -> list[_Mention]:
        """The mentioned paths that exist inside the session folder; any
        other one is dropped, as the text still names it."""
        if raw is None:
            return []
        if not isinstance(raw, list):
            raise ChatCommandError("Invalid mentions")
        if self._real_cwd is None:
            self._real_cwd = real_cwd(self._plan.cwd)
        root = self._real_cwd
        if root is None:
            return []
        mentions: list[_Mention] = []
        # Sliced first: each entry costs filesystem calls on the event loop,
        # so a long list must not get checked in full.
        for entry in raw[:MENTIONS_MAX]:
            mention = _resolve_mention(self._plan.cwd, root, entry)
            if mention is not None and all(m.path != mention.path for m in mentions):
                mentions.append(mention)
        return mentions

    def _enqueue_or_send(
        self, text: str, images: list[dict[str, str]], mentions: Sequence[_Mention] = ()
    ) -> str | None:
        busy = (
            not self._ready.is_set()
            or self._holding
            or self._own_turn_running()
            or self._external_turn
            or self._forking
            or (bool(self._queue) and not self._queue_held)
        )
        if not busy:
            self._start_prompt(text, images, mentions=mentions)
            return None
        if len(self._queue) >= QUEUE_MAX:
            raise ChatCommandError("Too many queued messages")
        key = self._next_id("q")
        queued = _QueuedPrompt(key, text, images, mentions=mentions)
        if self._queue_held:
            # The message the held ones wait for: it goes first.
            self._queue_held = False
            self._queue.insert(0, queued)
        else:
            self._queue.append(queued)
        self._publish_queue()
        if (
            self._ready.is_set()
            and not self._own_turn_running()
            and not self._external_turn
            and not self._forking
            and self._start_next_prompt()
        ):
            return None
        return key

    def _own_turn_running(self) -> bool:
        return self._handover or (self._turn_task is not None and not self._turn_task.done())

    def _start_queue_if_idle(self) -> None:
        alive = self._conn is not None and self._conn.alive
        if (
            alive
            and not self._stopping
            and self._ready.is_set()
            and not self._own_turn_running()
            and not self._external_turn
            and not self._forking
        ):
            self._start_next_prompt()

    def _public_queue(self) -> list[dict[str, Any]]:
        return [{"id": q.key, "text": q.text[:500], "images": len(q.images)} for q in self._queue]

    def _publish_queue(self) -> None:
        self._timeline.patch_state(
            queue=self._public_queue(), queue_held=self._queue_held, urgent=True
        )

    def _start_next_prompt(self) -> bool:
        if self._queue_held or self._holding or self._stopping:
            return False
        nxt = next((q for q in self._queue if not q.steering), None)
        if nxt is None or nxt.not_before is not None:
            return False
        self._queue.remove(nxt)
        self._publish_queue()
        self._start_prompt(nxt.text, nxt.images, mentions=nxt.mentions, mode=nxt.mode, auto=nxt.auto)
        return True

    def _start_prompt(
        self,
        text: str,
        images: list[dict[str, str]],
        *,
        mentions: Sequence[_Mention] = (),
        mode: str | None = None,
        auto: bool = False,
        joins_turn: bool = False,
    ) -> None:
        """``joins_turn``: the agent takes the message into a turn that it
        started by itself."""
        self._note_prompt_source(auto)
        self._interrupted = None
        self._queue_held = False
        self._turn_text = text
        self._close_streaming_items(keep_named=joins_turn)
        self._withdraw_latest_fork_point()
        self._show_user_message(text, images, mentions)
        blocks = self._prompt_blocks(text, images, mentions)
        self._clear_attention()
        if self._gate is not None:
            # The quiet window of the turn before must not alert during this
            # one: its UserPromptSubmit hook comes a moment after the prompt.
            self._gate.cancel()
        # This turn alerts at its own end.
        self._cancel_wake_timer()
        self._wake_tools.clear()
        self._alert_held = False
        self._foreground_idle = False
        self._timeline.patch_state(
            status="running",
            turn_started_at=_now_iso(),
            cancelling=False,
            prompt_suggestions=[],
            queue_held=False,
            urgent=True,
        )
        self._prompt_dispatched = False
        self._cancel_before_dispatch = False
        self._turn_stop = None
        self._turn_reopened = False
        self._turn_task = asyncio.create_task(
            self._run_turn(blocks, text, images, mode, mentions=mentions),
            name=f"chat-turn-{self.session_id}",
        )

    def _note_prompt_source(self, auto: bool) -> None:
        if not auto:
            # A message from the user, by any path: no continue may follow it.
            self._cancel_limit_wait()
        self._auto_continues = self._auto_continues + 1 if auto else 0

    def _show_user_message(
        self, text: str, images: list[dict[str, str]], mentions: Sequence[_Mention] = ()
    ) -> None:
        attachments: list[dict[str, Any]] = [{"kind": "image", "mime": img["mime"]} for img in images]
        attachments += [
            {"kind": "file", "name": m.path + "/" if m.is_dir else m.path} for m in mentions
        ]
        self._timeline.upsert(
            {
                "id": self._next_id("u"),
                "type": "user",
                "text": text,
                "attachments": attachments,
                "at": _now_iso(),
            }
        )

    def _prompt_blocks(
        self, text: str, images: list[dict[str, str]], mentions: Sequence[_Mention]
    ) -> list[dict[str, Any]]:
        return _prompt_blocks(text, images, mentions if self._plan.prompt_links else ())

    async def _switch_mode(self, mode: str) -> None:
        """Put the agent in ``mode`` for the message about to be sent."""
        option = self._match_config(ConfigIntent(mode, category="mode"))
        if option is None or option["type"] != "select" or option["value"] == mode:
            return
        refused = "Could not switch the mode, so the message was not sent."
        if mode not in {value["value"] for value in option["options"]}:
            raise ChatCommandError(refused)
        try:
            await self._set_config(option, mode)
        except (AcpRpcError, TimeoutError):
            raise ChatCommandError(refused) from None

    async def _run_turn(
        self,
        blocks: list[dict[str, Any]],
        text: str,
        images: list[dict[str, str]],
        mode: str | None = None,
        *,
        request: asyncio.Future[Any] | None = None,
        mentions: Sequence[_Mention] = (),
    ) -> None:
        """``request``: the steering prompt's answer, already on its way."""
        tl = self._timeline
        stop_reason: str | None = None
        reload = False
        # The agent answered the prompt with an error (rate limit, auth,
        # overload): the user has to act, the same as after a finished turn.
        failed = False
        auth_failed = False
        # The reset time of the usage limit that refused the prompt.
        limit: tuple[float, str | None] | None = None
        try:
            conn = self._require_conn()
            if request is None and self._presence_hold is None and self._plan.presence is not None:
                conflict = self._presence_conflict
                await self._hold_presence()
                if conflict and self._presence_hold is not None:
                    self._presence_stale = True
            # A new conversation or a restart replaced this one while the
            # lock was taken: the message must neither go out nor be queued.
            replaced = not self._ready.is_set()
            # Sending from the stale copy would overwrite the other app's turns.
            reload = (
                request is None
                and self._presence_stale
                and not self._cancel_before_dispatch
                and not replaced
            )
            if reload:
                pass
            elif self._cancel_before_dispatch or replaced:
                # Stopped before the prompt reached the agent: never send it.
                stop_reason = "cancelled"
            else:
                if mode is not None:
                    await self._switch_mode(mode)
                if self._cancel_before_dispatch or not self._ready.is_set():
                    # Stopped while the mode was switching: never send it.
                    stop_reason = "cancelled"
                else:
                    self._prompt_dispatched = True
                    try:
                        result = await (
                            request
                            if request is not None
                            else conn.request(
                                "session/prompt",
                                {"sessionId": self._acp_session_id, "prompt": blocks},
                            )
                        )
                    except (AcpRpcError, AcpProcessError):
                        if not self._superseded():
                            raise
                        # The steering prompt reports how the turn ends.
                        result = None
                    if isinstance(result, dict) and isinstance(result.get("stopReason"), str):
                        stop_reason = result["stopReason"]
                    else:
                        stop_reason = "end_turn"
        except asyncio.CancelledError:
            raise
        except ChatCommandError as exc:
            tl.upsert({"id": self._next_id("err"), "type": "error", "text": str(exc)})
        except AcpRpcError as exc:
            failed = True
            limit = _usage_limit_reset(exc)
            error_text = self._describe_rpc_error(exc)
            answer = tl.get(self._current_agent_item) if self._current_agent_item else None
            if answer is not None and (answer.get("text") or "").strip() == error_text.strip():
                # Codex streams a usage limit's message as an answer, then
                # fails the prompt with the same message.
                tl.remove(answer["id"])
            tl.upsert({"id": self._next_id("err"), "type": "error", "text": error_text})
            if exc.code == ERR_AUTH_REQUIRED and self._sign_in.available:
                auth_failed = True
                if self._ready.is_set():
                    # Not while a new conversation replaces this one.
                    self._auth_retry.append(
                        _QueuedPrompt(self._next_id("q"), text, images, mode=mode, mentions=mentions)
                    )
                    del self._auth_retry[:-QUEUE_MAX]
                self._sign_in.offer()
        except AcpProcessError as exc:
            if tl.state.get("status") != "error":
                tl.upsert({"id": self._next_id("err"), "type": "error", "text": str(exc)})
        finally:
            superseded = self._superseded()
            if not superseded:
                self._disarm_cancel_watchdog()
                self._close_streaming_items()
                self._resolve_all_requests_cancelled(keep_running_subagents=True)
                self._foreground_idle = False
                self._wake_grace_until = time.monotonic() + WAKE_GRACE_SECONDS
                # The answer ends the wait, even one it still reports.
                self._clear_retry()
        if superseded:
            # The same turn goes on under the steering prompt: its reply keeps
            # streaming, its requests stay open, and its end alerts once.
            self._has_turns = True
            return
        if reload:
            # Not ready until the reload: a prompt meanwhile must only queue,
            # never start on the process that is closing.
            self._ready.clear()
            tl.patch_state(status="starting", turn_started_at=None, cancelling=False, urgent=True)
            # Sent once the reloaded conversation is open (bootstrap drains the queue).
            self._queue.insert(
                0, _QueuedPrompt(self._next_id("q"), text, images, mode=mode, mentions=mentions)
            )
            self._publish_queue()
            self._reload_notice = True
            # A task of its own: the reload cancels a running turn, this one.
            task = asyncio.create_task(self._reload_conversation())
            self._command_tasks.add(task)
            task.add_done_callback(self._command_tasks.discard)
            return
        if stop_reason is not None:
            self._has_turns = True
            if stop_reason != "cancelled":
                self._restarts = 0
            if self._holding and (stop_reason != "cancelled" or tl.state.get("cancelling")):
                self._drop_exit_record()
        if stop_reason is not None and not auth_failed:
            self._sign_in.withdraw()
        if not auth_failed and not self._resume_pending:
            # The agent took a message again: the refused ones are stale.
            self._auth_retry.clear()
        if stop_reason == "cancelled":
            self._mark_running_tools("cancelled", subagents=False)
        self._close_asked_tools()
        if stop_reason and stop_reason != "end_turn":
            tl.upsert(
                {
                    "id": self._next_id("end"),
                    "type": "turn_end",
                    "stop_reason": stop_reason,
                    "text": STOP_REASON_TEXT.get(stop_reason, f"Stopped: {stop_reason}"),
                }
            )
        if not self._ready.is_set():
            # A new conversation or a restart took over: its bootstrap sends
            # the queue, never this process.
            return
        self._refresh_plan_usage()
        if stop_reason == "end_turn":
            self._mark_fork_point()
        alive = self._conn is not None and self._conn.alive
        # An error answering the user's own Stop is not news to them.
        cancelling = bool(tl.state.get("cancelling"))
        if alive and not self._stopping and self._resume_pending:
            # The turn's own alert goes out before the restart clears it.
            if failed and not cancelling:
                self._set_attention("turn_failed")
            elif stop_reason not in (None, "cancelled"):
                self._set_attention("turn_finished")
            self._resume_if_pending()
            return
        if (
            limit is not None
            and alive
            and not self._stopping
            and not cancelling
            and self._arm_limit_wait(*limit)
        ):
            # No alert: the user does not have to act. The continue reports
            # its own end.
            tl.patch_state(status="ready", turn_started_at=None, cancelling=False, urgent=True)
            self._settle_gate()
            return
        finished = not failed and stop_reason not in (None, "cancelled")
        if any(not q.steering for q in self._queue) and alive and not self._stopping:
            if finished and self._gate is not None and self._turn_stop is not None:
                # No alert between two prompts, but the gate must know what
                # this turn left behind: the next one may fire no hook.
                self._gate.note_stop(self._turn_stop)
            tl.patch_state(status="ready", turn_started_at=None, cancelling=False)
            self._start_next_prompt()
            return
        if finished and self._turn_reopened and alive and not self._stopping:
            # The agent already runs its next turn, which its own Stop hook
            # ends: the chat keeps showing a running turn, now the agent's own.
            self._external_turn = True
            self._self_turn = True
            tl.patch_state(turn_started_at=_now_iso(), cancelling=False, urgent=True)
            return
        tl.patch_state(status="ready" if alive else "error", turn_started_at=None, cancelling=False)
        # One frame: the turn's end and the work it left in flight (which the
        # gate reads from its Stop below), so the header never shows "Ready"
        # in between.
        try:
            if not alive or self._stopping:
                return
            if failed and not cancelling:
                self._settle_gate()
                self._set_attention("turn_failed")
            elif failed or stop_reason in (None, "cancelled"):
                self._settle_gate()
            elif self._gate is None:
                self._alert_turn_done()
            elif not self._hooks_live:
                self._set_attention("turn_finished")
            elif self._turn_stop is not None:
                # The Stop hook listed what the turn left behind: the gate
                # alerts once none of it is in flight.
                self._gate.handle(HookKind.STOP, self._turn_stop)
            else:
                # No Stop hook: it was lost, or the turn was a local command.
                self._gate.stop_lost()
        finally:
            tl.flush()

    def _superseded(self) -> bool:
        return asyncio.current_task() in self._superseded_turns

    async def _reload_conversation(self) -> None:
        """Open the conversation again in a new agent process (``session/load``)."""
        if self._stopping or self._restarting:
            return
        self._restarting = True
        try:
            await self._restart()
        except Exception:
            logger.exception("chat.reload_failed session=%s", self.session_id)
            self._fail_start("Could not open the conversation again. Use Restart to try again.")
        finally:
            self._restarting = False

    async def _cmd_cancel(self) -> dict[str, Any]:
        running = self._own_turn_running()
        if not running and self._external_turn:
            conn = self._conn
            if conn is None or not conn.alive or not self._acp_session_id:
                return {"cancelled": False}
            conn.notify("session/cancel", {"sessionId": self._acp_session_id})
            # ACP: a subagent that goes on keeps its requests.
            self._resolve_all_requests_cancelled(keep_running_subagents=True)
            if self._self_turn:
                # Nothing reports the end of an interrupted turn of the agent's
                # own (no Stop hook, no prompt answer), so it ends here.
                self._mark_running_tools("cancelled", subagents=False)
                self._settle_gate()
                self._drop_wake_turn()
                self._on_agent_busy(False)
            else:
                self._timeline.patch_state(cancelling=True, urgent=True)
                self._arm_external_watchdog()
            return {"cancelled": True}
        if not running:
            return {"cancelled": False}
        conn = self._conn
        if not self._prompt_dispatched:
            self._cancel_before_dispatch = True
        elif conn is not None and conn.alive and self._acp_session_id:
            conn.notify("session/cancel", {"sessionId": self._acp_session_id})
            self._arm_cancel_watchdog(conn)
        self._resolve_all_requests_cancelled(keep_running_subagents=True)
        self._timeline.patch_state(cancelling=True, urgent=True)
        return {"cancelled": True}

    def _arm_cancel_watchdog(self, conn: AcpConnection) -> None:
        """An agent that ignores session/cancel is stopped, so Restart can
        reopen the conversation instead of leaving the turn hanging."""
        if self._cancel_watchdog is not None:
            return
        turn = self._turn_task

        def fire() -> None:
            self._cancel_watchdog = None
            if (
                turn is self._turn_task
                and turn is not None
                and not turn.done()
                and conn is self._conn
                and conn.alive
                and not self._stopping
            ):
                logger.warning("chat.cancel_unanswered session=%s", self.session_id)
                self._cancel_forced = True
                asyncio.ensure_future(conn.close(grace=0.5))

        self._cancel_watchdog = asyncio.get_running_loop().call_later(CANCEL_GRACE, fire)

    def _disarm_cancel_watchdog(self) -> None:
        if self._cancel_watchdog is not None:
            self._cancel_watchdog.cancel()
            self._cancel_watchdog = None

    def _arm_external_watchdog(self) -> None:
        """A turn of another app that never reports its end after Stop (its
        app-server went away) must not hold this chat in "running"."""
        if self._cancel_watchdog is not None:
            return
        conn = self._conn

        def fire() -> None:
            self._cancel_watchdog = None
            if (
                self._external_turn
                and not self._stopping
                and conn is self._conn
                and conn is not None
                and conn.alive
            ):
                logger.warning("chat.external_cancel_unanswered session=%s", self.session_id)
                self._on_agent_busy(False)

        self._cancel_watchdog = asyncio.get_running_loop().call_later(CANCEL_GRACE, fire)

    async def _cmd_set_config(self, cmd: dict[str, Any]) -> dict[str, Any]:
        config_id = cmd.get("config_id")
        value = cmd.get("value")
        option = next(
            (o for o in self._timeline.state.get("config") or [] if o["id"] == config_id), None
        )
        if option is None:
            raise ChatCommandError("Unknown setting")
        if option["type"] == "boolean":
            if not isinstance(value, bool):
                raise ChatCommandError("Invalid value")
        elif not isinstance(value, str) or value not in {v["value"] for v in option["options"]}:
            raise ChatCommandError("Invalid value")
        self._require_conn()
        try:
            await self._set_config(option, value)
        except AcpRpcError as exc:
            raise ChatCommandError(self._describe_rpc_error(exc)) from None
        except TimeoutError:
            raise ChatCommandError("The agent did not answer in time") from None
        return {}

    def _cmd_respond(self, cmd: dict[str, Any]) -> dict[str, Any]:
        key = cmd.get("request_id")
        pending = self._requests.get(key) if isinstance(key, str) else None
        if pending is None or pending.future.done():
            raise ChatCommandError("This request was already answered")
        if pending.kind == "permission":
            option_id = cmd.get("option_id")
            options = pending.public.get("options") or []
            if not isinstance(option_id, str) or option_id not in {o["id"] for o in options}:
                raise ChatCommandError("Unknown option")
            self._select_option(pending, option_id)
            return {}
        action = cmd.get("action")
        if action == "accept":
            content, error = nz.coerce_form_values(pending.fields, cmd.get("values"))
            if error is not None:
                raise ChatCommandError(error)
            pending.future.set_result({"action": "accept", "content": content})
        elif action in ("decline", "cancel"):
            pending.future.set_result({"action": action})
        else:
            raise ChatCommandError("Unknown action")
        self._drop_request(pending.key)
        return {}

    def answer_request(self, request_id: str, choice: str) -> None:
        """Answer a plain tool permission with its option of kind ``choice``.

        Raises :class:`RequestGoneError` when the request is not pending, and
        :class:`ChatCommandError` when a notification cannot answer it.
        """
        pending = self._requests.get(request_id)
        if pending is None or pending.future.done():
            raise RequestGoneError("This request was already answered")
        option_id = pending.quick.get(choice) if pending.quick is not None else None
        if option_id is None:
            raise ChatCommandError("This request cannot be answered from a notification")
        self._select_option(pending, option_id)

    def _select_option(self, pending: _PendingRequest, option_id: str) -> None:
        pending.future.set_result({"outcome": {"outcome": "selected", "optionId": option_id}})
        self._drop_request(pending.key)

    def _cmd_dequeue(self, cmd: dict[str, Any]) -> dict[str, Any]:
        key = cmd.get("queue_id")
        if any(q.key == key and q.steering for q in self._queue):
            raise ChatCommandError("This message is being sent now")
        held = any(q.key == key and q.not_before is not None for q in self._queue)
        before = len(self._queue)
        self._queue = [q for q in self._queue if q.key != key]
        if len(self._queue) == before:
            raise ChatCommandError("This message was already sent")
        if not self._queue:
            self._queue_held = False
        self._publish_queue()
        if held:
            self._cancel_limit_wait()
            # The continue held the messages queued behind it.
            self._start_queue_if_idle()
        return {}

    def _arm_limit_wait(
        self, resets_at: float, limit_type: str | None, *, text: str = AUTO_CONTINUE_PROMPT
    ) -> bool:
        """Queue a continue for when the usage limit resets. False when the
        reset is too far away or the automatic continues ran out: the user
        has to act."""
        now = time.time()
        if resets_at - now > LIMIT_WAIT_MAX or self._auto_continues >= AUTO_CONTINUE_MAX:
            return False
        self._cancel_limit_wait()
        self._limit = (resets_at, limit_type)
        continues_at = max(resets_at, now) + LIMIT_WAIT_MARGIN
        entry = _QueuedPrompt(
            self._next_id("q"), text, [], not_before=continues_at, auto=True
        )
        self._queue.insert(0, entry)
        self._publish_queue()
        self._timeline.patch_state(
            limit_wait={
                "queue_id": entry.key,
                "resets_at": _iso(resets_at),
                "continues_at": _iso(continues_at),
                "limit_type": limit_type,
            },
            urgent=True,
        )
        self._limit_task = asyncio.create_task(
            self._release_after_reset(entry), name=f"chat-limit-{self.session_id}"
        )
        logger.info(
            "chat.limit_wait_armed session=%s type=%s in=%.0fs count=%d",
            self.session_id,
            limit_type,
            continues_at - now,
            self._auto_continues,
        )
        return True

    async def _release_after_reset(self, entry: _QueuedPrompt) -> None:
        while entry.not_before is not None:
            remaining = entry.not_before - time.time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(LIMIT_WAIT_TICK, remaining))
        if not any(q is entry for q in self._queue):
            return
        self._limit_task = None
        self._limit = None
        entry.not_before = None
        # The user knows this continue: the messages a restart held follow it.
        self._queue_held = False
        self._timeline.patch_state(limit_wait=None, queue_held=False, urgent=True)
        self._start_queue_if_idle()

    def _cancel_limit_wait(self) -> None:
        """Drop the continue that waits for a usage limit to reset."""
        self._limit = None
        if self._restored is not None:
            self._restored.limit_wait = None
        task, self._limit_task = self._limit_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        # A released continue that has not started yet goes too.
        if any(q.not_before is not None or q.auto for q in self._queue):
            self._queue = [q for q in self._queue if q.not_before is None and not q.auto]
            self._publish_queue()
        if self._timeline.state.get("limit_wait") is not None:
            self._timeline.patch_state(limit_wait=None, urgent=True)

    async def _cmd_steer(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Send a queued message into the running turn now (``_session/steering``)."""
        key = cmd.get("queue_id")
        queued = next((q for q in self._queue if q.key == key), None)
        if queued is None or queued.steering:
            raise ChatCommandError("This message was already sent")
        if queued.not_before is not None:
            raise ChatCommandError("This message waits for the usage limit to reset")
        if not self._ready.is_set():
            # The agent is starting: the message goes out once it is ready.
            return {"steered": False}
        if not self._own_turn_running() and not self._external_turn:
            # Idle: the queue sends it as the next prompt anyway.
            if self._queue_held:
                self._queue_held = False
                self._queue.remove(queued)
                self._queue.insert(0, queued)
            self._start_queue_if_idle()
            return {"steered": False}
        if self._external_turn and self._self_turn and not self._own_turn_running():
            # The adapter steers only a turn it got as a prompt. But a prompt
            # sent during a turn the agent started by itself joins that turn,
            # so the message goes out as one: this session's turn takes over.
            self._external_turn = False
            self._queue.remove(queued)
            self._publish_queue()
            self._start_prompt(
                queued.text,
                queued.images,
                mentions=queued.mentions,
                mode=queued.mode,
                auto=queued.auto,
                joins_turn=True,
            )
            return {"steered": True}
        if self._steer_by_prompt and self._own_turn_running():
            return await self._steer_with_prompt(queued)
        if not self._steering or self._steer_by_prompt:
            raise ChatCommandError("This agent cannot take a message during a turn")
        conn = self._require_conn()
        queued.steering = True
        failure: ChatCommandError | None = None
        result: Any = None
        try:
            result = await conn.request(
                STEER_METHOD,
                {
                    "sessionId": self._acp_session_id,
                    "prompt": self._prompt_blocks(queued.text, queued.images, queued.mentions),
                    "_meta": {"steering": {"idleBehavior": "promptRequired"}},
                },
                STEER_TIMEOUT,
            )
        except AcpRpcError as exc:
            failure = ChatCommandError(self._describe_rpc_error(exc))
        except TimeoutError:
            failure = ChatCommandError("The agent did not answer in time")
        finally:
            queued.steering = False
        if failure is not None:
            # The turn may have ended meanwhile and skipped this message.
            self._start_queue_if_idle()
            raise failure
        outcome = result.get("outcome") if isinstance(result, dict) else None
        if outcome == "injected":
            if queued in self._queue:
                self._queue.remove(queued)
                self._publish_queue()
            self._timeline.patch_state(prompt_suggestions=[])
            self._close_streaming_items(keep_named=True)
            self._show_user_message(queued.text, queued.images, queued.mentions)
            return {"steered": True}
        # The turn ended meanwhile: the message stays first in the queue.
        self._start_queue_if_idle()
        if outcome == "promptRequired":
            return {"steered": False}
        raise ChatCommandError("The agent could not take the message now")

    async def _steer_with_prompt(self, queued: _QueuedPrompt) -> dict[str, Any]:
        """Send now as a second ``session/prompt`` (``agy acp``).

        agy refuses it while the turn waits for a permission or a question.
        Otherwise the running turn ends quietly and the same turn (reply, open
        requests, timer, end alert) goes on as the new prompt's."""
        turn = self._turn_task
        if (
            turn is None
            or self._handover
            or not self._prompt_dispatched
            or self._timeline.state.get("cancelling")
        ):
            # The prompt is not out yet, another message is being handed
            # over, or the user stopped the turn: this one runs next from the queue.
            return {"steered": False}
        if self._requests:
            raise ChatCommandError("Answer the open request first, then send the message")
        conn = self._require_conn()
        queued.steering = True
        self._superseded_turns.add(turn)
        request = asyncio.ensure_future(
            conn.request(
                "session/prompt",
                {
                    "sessionId": self._acp_session_id,
                    "prompt": self._prompt_blocks(queued.text, queued.images, queued.mentions),
                },
            )
        )
        # Until the new prompt owns the turn, the session still reads as busy:
        # the old turn may already be over, and nothing else may start one.
        self._handover = True
        try:
            await asyncio.wait({request, turn}, timeout=STEER_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            self._superseded_turns.discard(turn)
            request.cancel()
            raise
        finally:
            queued.steering = False
            self._handover = False
        if not self._ready.is_set() or self._stopping or self._restarting:
            # A restart or a new conversation took over meanwhile.
            request.cancel()
            return {"steered": False}
        # Neither prompt answered in time: the new prompt is out, and the agent
        # takes prompts in order, so the turn goes on as the new prompt's.
        # Stop still ends it (the cancel watchdog closes an agent that hangs).
        refused = request.done() and not request.cancelled() and request.exception() is not None
        if refused and not turn.done():
            # The running turn goes on and the message stays in the queue.
            self._superseded_turns.discard(turn)
            exc = request.exception()
            if isinstance(exc, AcpRpcError):
                raise ChatCommandError(self._describe_rpc_error(exc))
            raise ChatCommandError("The agent could not take the message now")
        if refused:
            if self._conn is not conn or not conn.alive:
                # The agent exited: the message waits in the queue for Restart.
                return {"steered": False}
            # The turn ended as the agent refused the message: its end went
            # unreported, and the queue sends the message as the next prompt.
            if not self._start_next_prompt():
                self._timeline.patch_state(
                    status="ready", turn_started_at=None, cancelling=False, urgent=True
                )
            return {"steered": False}
        turn.add_done_callback(self._superseded_turns.discard)
        if queued in self._queue:
            self._queue.remove(queued)
            self._publish_queue()
        self._note_prompt_source(queued.auto)
        self._close_streaming_items()
        self._show_user_message(queued.text, queued.images, queued.mentions)
        self._turn_task = asyncio.create_task(
            self._run_turn(
                [], queued.text, queued.images, request=request, mentions=queued.mentions
            ),
            name=f"chat-turn-{self.session_id}",
        )
        if self._cancel_watchdog is not None:
            # Stop came during the handover: the watchdog follows the new turn.
            self._disarm_cancel_watchdog()
            self._arm_cancel_watchdog(conn)
        return {"steered": True}


    async def _cmd_restart(self) -> dict[str, Any]:
        if self._stopping:
            raise ChatCommandError("The session is closing")
        if self._restarting or (
            self._bootstrap_task is not None and not self._bootstrap_task.done()
        ):
            raise ChatCommandError("The agent is already starting")
        if self._conn is not None and self._conn.alive and self._timeline.state.get("status") != "error":
            raise ChatCommandError("The agent is running")
        # Set before the first await: a second Restart (double tap, another
        # client) must not spawn a second adapter that nothing would close.
        self._restarting = True
        self._cancel_limit_wait()
        # The user chose to open it again.
        self._restarts = 0
        try:
            await self._restart()
        finally:
            self._restarting = False
        return {}

    def _restore_config(self) -> None:
        """Queue the values in use for the next start: a new agent process
        starts with the agent's defaults. A start that failed before applying
        the launch choices keeps those instead."""
        if self._pending_config:
            return
        self._pending_config = self._current_config()

    def _current_config(self) -> list[ConfigIntent]:
        """The values in use, as the launch choices of a new agent process."""
        restored = [
            ConfigIntent(
                opt["value"],
                option_id=opt["id"],
                category=opt.get("category"),
                required=(
                    opt.get("category") in self._required_categories
                    or opt["id"] in self._required_option_ids
                ),
            )
            for opt in self._timeline.state.get("config") or []
            if isinstance(opt, dict)
            and "value" in opt
            and opt.get("id") not in self._plan.restore_skip_option_ids
        ]
        # A required option the agent no longer lists falls back to the
        # launch choice, which then fails closed if it cannot be applied.
        covered_categories = {i.category for i in restored if i.required and i.category}
        covered_ids = {i.option_id for i in restored if i.required and i.option_id}
        restored += [
            i for i in self._plan.initial_config
            if i.required
            and not (i.category and i.category in covered_categories)
            and not (i.option_id and i.option_id in covered_ids)
        ]
        return restored

    async def _restart(self) -> None:
        self._cancel_forced = False
        self._drop_exit_record()
        if self._turn_task is not None and not self._turn_task.done():
            self._turn_task.cancel()
        self._resolve_all_requests_cancelled()
        self._restore_config()
        if self._conn is not None:
            await self._conn.close(grace=0.5)
        load_id = self._acp_session_id or self._load_session_id
        # Before the first initialize the capabilities are unknown: keep the
        # resume intent (bootstrap fails clearly if the agent cannot load).
        can_load = load_id is not None and (
            bool(self._agent_caps.get("loadSession")) or not self._caps_known
        )
        self._ready.clear()
        if can_load:
            # The reload replays the conversation, plan included.
            self._timeline.reset()
            self._acp_message_ids.clear()
            # The reset dropped the "open in another app" notice: re-check.
            self._presence_conflict = False
            self._close_streaming_items()
            self._drop_consoles()
            self._timeline.patch_state(plan=[])
        else:
            # A new session: the answers shown are not in it.
            self._forget_fork_points()
        self._drop_start_error()
        self._timeline.patch_state(
            status="starting", error=None, requests=self._public_requests(), urgent=True
        )
        # A reload brings in what another app sent; a new session has no such past.
        self._presence_stale = False
        self._external_turn = False
        self._resumed_turn = False
        self._busy_before_ready = False
        self._disarm_cancel_watchdog()
        if not await self._spawn_with_install():
            return
        self._exit_reason = None
        self._clear_attention()
        self._bootstrap_task = asyncio.create_task(
            self._bootstrap(load_id=load_id if can_load else None),
            name=f"chat-bootstrap-{self.session_id}",
        )

    def _claim_new_conversation(self) -> None:
        if self._stopping:
            raise ChatCommandError("The session is closing")
        if self._restarting or (
            self._bootstrap_task is not None and not self._bootstrap_task.done()
        ):
            raise ChatCommandError("The agent is already starting")
        if self._forking:
            raise ChatCommandError("Wait for the fork to open, then try again.")
        # Set before the first await: a second request (double tap, another
        # client) must not spawn a second adapter that nothing would close.
        self._restarting = True
        # Nothing may start on the process that is closing: a message sent
        # from here on waits in the queue for the new conversation.
        self._ready.clear()
        self._cancel_limit_wait()
        self._auto_continues = 0
        self._restarts = 0
        self._drop_exit_record()
        self._restored = None
        self._interrupted = None
        self._turn_text = None
        self._queue_held = False
        self._queue.clear()
        self._publish_queue()
        self._auth_retry.clear()
        self._resume_pending = False
        self._initial_prompt = None
        # A message sent from now on queues, also from the error state.
        self._timeline.patch_state(
            status="starting", error=None, turn_started_at=None, cancelling=False, urgent=True
        )

    async def _cmd_new_conversation(self) -> dict[str, Any]:
        # handle_command claimed it already.
        try:
            await self._new_conversation()
        except Exception:
            self._fail_new_conversation()
            raise
        finally:
            self._restarting = False
        return {}

    def _cmd_clear(self) -> dict[str, Any]:
        """``/clear``: the same as ``new_conversation``, answered at once like
        a prompt."""
        self._claim_new_conversation()
        self._run_aside(self._clear_aside())
        return {"queued": False, "queue_id": None}

    async def _clear_aside(self) -> None:
        try:
            await self._new_conversation()
        except Exception:
            self._fail_new_conversation()
        finally:
            self._restarting = False

    def _fail_new_conversation(self) -> None:
        # Without this a failure halfway leaves the chat not ready, with no Restart.
        logger.exception("chat.new_conversation_failed session=%s", self.session_id)
        self._fail_start("Could not start a new conversation. Use Restart to try again.")

    async def _new_conversation(self) -> None:
        """Start an empty conversation in a new agent process.

        Not a second ``session/new`` on this process: some agents keep
        per-process state (the working folder, a bridge's session).

        Runs after ``_claim_new_conversation``."""
        self._cancel_forced = False
        self._disarm_cancel_watchdog()
        conn = self._conn
        turn = self._turn_task
        turn_running = turn is not None and not turn.done()
        if turn is not None and turn_running:
            if self._plan.shared_host:
                # Closing this process does not stop the turn in the other
                # app's server: it would go on changing the folder while the
                # new conversation starts. Wait for it to stop, as stop() does.
                await self._stop_own_turn()
            elif self._prompt_dispatched and conn is not None and conn.alive and self._acp_session_id:
                conn.notify("session/cancel", {"sessionId": self._acp_session_id})
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
        elif self._resumed_turn:
            await self._stop_own_turn()
        self._resolve_all_requests_cancelled()
        self._restore_config()
        if conn is not None:
            await conn.close(grace=CLOSE_TIMEOUT if turn_running else 0.5)
        if self._stopping:
            return
        stored = self._agent_caps.get("loadSession") and (
            self._has_turns or self._load_session_id is not None
        )
        self._release_presence()
        self._presence_conflict = False
        self._presence_stale = False
        self._reload_notice = False
        self._acp_session_id = None
        self._load_session_id = None
        self._has_turns = False
        self._external_turn = False
        self._self_turn = False
        self._resumed_turn = False
        self._busy_before_ready = False
        self._turn_stop = None
        self._turn_reopened = False
        self._last_tool_id = None
        self._last_agent_message_id = None
        self._last_thought_message_id = None
        self._last_user_message_id = None
        self._timeline.reset()
        self._acp_message_ids.clear()
        self._start_error_item = None
        self._close_streaming_items()
        self._drop_consoles()
        # The new conversation is no copy of anything.
        self._title_prefix = ""
        self._set_title(self._plan.title)
        self._timeline.patch_state(
            status="starting",
            error=None,
            acp_session_id=None,
            usage=None,
            plan=[],
            requests=self._public_requests(),
            turn_started_at=None,
            cancelling=False,
            background=None,
            prompt_suggestions=[],
            urgent=True,
        )
        # A message sent while the old process closed waits for the new conversation.
        self._publish_queue()
        # Always shown: after a ``/clear`` it is the only sign of what happened.
        self._timeline.upsert(
            {
                "id": self._next_id("n"),
                "type": "notice",
                "severity": "info",
                "title": "Started a new conversation",
                "text": (
                    f"{self._agent_title} keeps the previous one on your PC. To open it "
                    "again, use Continue a session in New session."
                    if stored
                    else ""
                ),
            }
        )
        if not await self._spawn_with_install():
            return
        self._exit_reason = None
        self._clear_attention()
        self._bootstrap_task = asyncio.create_task(
            self._bootstrap(load_id=None),
            name=f"chat-bootstrap-{self.session_id}",
        )

    async def _cmd_fork(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Copy the conversation into a new chat session: all of it, or up to
        the answer ``item_id`` names. This chat stays as it is.

        The copy ``session/fork`` opens on this chat's connection is closed at
        once: two processes must never write one conversation."""
        fork_state = self._timeline.state.get("fork") or {}
        if not fork_state.get("chat"):
            raise ChatCommandError(f"{self._agent_title} cannot fork a chat")
        item_id = cmd.get("item_id")
        if item_id is not None and not isinstance(item_id, str):
            raise ChatCommandError("Invalid item id")
        if self._stopping:
            raise ChatCommandError("The session is closing")
        status = self._timeline.state.get("status")
        if status in ("error", "stopped"):
            raise ChatCommandError("The agent is not running. Use Restart to start it again.")
        if self._forking:
            raise ChatCommandError("The fork is already being made")
        if self._late_fork is not None and not self._late_fork.done():
            raise ChatCommandError("The last fork is still being made. Try again in a moment.")
        if self._own_turn_running() or self._external_turn or status == "running":
            raise ChatCommandError(FORK_BUSY)
        if self._restarting or not self._ready.is_set():
            raise ChatCommandError("Wait for the chat to start, then try again.")
        conn = self._require_conn()
        source = self._acp_session_id
        meta: dict[str, Any] | None = None
        answer: str | None = None
        if item_id is not None:
            if not fork_state.get("at_answer"):
                raise ChatCommandError(f"{self._agent_title} can only fork the whole chat")
            item = self._timeline.get(item_id)
            if item is None or not item.get("fork_point"):
                raise ChatCommandError(fk.STALE_POINT)
            if self._plan.fork_at_answer:
                message_id = self._acp_message_ids.get(item_id)
                if message_id is None:
                    raise ChatCommandError(fk.STALE_POINT)
                answer = fk.answer_fingerprint(item.get("text") or "")
                meta = fk.fork_point_meta(message_id, answer, self._answer_occurrence(item_id, answer))
            else:
                # The agent copies the whole conversation: only the answer it
                # ends with keeps this promise.
                latest = self._turn_answer()
                if latest is None or latest["id"] != item_id:
                    # Something came after it (a late update): drop the button.
                    self._withdraw_latest_fork_point()
                    raise ChatCommandError(fk.STALE_POINT)
        elif not self._has_turns and self._load_session_id is None:
            raise ChatCommandError("Send a message first: there is nothing to fork yet.")
        params: dict[str, Any] = {"sessionId": source, "cwd": self._plan.cwd, "mcpServers": []}
        if self._plan.additional_dirs and self._session_cap("additionalDirectories"):
            params["additionalDirectories"] = list(self._plan.additional_dirs)
        if meta is not None:
            params["_meta"] = meta
        self._forking = True
        started = time.monotonic()
        # The client waits for the result: past FORK_TIMEOUT it gets an
        # error, and the copy the agent still makes is closed when it comes.
        request = asyncio.ensure_future(
            self._fork_aside(params)
            if self._plan.fork_aside
            else conn.request("session/fork", params, fk.FORK_LATE_TIMEOUT)
        )
        try:
            try:
                result = await asyncio.wait_for(asyncio.shield(request), fk.FORK_TIMEOUT)
            except AcpRpcError as exc:
                if meta is not None and exc.code == ERR_INVALID_PARAMS:
                    raise ChatCommandError(fk.STALE_POINT) from None
                raise ChatCommandError(self._describe_rpc_error(exc)) from None
            except AcpProcessError as exc:
                raise ChatCommandError(str(exc) or "The agent stopped") from None
            except (TimeoutError, asyncio.CancelledError) as exc:
                self._late_fork = request
                request.add_done_callback(functools.partial(self._close_late_fork, conn))
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise ChatCommandError(
                    "The agent did not make the fork in time. A copy may still appear in Continue a session in New session."
                ) from None
            fork_id = result.get("sessionId") if isinstance(result, dict) else None
            if not isinstance(fork_id, str) or not nz.is_valid_chat_resume_id(fork_id) or fork_id == source:
                raise ChatCommandError("The agent did not return the forked session")
            forked = time.monotonic()
            if self._plan.fork_aside:
                await self._close_fork_process()
            else:
                await self._close_fork_copy(conn, fork_id)
            logger.info(
                "chat.forked session=%s at_answer=%s fork_ms=%d close_ms=%d",
                self.session_id,
                item_id is not None,
                (forked - started) * 1000,
                (time.monotonic() - forked) * 1000,
            )
            if self._plan.after_fork is not None and source is not None:
                try:
                    await asyncio.to_thread(self._plan.after_fork, source, fork_id)
                except Exception:
                    logger.warning("chat.after_fork_failed session=%s", self.session_id, exc_info=True)
            assert self._fork_opener is not None
            # Shielded: a Stop of this chat must not cancel the new one halfway
            # (a spawned adapter the session manager never registered).
            opening = asyncio.ensure_future(self._fork_opener(fork_id, answer, self._current_config()))
            opening.add_done_callback(_retrieve_exception)
            try:
                row = await asyncio.shield(opening)
            except Exception as exc:
                logger.warning("chat.fork_open_failed session=%s: %s", self.session_id, exc)
                detail = str(exc).strip().rstrip(".") or "The new chat did not open"
                raise ChatCommandError(
                    f"{detail}. {self._agent_title} saved the copy on your PC: "
                    "open it with Continue a session in New session."
                ) from None
            # The row too: the client opens the chat before its session list
            # may have the new session.
            return {"session_id": row.get("session_id"), "session": row}
        finally:
            self._forking = False
            if self._late_fork is not request:
                await self._close_fork_process()
            self._start_queue_if_idle()

    async def _fork_aside(self, params: dict[str, Any]) -> Any:
        """``session/fork`` in a new process of this chat's agent. Its thread
        lock goes when the process exits, so the new chat can open the fork."""
        async def refuse(method: str, params: Any) -> Any:
            raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"{method} is not handled while forking")

        def make_conn(env: Mapping[str, str]) -> AcpConnection:
            conn = AcpConnection(
                self._plan.argv,
                cwd=self._plan.process_cwd or os.path.expanduser("~"),
                env=dict(env),
                on_notification=lambda method, params: None,
                on_request=refuse,
                on_exit=lambda returncode: None,
                name=f"acp-fork-{self.session_id}",
                min_grace=self._plan.min_close_grace,
            )
            self._fork_conn = conn
            return conn

        conn, _init = await open_with_key(
            make_conn,
            self._process_env(),
            self._initialize,
            self._plan.authenticate,
            in_env=self._key_in_env and self._plan.authenticate is not None,
            allow_env=self._plan.key_env_fallback,
        )
        return await conn.request("session/fork", params, fk.FORK_LATE_TIMEOUT)

    async def _close_fork_process(self, *, force: bool = False) -> None:
        conn, self._fork_conn = self._fork_conn, None
        if conn is not None:
            await conn.close(grace=0.5, force=force)

    async def _close_fork_copy(self, conn: AcpConnection, fork_id: str) -> None:
        try:
            await conn.request("session/close", {"sessionId": fork_id}, CLOSE_TIMEOUT)
        except (AcpRpcError, AcpProcessError, TimeoutError) as exc:
            logger.warning("chat.fork_close_failed session=%s: %s", self.session_id, exc)

    def _close_late_fork(self, conn: AcpConnection, request: asyncio.Future[Any]) -> None:
        """Close the copy of a ``session/fork`` that answered after its command gave up."""
        if self._late_fork is request:
            self._late_fork = None
        if self._plan.fork_aside:
            # Whatever came of it: a fork it made stays saved on the PC.
            self._run_aside(self._close_fork_process())
            return
        if request.cancelled() or request.exception() is not None:
            return
        result = request.result()
        fork_id = result.get("sessionId") if isinstance(result, dict) else None
        if not isinstance(fork_id, str) or not fork_id or not conn.alive or self._stopping:
            return
        logger.info("chat.fork_late_close session=%s", self.session_id)
        self._run_aside(self._close_fork_copy(conn, fork_id))

    def _answer_occurrence(self, item_id: str, fingerprint: str) -> int:
        """How many agent messages up to ``item_id`` have its text, itself included."""
        count = 0
        for item in self._timeline.items():
            if item.get("type") == "agent" and fk.answer_fingerprint(item.get("text") or "") == fingerprint:
                count += 1
            if item["id"] == item_id:
                break
        return max(count, 1)

    def _turn_answer(self) -> dict[str, Any] | None:
        """The agent message that ends the turn so far: the last item of the
        main flow since the user's message, when it is an agent message. A
        message that more work follows is not an answer (Focus view folds it)."""
        for item in self._timeline.items_reversed():
            kind = item.get("type")
            if kind == "agent":
                return item
            if kind in ("user", "turn_end"):
                return None
            if kind == "tool":
                owner = item.get("subagent_id")
                if isinstance(owner, str) and item["id"].startswith(f"{owner}:"):
                    # A subagent's own tool call, shown in its card.
                    continue
                return None
            if kind == "thought" or (kind == "subagent" and item.get("parent_subagent_id") is None):
                return None
        return None

    def _mark_fork_point(self, *, unless: str | None = None) -> None:
        """Offer the answer that ended a turn as a fork point; ``unless`` is
        an answer that ended an earlier turn.

        An agent that does not read the fork point copies the whole
        conversation, so only the latest answer is one: the mark moves to it."""
        if not (self._timeline.state.get("fork") or {}).get("at_answer"):
            return
        item = self._turn_answer()
        if (
            item is None
            or item["id"] == unless
            or (self._plan.fork_at_answer and item["id"] not in self._acp_message_ids)
            or item.get("fork_point")
        ):
            return
        if not self._plan.fork_at_answer:
            self._withdraw_latest_fork_point()
            self._latest_fork_point = item["id"]
        item["fork_point"] = True
        self._timeline.touch(item["id"])

    def _withdraw_latest_fork_point(self) -> None:
        """A turn starts: for an agent that copies the whole conversation, the
        answer before it no longer ends that copy."""
        item_id, self._latest_fork_point = self._latest_fork_point, None
        item = self._timeline.get(item_id) if item_id is not None else None
        if item is not None and item.pop("fork_point", None) is not None:
            self._timeline.touch(item["id"])

    def _forget_fork_points(self) -> None:
        """The agent session changed under the items shown: none of them is
        in the new one."""
        self._acp_message_ids.clear()
        self._latest_fork_point = None
        for item in self._timeline.items():
            if item.pop("fork_point", None) is not None:
                self._timeline.touch(item["id"])

    def _check_fork_replay(self) -> None:
        """A fork that does not end with the chosen answer says so: an agent
        that ignored the fork point copied more of the conversation."""
        expected, self._fork_answer = self._fork_answer, None
        if expected is None:
            return
        last = next(
            (item for item in self._timeline.items_reversed() if item.get("type") == "agent"), None
        )
        if last is not None and fk.answer_fingerprint(last.get("text") or "") == expected:
            return
        logger.warning("chat.fork_mismatch session=%s", self.session_id)
        self._timeline.upsert(
            {
                "id": self._next_id("n"),
                "type": "notice",
                "severity": "warning",
                "title": "The fork may hold more of the conversation than you chose",
                "text": "It does not end with the answer you picked. Read its last messages before you go on.",
            }
        )

    async def _cmd_sign_in(self, cmd: dict[str, Any]) -> dict[str, Any]:
        if self._stopping:
            raise ChatCommandError("The session is closing")
        action = cmd.get("action")
        try:
            if action == "start":
                await self._sign_in.start(cmd.get("method"))
            elif action == "submit":
                await self._sign_in.submit(cmd.get("value"))
            elif action == "cancel":
                self._sign_in.cancel()
            else:
                raise ChatCommandError("Unknown action")
        except SignInError as exc:
            raise ChatCommandError(str(exc)) from None
        return {}

    def _cmd_login(self) -> dict[str, Any]:
        """``/login``: the agents' own command needs their terminal app, so
        the chat runs its sign-in instead."""
        if self._stopping:
            raise ChatCommandError("The session is closing")
        if self._own_turn_running() or self._external_turn:
            raise ChatCommandError("Wait for the current turn to end, or stop it, then sign in.")
        self._run_aside(self._sign_in.open())
        return {"queued": False, "queue_id": None}

    def _with_own_commands(self, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
        own = list(commands)
        if CLEAR_COMMAND not in self._agent_commands:
            own.append(
                {
                    "name": CLEAR_COMMAND,
                    "description": "Start a new conversation with the same settings",
                    "hint": None,
                }
            )
        if not self._sign_in.available:
            return own
        return [
            *(c for c in own if c.get("name") != LOGIN_COMMAND),
            {
                "name": LOGIN_COMMAND,
                "description": f"Sign in to {self._agent_title} on your PC",
                "hint": None,
            },
        ]

    def _on_signed_in(self) -> None:
        self._run_aside(self._resume_after_sign_in())

    async def _resume_after_sign_in(self) -> None:
        """Start the agent again so it reads the new login, then send the
        messages it refused."""
        if self._stopping:
            return
        if self._restarting or self._own_turn_running() or self._external_turn:
            # Done once the session is idle again (_resume_if_pending).
            self._resume_pending = True
            return
        # Shown once the agent is back: a reload replays the conversation first.
        self._signed_in_notice = True
        self._restarting = True
        self._cancel_limit_wait()
        # A message sent meanwhile must only queue, never start on the
        # process that is closing (bootstrap sends the queue).
        self._ready.clear()
        self._timeline.patch_state(
            status="starting", turn_started_at=None, cancelling=False, urgent=True
        )
        try:
            bootstrap = self._bootstrap_task
            if bootstrap is not None and not bootstrap.done():
                bootstrap.cancel()
                await asyncio.gather(bootstrap, return_exceptions=True)
            if self._load_session_id is None and not self._has_turns:
                # The agent stored nothing yet: start a new session instead
                # of opening an empty one.
                self._acp_session_id = None
            retry, self._auth_retry = self._auth_retry, []
            # Within the queue's own limit.
            retry = retry[len(retry) - max(0, QUEUE_MAX - len(self._queue)):]
            if retry:
                self._queue[:0] = retry
                self._publish_queue()
            await self._restart()
        except Exception:
            logger.exception("chat.sign_in_restart_failed session=%s", self.session_id)
            self._fail_start("Could not start the agent again. Use Restart to try again.")
        finally:
            self._restarting = False

    def _resume_if_pending(self) -> bool:
        """Run the restart a sign-in left for later, once nothing else runs.
        True when it started: the restarted agent sends the queue."""
        if not self._resume_pending or self._stopping:
            return False
        self._resume_pending = False
        self._run_aside(self._resume_after_sign_in())
        return True

    def _show_signed_in(self) -> None:
        self._timeline.upsert(
            {
                "id": self._next_id("n"),
                "type": "notice",
                "severity": "info",
                "title": f"Signed in to {self._agent_title}",
                "text": "",
            }
        )

    def _run_aside(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._command_tasks.add(task)
        task.add_done_callback(self._command_tasks.discard)

    def _on_notification(self, method: str, params: Any) -> None:
        if method == AUTH_STATUS_METHOD and isinstance(params, dict):
            status = params.get("authStatus")
            kind = status.get("kind") if isinstance(status, dict) else None
            if kind == "none":
                self._sign_in.offer()
            elif isinstance(kind, str):
                self._sign_in.withdraw()
            return
        if method == QUOTA_STATUS_UPDATE_METHOD:
            if self._reports_plan_usage():
                self._show_plan_usage(params, next(self._plan_usage_arrivals))
            return
        if method == cx.UPDATE_TODOS and isinstance(params, dict):
            # Cursor documents it as a notification; today it is a request.
            self._timeline.patch_state(plan=self._todos.apply(params))
            return
        if wk.method_is(method, wk.OPENCODE_CHILD_UPDATE):
            self._on_child_update(params)
            return
        if wk.method_is(method, wk.COPILOT_SESSION_EVENT):
            self._on_copilot_event(params)
            return
        if method != "session/update" or not isinstance(params, dict):
            return
        sid = params.get("sessionId")
        update = params.get("update")
        if self._acp_session_id is not None and sid != self._acp_session_id:
            child = self._subagents.get(sid)
            if child is not None and isinstance(update, dict):
                self._apply_subagent_update(child, update)
            return
        if isinstance(update, dict):
            self._note_wake_update(update)
            self._note_resumed_update(update)
            self._apply_update(update)

    def _apply_update(self, update: dict[str, Any]) -> None:
        tl = self._timeline
        kind = update.get("sessionUpdate")
        if kind == "session_info_update":
            busy = nz.thread_busy(update)
            if busy is not None:
                self._on_agent_busy(busy, finished=nz.thread_idle(update))
        if kind == "agent_message_chunk":
            self._append_message("agent", update)
        elif kind == "agent_thought_chunk":
            self._append_message("thought", update)
        elif kind == "user_message_chunk":
            self._append_user_chunk(update)
        elif kind in ("tool_call", "tool_call_update"):
            # The agent's own record of a decision request: its request card
            # shows it, so it never becomes a tool card of its own.
            if not self._is_decision_tool(update.get("toolCallId")):
                self._apply_tool_update(update, create=kind == "tool_call")
                if tl.state.get("status") == "loading":
                    self._show_stored_plan(update)
        elif kind == "plan":
            tl.patch_state(plan=nz.plan_entries(update.get("entries")))
        elif kind == "available_commands_update":
            commands = nz.commands(update.get("availableCommands"))
            self._agent_commands = {str(c.get("name")) for c in commands}
            tl.patch_state(commands=self._with_own_commands(commands))
        elif kind == "current_mode_update":
            mode = update.get("currentModeId")
            if isinstance(mode, str):
                self._sync_mode(mode)
        elif kind == "config_option_update":
            options = nz.config_options(update.get("configOptions"))
            if options:
                self._uses_modes = False
                tl.patch_state(config=options)
        elif kind == "session_info_update":
            if "title" in update:
                title = update.get("title")
                self._set_title(title if isinstance(title, str) and title.strip() else None)
            present, retry = nz.retry_status(update, wk.OPENCODE_RETRY_META)
            if present:
                self._set_retry(retry)
        elif kind == "usage_update":
            usage = nz.usage(update)
            if usage is not None:
                previous = tl.state.get("usage")
                if usage["cost"] is None and isinstance(previous, dict):
                    # Cost is optional per update; keep the last known one.
                    usage["cost"] = previous.get("cost")
                tl.patch_state(usage=usage)
        elif kind == "notice":
            title = update.get("title")
            if isinstance(title, str) and title.strip():
                severity = update.get("severity")
                item_id = self._next_id("n")
                tl.upsert(
                    {
                        "id": item_id,
                        "type": "notice",
                        "severity": severity if isinstance(severity, str) else "info",
                        "title": title[:300],
                        "text": (update.get("description") or "")[:2000]
                        if isinstance(update.get("description"), str)
                        else "",
                    }
                )
                other_model = _MODEL_NOTE.match(title.strip())
                if other_model is not None:
                    self._model_note = (item_id, other_model[1])
                    self._drop_model_note()
        elif kind in sa.LIFECYCLE_UPDATES:
            self._apply_subagent_lifecycle(self._acp_session_id, update)
        elif kind == sa.SESSION_MESSAGE:
            self._apply_session_message(update)
        elif kind == "prompt_suggestions_update":
            suggestions = nz.prompt_suggestions(update.get("suggestions"))
            if suggestions is None:
                return
            if suggestions and tl.state.get("status") in ("starting", "loading", "error", "stopped"):
                # Not a prediction for the conversation the user sees now.
                return
            tl.patch_state(prompt_suggestions=suggestions)
        elif kind == "compaction_update":
            self._apply_compaction(update)
        elif kind == "compaction_summary_chunk":
            cid = update.get("compactionId")
            part = nz.content_block_part(update.get("content"))
            if isinstance(cid, str) and part and part.get("type") == "text":
                item = tl.get(f"cmp-{cid}")
                if item is not None:
                    tl.append_text(item["id"], part["text"])

    def _on_agent_busy(self, busy: bool, *, self_started: bool = False, finished: bool = False) -> None:
        """A turn this session did not start (another client of a shared
        host, or with ``self_started`` the agent itself): show it as running,
        and hold queued messages until it ends. ``finished``: the turn ended
        by itself (not a Stop, an error or a watchdog), so its answer is a
        fork point."""
        if not self._ready.is_set():
            # Joining a session while another app's turn runs.
            self._busy_before_ready = busy
            if not busy:
                self._resumed_turn = False
            return
        if self._own_turn_running():
            return
        tl = self._timeline
        if busy and not self._external_turn:
            other_app = not self_started and not self._resumed_turn
            if other_app:
                # The user went on from another app: no continue may follow.
                self._cancel_limit_wait()
                self._interrupted = None
                self._queue_held = False
            before = self._turn_answer()
            self._external_floor_id = before["id"] if before is not None else None
            self._withdraw_latest_fork_point()
            self._external_turn = True
            self._self_turn = self_started
            self._close_streaming_items()
            if other_app:
                tl.upsert(
                    {
                        "id": self._next_id("n"),
                        "type": "notice",
                        "severity": "info",
                        "title": "Message sent from another app on your PC",
                        "text": "",
                    }
                )
            tl.patch_state(
                status="running",
                turn_started_at=_now_iso(),
                cancelling=False,
                prompt_suggestions=[],
                queue_held=self._queue_held,
                urgent=True,
            )
        elif not busy and self._external_turn:
            stopped = bool(tl.state.get("cancelling"))
            if finished and not stopped:
                self._mark_fork_point(unless=self._external_floor_id)
            resumed, self._resumed_turn = self._resumed_turn, False
            if resumed and finished:
                self._restarts = 0
            if self._holding and (finished or stopped):
                self._drop_exit_record()
            self._external_floor_id = None
            self._external_turn = False
            self._disarm_cancel_watchdog()
            self._close_streaming_items()
            tl.patch_state(status="ready", turn_started_at=None, cancelling=False, urgent=True)
            self._refresh_plan_usage()
            if self._resume_if_pending():
                return
            if self._queue and self._start_next_prompt():
                return
            if resumed and not stopped and not self._stopping:
                self._set_attention("turn_finished" if finished else "turn_failed")

    def _in_self_turn(self) -> bool:
        return self._external_turn and self._self_turn and not self._own_turn_running()

    def _note_wake_update(self, update: dict[str, Any]) -> None:
        """A content update while no turn runs: the agent woke by itself
        (a finished background task), so the chat shows a turn of its own,
        which the user can stop and which alerts at its end."""
        if not self._wakes:
            return
        if update.get("sessionUpdate") not in wk.CONTENT_UPDATES and not _starts_retry(update):
            return
        if not self._in_self_turn():
            if time.monotonic() < self._wake_grace_until or not self._start_self_turn():
                return
        tool_id = update.get("toolCallId")
        if isinstance(tool_id, str) and tool_id:
            self._wake_tools.add(tool_id)
        self._wake_last_update = time.monotonic()
        self._arm_wake_timer()

    def _note_resumed_update(self, update: dict[str, Any]) -> None:
        """Codex does not report on load that a turn still runs in its shared
        app-server. Its output shows it: the restart cut nothing after all."""
        if (
            self._interrupted != "unsure"
            or update.get("sessionUpdate") not in wk.CONTENT_UPDATES
            or not self._ready.is_set()
            or self._stopping
            or self._own_turn_running()
            or self._external_turn
        ):
            return
        self._interrupted = None
        if self._interruption_id is not None:
            self._timeline.remove(self._interruption_id)
        if self._attention in ("turn_finished", "turn_failed"):
            self._clear_attention()
        self._queue_held = False
        self._resumed_turn = True
        self._on_agent_busy(True)

    def _start_self_turn(self) -> bool:
        if (
            not self._ready.is_set()
            or self._stopping
            or self._own_turn_running()
            or self._external_turn
            or self._timeline.state.get("status") != "ready"
        ):
            # Not while the session opens or replays (``loading``), and
            # never over a turn that already runs.
            return False
        if self._attention in ("turn_finished", "turn_failed"):
            # The agent works again, and this turn alerts at its own end.
            self._clear_attention()
        self._cancel_wake_timer()
        self._wake_tools.clear()
        self._wake_last_update = time.monotonic()
        self._wake_turn_signalled = False
        self._on_agent_busy(True, self_started=True)
        return True

    def _end_self_turn(self) -> None:
        self._cancel_wake_timer()
        self._wake_tools.clear()
        self._foreground_idle = False
        # The next queued message starts now and reports its own end.
        queued = any(not q.steering for q in self._queue) and not self._queue_held
        self._on_agent_busy(False, finished=True)
        if not queued and self._timeline.state.get("status") == "ready":
            self._alert_turn_done()

    def _drop_wake_turn(self) -> None:
        """The user stopped the self turn: it ends with no alert, and its
        trailing updates must not start another one."""
        self._cancel_wake_timer()
        self._wake_tools.clear()
        self._alert_held = False
        self._foreground_idle = False
        self._wake_grace_until = time.monotonic() + WAKE_GRACE_SECONDS

    def _alert_turn_done(self) -> None:
        if self._children:
            # The parent wakes when its subagents end: that turn alerts.
            self._alert_held = True
            return
        self._alert_held = False
        self._set_attention("turn_finished")

    def _arm_wake_timer(self) -> None:
        delay = WAKE_QUIET_SECONDS
        if self._wake_turn_signalled and self._in_self_turn():
            # ``session.idle`` ends it: a long silent model turn stays open.
            delay = WAKE_MAX_SILENT_SECONDS
        # A model-retry wait is no quiet: the turn goes on after the retry.
        delay = max(delay, self._retry_left() + WAKE_QUIET_SECONDS)
        self._cancel_wake_timer()
        self._wake_timer = asyncio.get_running_loop().call_later(delay, self._on_wake_quiet)

    def _cancel_wake_timer(self) -> None:
        if self._wake_timer is not None:
            self._wake_timer.cancel()
            self._wake_timer = None

    def _on_wake_quiet(self) -> None:
        self._wake_timer = None
        if self._stopping:
            return
        if self._in_self_turn():
            silent = time.monotonic() - self._wake_last_update >= WAKE_MAX_SILENT_SECONDS
            busy = self._wake_tool_running() or (
                self._wake_turn_signalled and self._copilot_events
            )
            if self._requests or (busy and not silent) or self._timeline.state.get("retry") is not None:
                self._arm_wake_timer()
            else:
                self._end_self_turn()
        elif (
            self._alert_held
            and not self._children
            and not self._external_turn
            and self._timeline.state.get("status") == "ready"
        ):
            # The subagents ended and the parent did not wake.
            self._alert_turn_done()

    def _wake_tool_running(self) -> bool:
        for tool_id in self._wake_tools:
            item = self._timeline.get(tool_id)
            if item is not None and item.get("status") not in nz.TERMINAL_TOOL_STATUSES:
                return True
        return False

    def _set_retry(self, retry: dict[str, Any] | None) -> None:
        """Show the agent's model-retry wait (``retry`` state) in place of
        "Working", or clear it (``None``). Only inside a running turn: the
        wait belongs to one."""
        if retry is None or self._timeline.state.get("status") != "running":
            self._clear_retry()
            return
        if self._retry_timer is not None:
            self._retry_timer.cancel()
        self._timeline.patch_state(retry=retry, urgent=True)
        self._retry_timer = asyncio.get_running_loop().call_later(
            self._retry_left() + RETRY_STALE_SECONDS, self._clear_retry
        )
        if self._in_self_turn():
            # The agent still works on the turn it woke for.
            self._wake_last_update = time.monotonic()
            self._arm_wake_timer()

    def _clear_retry(self) -> None:
        if self._retry_timer is not None:
            self._retry_timer.cancel()
            self._retry_timer = None
        if self._timeline.state.get("retry") is not None:
            self._timeline.patch_state(retry=None, urgent=True)

    def _retry_left(self) -> float:
        """Seconds until the shown retry wait's next attempt (0 for none)."""
        retry = self._timeline.state.get("retry")
        if not isinstance(retry, dict):
            return 0.0
        retry_at = retry.get("retry_at")
        if not isinstance(retry_at, str):
            return 0.0
        try:
            left = datetime.fromisoformat(retry_at).timestamp() - time.time()
        except ValueError:
            return 0.0
        return min(max(left, 0.0), RETRY_HOLD_MAX_SECONDS)

    def _reset_wake(self) -> None:
        """No agent process runs the conversation now (a restart, a new
        conversation, an exit): what it had in flight is void."""
        self._cancel_wake_timer()
        self._wake_tools.clear()
        self._children.clear()
        self._alert_held = False
        self._foreground_idle = False

    def _on_child_update(self, params: Any) -> None:
        """OpenCode reports a subagent (``opencode/session/child_update``).
        While any runs, the chat reads "Working in background" and the
        finished turn's alert waits."""
        if (
            not self._wakes
            or not self._ready.is_set()
            or self._stopping
            or self._timeline.state.get("status") not in _ACTIVITY_BY_STATUS
        ):
            return
        child = wk.child_update(params, self._acp_session_id)
        if child is None:
            return
        if child.update is not None:
            self._apply_update(child.update)
            return
        if child.status in wk.CHILD_RUNNING:
            if child.child_id in self._children:
                return
            self._children[child.child_id] = child.title
        elif child.child_id in self._children:
            del self._children[child.child_id]
        else:
            return
        self._publish_activity()
        if not self._children and self._alert_held and not self._external_turn:
            # The parent wakes to read the results: that turn alerts at its
            # end, or this window does when no turn comes.
            self._arm_wake_timer()

    def _apply_subagent_update(self, child: sa.Subagent, update: dict[str, Any]) -> None:
        """An update of an announced subagent session. Only what its card
        needs is kept: its tool calls (tool items of their own), its
        checklist, its own subagents and its messages. Its text stays out of
        the timeline: the card shows its answer when it ends."""
        kind = update.get("sessionUpdate")
        if kind in sa.TOOL_UPDATES:
            if self._is_decision_tool(update.get("toolCallId")):
                return
            projected = sa.child_tool_update(child, update)
            if projected is not None:
                if kind == "tool_call":
                    self._subagents.note_tool(child)
                self._apply_tool_update(projected, create=kind == "tool_call", subagent=child)
        elif kind == "plan":
            # The child's checklist, never the chat's plan.
            child.plan = nz.plan_entries(update.get("entries"))
            self._show_subagent(child, urgent=False)
        elif kind == "agent_message_chunk":
            self._subagents.note_text(child, update)
        elif kind in sa.LIFECYCLE_UPDATES:
            self._apply_subagent_lifecycle(child.child_id, update)
        elif kind == sa.SESSION_MESSAGE:
            self._apply_session_message(update)

    def _apply_subagent_lifecycle(self, session_id: str | None, update: dict[str, Any]) -> None:
        change = self._subagents.lifecycle(
            session_id, self._acp_session_id, update, replay=self._replaying
        )
        if change is None:
            return
        child = change.child
        if change.new and child.parent_id is None:
            # The parent's text after the card goes below it.
            self._current_agent_item = self._current_thought_item = self._current_user_item = None
        if change.launch_tool_id is not None:
            item = self._timeline.get(change.launch_tool_id)
            # A nested launch stays in the card of the child that made it.
            if item is not None and item.get("subagent_id") is None:
                item["subagent_id"] = child.child_id
                self._timeline.touch(change.launch_tool_id)
        if change.ended:
            self._end_subagent_work(child)
            if child.launch_tool_id is not None:
                self._subagents.adopt_launch_result(child, self._timeline.get(child.launch_tool_id))
        # Last: an urgent upsert sends the changes above in the same frame.
        self._show_subagent(child)
        self._publish_activity()

    def _apply_session_message(self, update: dict[str, Any]) -> None:
        child = self._subagents.message(update)
        if child is not None:
            self._show_subagent(child)

    def _show_subagent(self, child: sa.Subagent, *, urgent: bool = True) -> None:
        tl = self._timeline
        tl.upsert(self._subagents.item(child), urgent=urgent and tl.state.get("status") != "loading")

    def _end_subagent_work(self, child: sa.Subagent) -> None:
        """A subagent's work ended: its open requests are void, and a stopped
        or failed one ends the tool calls it left running."""
        status = sa.ENDED_TOOL_STATUS.get(child.stop_reason or "")
        if status is not None:
            tl = self._timeline
            prefix = f"{child.child_id}:"
            for item in tl.items():
                if (
                    item.get("type") == "tool"
                    and item["id"].startswith(prefix)
                    and item.get("status") in ("pending", "in_progress")
                ):
                    item["status"] = status
                    self._show_ended_card(item)
                    tl.touch(item["id"])
        self._resolve_all_requests_cancelled(subagent_id=child.child_id)

    def _end_replay(self) -> None:
        """The ``session/load`` reply: a subagent the replay left running is
        unknown until the agent reports its current state, which follows."""
        if not self._replaying:
            return
        self._replaying = False
        if not self._busy_before_ready:
            # The replay's last turn has ended (not one another app runs now).
            self._mark_fork_point()
        for child in self._subagents.children():
            if child.running:
                child.state = "unknown"
                child.stop_reason = None
                child.can_cancel = False
                self._show_subagent(child, urgent=False)

    def _end_subagents(self) -> None:
        """No agent process runs the conversation now: no subagent card may
        read as running or offer Stop."""
        tl = self._timeline
        for child in self._subagents.children():
            if not (child.running or child.can_cancel):
                continue
            if child.running:
                child.state = "unknown"
                child.stop_reason = None
            child.can_cancel = False
            if tl.get(child.item_id) is not None:
                tl.upsert(self._subagents.item(child))
        self._subagents.clear()

    def _cmd_cancel_subagent(self, cmd: dict[str, Any]) -> dict[str, Any]:
        """Stop one subagent (``session/cancel`` with its session id); the
        parent's turn goes on. The child's idle update confirms it."""
        child = self._subagents.get(cmd.get("subagent_id"))
        if child is None:
            raise ChatCommandError("Unknown subagent")
        if not (child.can_cancel and child.running):
            raise ChatCommandError("This subagent cannot be stopped")
        conn = self._conn
        if conn is None or not conn.alive:
            raise ChatCommandError("The agent is not running")
        conn.notify("session/cancel", {"sessionId": child.child_id})
        return {"cancelled": True}

    def _request_subagent(self, params: dict[str, Any]) -> sa.Subagent | None:
        """The announced subagent whose session sends a request, or None for
        the conversation's own session."""
        sid = params.get("sessionId")
        if not self._plan.subagents or self._acp_session_id is None or sid in (None, self._acp_session_id):
            return None
        child = self._subagents.get(sid)
        if child is None:
            raise AcpRpcError(-32602, "Unknown session")
        return child

    def _on_copilot_event(self, params: Any) -> None:
        """A Copilot session event (``github.com/copilot/sessionEvent``)."""
        if not self._wakes:
            return
        event = wk.copilot_event(params, self._acp_session_id)
        if event is None:
            return
        self._copilot_events = True
        if (
            not self._ready.is_set()
            or self._stopping
            or self._timeline.state.get("status") not in _ACTIVITY_BY_STATUS
        ):
            return
        kind, data = event
        busy = self._own_turn_running() or self._in_self_turn()
        if kind == wk.COPILOT_TURN_START:
            if busy:
                self._set_foreground_idle(False)
                if self._in_self_turn():
                    self._wake_turn_signalled = True
                    self._wake_last_update = time.monotonic()
                    self._arm_wake_timer()
            elif self._start_self_turn():
                # A finished detached shell woke the agent.
                self._wake_turn_signalled = True
                self._arm_wake_timer()
        elif kind == wk.COPILOT_FOREGROUND_IDLE:
            if busy and data.get("aborted") is not True:
                self._set_foreground_idle(True)
        elif kind == wk.COPILOT_SESSION_IDLE and self._in_self_turn():
            # The prompt's answer ends a turn this session sent.
            self._end_self_turn()

    def _set_foreground_idle(self, idle: bool) -> None:
        if idle != self._foreground_idle:
            self._foreground_idle = idle
            self._publish_activity()

    def _drop_model_note(self) -> None:
        """Codex opens a stored conversation with the default model and warns
        that it ran on another one. The warning goes once that model is set."""
        if self._model_note is None:
            return
        item_id, model = self._model_note
        if any(
            opt.get("category") == "model" and opt.get("value") == model
            for opt in self._timeline.state.get("config") or []
            if isinstance(opt, dict)
        ):
            self._model_note = None
            self._timeline.remove(item_id)

    def _append_message(self, role: str, update: dict[str, Any]) -> None:
        part = nz.content_block_part(update.get("content"))
        if part is None or part.get("type") != "text":
            return
        text = part["text"]
        if role == "agent" and self._replaying and text.strip() == _NO_ANSWER_NOTE:
            return
        message_id = update.get("messageId") if isinstance(update.get("messageId"), str) else None
        tl = self._timeline
        if role == "agent" and message_id is None and self._repeats_tool_path(text):
            return
        # Only the text straight after a tool call can be its note.
        self._last_tool_id = None
        if role == "agent":
            current, last_mid = self._current_agent_item, self._last_agent_message_id
        else:
            current, last_mid = self._current_thought_item, self._last_thought_message_id
        if current is not None and (message_id is None or message_id == last_mid) and tl.get(current):
            tl.append_text(current, text)
            return
        # A new item of one role ends the open item of the other, so text
        # after a thought lands below it.
        if role == "agent":
            self._current_thought_item = None
        else:
            self._current_agent_item = None
        self._current_user_item = None
        item_id = self._next_id("m" if role == "agent" else "t")
        tl.upsert({"id": item_id, "type": role, "text": text})
        if role == "agent":
            self._current_agent_item, self._last_agent_message_id = item_id, message_id
            if message_id is not None:
                self._acp_message_ids[item_id] = message_id
        else:
            self._current_thought_item, self._last_thought_message_id = item_id, message_id

    def _repeats_tool_path(self, text: str) -> bool:
        """Whether ``text`` is only the note that names the file of the tool
        call before it; the tool item already shows that path."""
        if not text.startswith(TOOL_PATH_NOTE):
            return False
        item = self._timeline.get(self._last_tool_id) if self._last_tool_id else None
        if item is None:
            return False
        return text[len(TOOL_PATH_NOTE):].strip() in {loc["path"] for loc in item["locations"]}

    def _append_user_chunk(self, update: dict[str, Any]) -> None:
        if self._turn_task is not None and not self._turn_task.done():
            # An echo of the prompt this client just sent: already shown.
            return
        part = nz.content_block_part(update.get("content"))
        if part is None:
            return
        if part["type"] == "text" and _INTERRUPT_NOTE.fullmatch(part["text"].strip()):
            # Claude Code's own note, not a message of the user. It also says
            # "by user" when this agent stopped or went away.
            self._withdraw_latest_fork_point()
            self._close_streaming_items()
            self._mark_running_tools("cancelled", subagents=False)
            self._show_stopped()
            return
        tl = self._timeline
        message_id = update.get("messageId") if isinstance(update.get("messageId"), str) else None
        current = self._current_user_item
        item = tl.get(current) if current else None
        if item is not None and message_id is not None and message_id != self._last_user_message_id:
            item = None
        self._last_user_message_id = message_id
        if item is None:
            if self._replaying and self._plan.fork_at_answer:
                # A replayed turn ends where the next message starts.
                self._mark_fork_point()
            self._withdraw_latest_fork_point()
            self._current_agent_item = self._current_thought_item = None
            item = {"id": self._next_id("u"), "type": "user", "text": "", "attachments": []}
            self._current_user_item = item["id"]
            tl.upsert(item)
        if part["type"] == "text":
            # Claude Code, Codex, Copilot and the Pi bridge keep a linked
            # file as text (see split_file_links): it shows as a file chip again.
            text, links = nz.split_file_links(part["text"])
            if text:
                tl.append_text(item["id"], text)
            if links:
                item["attachments"] = [
                    *item["attachments"],
                    *({"kind": "file", "name": self._file_link_label(uri, name)} for name, uri in links),
                ]
                tl.touch(item["id"])
        elif part["type"] == "image":
            item["attachments"] = [*item["attachments"], {"kind": "image", "mime": part["mime"]}]
            tl.touch(item["id"])
        elif part["type"] in ("link", "resource"):
            name = part.get("name")
            if part.get("uri", "").startswith("file://"):
                name = self._file_link_label(part["uri"], name)
            item["attachments"] = [*item["attachments"], {"kind": "file", "name": name}]
            tl.touch(item["id"])

    def _file_link_label(self, uri: str, name: str | None) -> str | None:
        """The path of a linked file relative to the session folder, as the
        live message showed it (a folder's URI and label end with ``/``); its
        name when it lies elsewhere."""
        try:
            path = url2pathname(urlsplit(uri).path)
            rel = os.path.relpath(path, self._plan.cwd)
        # Windows url2pathname raises OSError for a malformed URI (3.12, 3.13).
        except (OSError, ValueError):
            return name
        if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
            return name
        return rel.replace(os.sep, "/") + ("/" if uri.endswith("/") else "")

    def _apply_tool_update(
        self, update: dict[str, Any], *, create: bool, subagent: sa.Subagent | None = None
    ) -> None:
        """``subagent``: the update is that child's, its id already
        namespaced (``subagents.child_tool_update``)."""
        tool_id = update.get("toolCallId")
        if not isinstance(tool_id, str) or not tool_id:
            return
        if tool_id in self._shown_cards:
            # A late update (the tool's result again) would put the agent's
            # own text over the card's text version.
            return
        tl = self._timeline
        item = tl.get(tool_id)
        is_new = item is None
        if item is None:
            item = nz.new_tool_item(tool_id)
        known_card = self._card_calls.get(tool_id)
        card = card_calls.card_call(self._plan.card_form, update, known_card)
        if card is not None and known_card is None and self._unmarked_subagent_works():
            card.nested = True
            # Such an agent does not report the end of the call either.
            self._asked_tools.setdefault(tool_id, "completed")
        script = None
        if card is None:
            script = nz.code_mode_script(update) or self._scripts.get(tool_id)
        if script is not None:
            nz.drop_script(item, script)
        nz.merge_tool_update(item, update, markdown_titles=self._plan.markdown_titles)
        if card is not None:
            if item["status"] in nz.TERMINAL_TOOL_STATUSES:
                self._card_calls.pop(tool_id, None)
                self._shown_cards.add(tool_id)
                # A subagent's card shows as its text version only.
                as_card = subagent is None and item["status"] == "completed"
                card_calls.show_result(item, card, as_card=as_card)
            else:
                self._card_calls[tool_id] = card
                card_calls.show_running(item, card)
        elif script is not None:
            nz.show_script(item, script)
            if item["status"] in nz.TERMINAL_TOOL_STATUSES:
                self._scripts.pop(tool_id, None)
            else:
                self._scripts[tool_id] = script
        launched = self._subagents.launch_owner(tool_id)
        if subagent is not None:
            sa.label_tool(item, subagent)
        else:
            if launched is not None:
                item["subagent_id"] = launched.child_id
            self._last_tool_id = tool_id
        deferred = self._apply_console(tool_id, item, update)
        if subagent is None:
            # A child's tool call does not split the parent's open message.
            self._current_agent_item = self._current_thought_item = self._current_user_item = None
        # A finished tool is sent at once, except in a session/load replay,
        # where one frame per tool would flood the event queue.
        terminal = item["status"] in nz.TERMINAL_TOOL_STATUSES
        urgent = terminal and tl.state.get("status") != "loading"
        live_output = (
            not is_new
            and not create
            and not terminal
            and item["kind"] == "execute"
            and update.keys() <= _CONTENT_ONLY_KEYS
        )
        if live_output:
            # Some agents send the whole output so far with each chunk: one
            # frame per interval, or every chunk would re-send the item.
            if tool_id not in self._output_touches:
                self._output_touches[tool_id] = asyncio.get_running_loop().call_later(
                    CONSOLE_RENDER_INTERVAL, self._touch_output, tool_id
                )
            return
        pending_touch = self._output_touches.pop(tool_id, None)
        if pending_touch is not None:
            pending_touch.cancel()
        if is_new or create:
            tl.upsert(item, urgent=urgent)
        elif not (deferred and update.keys() <= _OUTPUT_ONLY_KEYS):
            # An output chunk alone changes nothing until its render runs.
            tl.touch(tool_id, urgent=urgent)
        if terminal:
            for pending in list(self._requests.values()):
                if pending.tool_call_id == tool_id and not pending.future.done():
                    pending.future.set_result(self._cancel_outcome(pending))
                    self._drop_request(pending.key)
            if launched is not None and self._subagents.adopt_launch_result(launched, item):
                self._show_subagent(launched)
        elif card is not None and known_card is None:
            self._show_card_in_request(item, card)

    def _show_card_in_request(self, item: dict[str, Any], card: CardCall) -> None:
        """The request of OpenCode 1 comes before the input that proves the
        card call: an open request shows the card from then on."""
        for pending in self._requests.values():
            if pending.kind == "permission" and pending.tool_call_id == item["id"]:
                pending.public = {
                    **pending.public,
                    "title": item["title"],
                    "content": card_calls.request_content(card),
                }
                self._publish_requests()

    def _show_stored_plan(self, update: dict[str, Any]) -> None:
        """In a replayed session, show a Cursor plan as it stood in the live
        chat: its tool call by the plan's name, and its text as a message."""
        tool_id = update.get("toolCallId")
        if not isinstance(tool_id, str):
            return
        plan = cx.stored_plan(update.get("rawInput"))
        title = self._stored_plans.get(tool_id)
        if plan is None and title is None:
            return
        item = self._timeline.get(tool_id)
        if item is None:
            return
        # A later update of the tool call can carry Cursor's own title again.
        # The same path as a live title: one line, cut, no code marks.
        renamed = dict(item)
        nz.merge_tool_update(
            renamed,
            {"title": plan[0] if plan is not None else title, "kind": "think"},
            markdown_titles=self._plan.markdown_titles,
        )
        if (renamed["title"], renamed["kind"]) != (item["title"], item["kind"]):
            self._timeline.upsert(renamed)
        if title is None and plan is not None:
            self._stored_plans[tool_id] = plan[0]
            self._append_message("agent", {"content": {"type": "text", "text": plan[1]}})
            self._current_agent_item = None

    def _touch_output(self, tool_id: str) -> None:
        self._output_touches.pop(tool_id, None)
        if self._timeline.get(tool_id) is not None:
            self._timeline.touch(tool_id)

    def _apply_console(self, tool_id: str, item: dict[str, Any], update: dict[str, Any]) -> bool:
        """Turn terminal output (``_meta.terminal_output*``) into a text part.

        A ``terminal`` content part names a client-side terminal, which
        Mobaide never creates; the output it would show goes into the item.
        Returns True when the new output waits for a delayed render.
        """
        text, replaces, exit_code, exited = nz.terminal_meta(update)
        console = self._consoles.get(tool_id)
        if console is None and text is None and not exited:
            if any(p.get("type") == "terminal" for p in item["content"]):
                item["content"] = [p for p in item["content"] if p.get("type") != "terminal"]
            return False
        if console is None:
            console = self._consoles[tool_id] = _Console()
            while len(self._consoles) > CONSOLE_TOOLS_MAX:
                _, old = self._consoles.popitem(last=False)
                if old.render is not None:
                    old.render.cancel()
        else:
            self._consoles.move_to_end(tool_id)
            if console.final and text is None:
                # Finished: keep the shown output, nothing new to render.
                self._strip_terminal_parts(item, console)
                return False
            console.final = False
        if text is not None:
            output = text if replaces else console.output + text
            console.output = output[-nz.CONSOLE_KEEP_MAX:]
        if exited:
            console.exit_code = exit_code
        finished = exited or item["status"] in nz.TERMINAL_TOOL_STATUSES
        if finished or text is None:
            self._render_console(tool_id, item, console, live=not finished)
            return False
        if console.render is None:
            # Re-sending the whole item on every chunk would flood the clients.
            console.render = asyncio.get_running_loop().call_later(
                CONSOLE_RENDER_INTERVAL, self._render_console_later, tool_id
            )
        else:
            self._strip_terminal_parts(item, console)
        return True

    def _render_console_later(self, tool_id: str) -> None:
        console = self._consoles.get(tool_id)
        if console is not None:
            console.render = None
        item = self._timeline.get(tool_id)
        if console is None or item is None:
            return
        live = item["status"] not in nz.TERMINAL_TOOL_STATUSES and console.exit_code is None
        self._render_console(tool_id, item, console, live=live)
        self._timeline.touch(tool_id)

    def _render_console(self, tool_id: str, item: dict[str, Any], console: _Console, *, live: bool) -> None:
        if console.render is not None and not live:
            console.render.cancel()
            console.render = None
        part = nz.console_part(console.output, live=live, exit_code=console.exit_code)
        parts = self._strip_terminal_parts(item, console)
        item["content"] = [*parts[: nz.TOOL_PARTS_MAX - 1], part] if part is not None else parts
        console.part = part
        console.final = not live
        if console.final:
            # The part holds what is shown; the raw output is no longer needed.
            console.output = ""

    @staticmethod
    def _strip_terminal_parts(item: dict[str, Any], console: _Console) -> list[dict[str, Any]]:
        """Drop ``terminal`` parts; keep the last rendered output at the end
        until the next render. Returns the parts without that output."""
        parts = [p for p in item["content"] if p.get("type") != "terminal" and p is not console.part]
        if console.part is not None:
            item["content"] = [*parts[: nz.TOOL_PARTS_MAX - 1], console.part]
        else:
            item["content"] = parts
        return parts

    def _apply_compaction(self, update: dict[str, Any]) -> None:
        cid = update.get("compactionId")
        if not isinstance(cid, str):
            return
        tl = self._timeline
        item_id = f"cmp-{cid}"
        item = tl.get(item_id)
        if item is None:
            item = {"id": item_id, "type": "compaction", "status": "in_progress", "text": ""}
        status = update.get("status")
        if isinstance(status, str):
            item["status"] = status
        if "summary" in update:
            summary = update.get("summary")
            texts = []
            if isinstance(summary, list):
                for block in summary:
                    part = nz.content_block_part(block)
                    if part and part.get("type") == "text":
                        texts.append(part["text"])
            item["text"] = nz.cap_text("\n\n".join(texts), nz.ITEM_TEXT_MAX)[0]
        tl.upsert(item)

    def _sync_mode(self, mode: str) -> None:
        options = self._timeline.state.get("config") or []
        changed = False
        new_options = []
        for opt in options:
            if opt.get("category") == "mode" and opt["type"] == "select":
                if mode in {v["value"] for v in opt["options"]} and opt["value"] != mode:
                    opt = {**opt, "value": mode}
                    changed = True
            new_options.append(opt)
        if changed:
            self._timeline.patch_state(config=new_options)

    def _drop_consoles(self) -> None:
        for console in self._consoles.values():
            if console.render is not None:
                console.render.cancel()
        self._consoles.clear()
        for handle in self._output_touches.values():
            handle.cancel()
        self._output_touches.clear()

    def _close_streaming_items(self, *, keep_named: bool = False) -> None:
        """``keep_named``: an item with a ``messageId`` stays open. An agent
        that takes a message during a turn can finish the reply it streams
        first, and the rest of that reply belongs above the new message."""
        self._current_user_item = None
        if not keep_named or self._last_agent_message_id is None:
            self._current_agent_item = self._last_agent_message_id = None
        if not keep_named or self._last_thought_message_id is None:
            self._current_thought_item = self._last_thought_message_id = None

    def _unmarked_subagent_works(self) -> bool:
        form = self._plan.card_form
        return form is not None and form.subagent_works(
            item
            for item in self._timeline.items()
            if item.get("type") == "tool" and item.get("status") in ("pending", "in_progress")
        )

    def _mark_running_tools(self, status: str, *, subagents: bool = True) -> None:
        """``subagents=False`` spares the subagents' tool calls: a subagent
        reports its own end (``_end_subagent_work``)."""
        tl = self._timeline
        for item in tl.items():
            if item.get("type") != "tool" or item.get("status") not in ("pending", "in_progress"):
                continue
            owner = item.get("subagent_id")
            if not subagents and isinstance(owner, str) and item["id"].startswith(f"{owner}:"):
                continue
            item["status"] = status
            self._show_ended_card(item)
            tl.touch(item["id"])

    def _show_ended_card(self, item: dict[str, Any]) -> None:
        """A card call that the session ends itself (a stopped turn, a dead
        agent) shows its text version. The call stays known: a terminal
        update that the adapter still sends shows the card."""
        call = self._card_calls.get(item["id"])
        if call is not None:
            card_calls.show_result(item, call, as_card=False)

    async def _on_request(self, method: str, params: Any) -> Any:
        if not isinstance(params, dict):
            raise AcpRpcError(-32602, "Invalid params")
        if method == "session/request_permission":
            return await self._permission_request(
                params, decision=self._is_decision(params), subagent=self._request_subagent(params)
            )
        if method == "elicitation/create":
            return await self._elicitation_request(params, subagent=self._request_subagent(params))
        if method.startswith(cx.PREFIX):
            return await self._cursor_request(method, params)
        raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    async def _cursor_request(self, method: str, params: dict[str, Any]) -> Any:
        """Cursor's own requests, shown as the chat's generic cards (see
        :mod:`.cursor_ext`)."""
        if method == cx.ASK_QUESTION:
            return cx.question_outcome(await self._elicitation_request(cx.question_form(params)))
        if method == cx.CREATE_PLAN:
            # Cursor sends the plan's tasks itself; later updates merge by id.
            self._todos.apply(cx.plan_todos(params), merge=False)
            text = cx.plan_text(params)
            if text:
                # A message of its own: Cursor writes its progress over the
                # content of the plan's tool call.
                self._current_agent_item = None
                self._append_message("agent", {"content": {"type": "text", "text": text}})
                self._current_agent_item = None
            mode = self._match_config(ConfigIntent(cx.PLAN_MODE, category="mode"))
            # In Plan mode Cursor only stores an accepted plan: the card
            # can also start the work, in Agent mode.
            can_start = (
                mode is not None
                and mode["value"] == cx.PLAN_MODE
                and any(value["value"] == cx.AGENT_MODE for value in mode["options"])
            )
            answer = await self._permission_request(
                cx.plan_permission(params, can_start=can_start), decision=True
            )
            choice = cx.plan_choice(answer)
            if choice == cx.PLAN_START:
                # Next in the queue, where the user can see and remove it.
                self._queue.insert(
                    0,
                    _QueuedPrompt(
                        self._next_id("q"), cx.PLAN_START_PROMPT, [], mode=cx.AGENT_MODE
                    ),
                )
                self._publish_queue()
            elif choice != cx.PLAN_ACCEPT:
                # The tasks of a plan that was not accepted are not a plan.
                self._todos.clear()
                self._timeline.patch_state(plan=[])
            return cx.plan_outcome(choice)
        if method == cx.UPDATE_TODOS:
            self._timeline.patch_state(plan=self._todos.apply(params))
            return {}
        if method in cx.NOTICES:
            return {}
        # Cursor has its own fallback for a method the client does not know.
        raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

    def _is_decision_tool(self, tool_id: Any) -> bool:
        """Whether the agent marks this tool call id as a request for the
        user's own decision (see ``ChatLaunchPlan.decision_tool_prefixes``)."""
        return isinstance(tool_id, str) and tool_id.startswith(self._plan.decision_tool_prefixes)

    def _is_decision(self, params: dict[str, Any]) -> bool:
        call = params.get("toolCall")
        return self._is_decision_tool(call.get("toolCallId") if isinstance(call, dict) else None)

    async def _permission_request(
        self,
        params: dict[str, Any],
        *,
        decision: bool = False,
        subagent: sa.Subagent | None = None,
    ) -> Any:
        """``decision`` marks a choice that is the user's own (a plan to
        accept), which "accept every request" must not make for them.
        ``subagent``: the child session that asks; its card goes with the
        child's tool call."""
        options = nz.permission_options(params.get("options"))
        raw_call = params.get("toolCall")
        tool_call: dict[str, Any] = raw_call if isinstance(raw_call, dict) else {}
        raw_tool_id = tool_call.get("toolCallId")
        tool_id = raw_tool_id if isinstance(raw_tool_id, str) else None
        decision_tool = self._is_decision_tool(tool_id)
        if tool_id and subagent is not None:
            tool_id = sa.child_tool_id(subagent, tool_id)
            tool_call = {**tool_call, "toolCallId": tool_id}
        known_card = self._card_calls.get(tool_id) if tool_id else None
        if tool_id and not decision_tool:
            if subagent is None and (
                self._timeline.get(tool_id) is None or tool_id in self._asked_tools
            ):
                self._asked_tools[tool_id] = "failed"
            self._apply_tool_update(dict(tool_call), create=False, subagent=subagent)
        if not options:
            return {"outcome": {"outcome": "cancelled"}}
        if (self._plan.auto_approve and not decision) or self._asks_for_own_card(
            params, known_card, subagent=subagent, decision=decision or decision_tool
        ):
            allow = next((o for o in options if o["kind"] == "allow_once"), None)
            if allow is not None:
                self._note_tool_allowed(tool_id)
                return {"outcome": {"outcome": "selected", "optionId": allow["id"]}}
        item = self._timeline.get(tool_id) if tool_id else None
        if item is None:
            item = nz.new_tool_item("preview")
            nz.merge_tool_update(item, tool_call, markdown_titles=self._plan.markdown_titles)
            script = nz.code_mode_script(tool_call)
            if script is not None:
                nz.show_script(item, script)
            if subagent is not None:
                sa.label_tool(item, subagent)
        content = item["content"][:3]
        card = self._card_calls.get(tool_id) if tool_id else None
        if card is not None:
            content = card_calls.request_content(card)
        public = {
            "kind": "permission",
            "tool_call_id": tool_id,
            "title": item["title"],
            "tool_kind": item["kind"],
            "subtitle": item.get("subtitle"),
            # A decision has its text in the conversation; the tool call
            # holds only the agent's progress notes.
            "content": [] if decision else content,
            "options": options,
        }
        # Only a plain tool permission: not the user's own decision (a plan,
        # or a mode switch such as Claude's plan approval), and not a request
        # with no tool call (the folder trust).
        plain = not (decision or decision_tool or not tool_id or item["kind"] == "switch_mode")
        quick = nz.quick_choices(params.get("options")) if plain else None
        answer = await self._await_request(
            "permission", public, tool_id, subagent=subagent, quick=quick
        )
        picked = answer["outcome"].get("optionId")
        if any(o["id"] == picked and o["kind"].startswith("allow") for o in options):
            self._note_tool_allowed(tool_id)
        return answer

    def _note_tool_allowed(self, tool_id: str | None) -> None:
        if tool_id in self._asked_tools:
            self._asked_tools[tool_id] = "completed"

    def _close_asked_tools(self) -> None:
        """At the end of a turn. Cursor reports a subagent's tool call by its
        permission request alone, and its turn waits for its subagents: without
        this the row would stay "pending" for good. Junie leaves a subagent's
        card call "in_progress"."""
        for tool_id, status in self._asked_tools.items():
            item = self._timeline.get(tool_id)
            if item is None:
                continue
            if item["status"] == "pending" or (
                item["status"] == "in_progress" and tool_id in self._card_calls
            ):
                item["status"] = status
                self._show_ended_card(item)
                self._timeline.touch(tool_id)
        self._asked_tools.clear()

    def _asks_for_own_card(
        self,
        params: dict[str, Any],
        known: CardCall | None,
        *,
        subagent: sa.Subagent | None,
        decision: bool,
    ) -> bool:
        """A permission request for the card tool that this session lent, from
        the conversation's own session: it is answered "allow once" without
        asking, as a card changes nothing. ``known``: the card call reported
        under the request's tool call id."""
        form = self._plan.card_form
        if form is None or self._card_server is None or subagent is not None or decision:
            return False
        return form.allows(params, self._card_server, known)

    async def _elicitation_request(
        self, params: dict[str, Any], *, subagent: sa.Subagent | None = None
    ) -> Any:
        if params.get("mode") not in (None, "form"):
            raise AcpRpcError(-32602, "Only form elicitation is supported")
        fields = nz.form_fields(params.get("requestedSchema"))
        if fields is None:
            return {"action": "decline"}
        message = params.get("message") if isinstance(params.get("message"), str) else ""
        tool_id = params.get("toolCallId") if isinstance(params.get("toolCallId"), str) else None
        if tool_id and subagent is not None:
            tool_id = sa.child_tool_id(subagent, tool_id)
        public = {
            "kind": "form",
            "tool_call_id": tool_id,
            "title": message[:2000] or "The agent has a question",
            "fields": fields,
        }
        return await self._await_request("form", public, tool_id, fields=fields, subagent=subagent)

    async def _await_request(
        self,
        kind: str,
        public: dict[str, Any],
        tool_id: str | None,
        *,
        fields: list[dict[str, Any]] | None = None,
        subagent: sa.Subagent | None = None,
        quick: dict[str, str] | None = None,
    ) -> Any:
        # The random part keeps an id from ever naming a later request: a
        # notification action can arrive long after its request ended, and
        # a restarted agent counts from 1 again.
        key = f"{self._next_id('r')}:{secrets.token_hex(3)}"
        public = {"id": key, **public}
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        pending = _PendingRequest(
            key,
            kind,
            future,
            public,
            tool_id,
            fields or [],
            subagent.child_id if subagent is not None else None,
            quick,
        )
        self._requests[key] = pending
        self._publish_requests()
        self._set_attention("awaiting_permission")
        try:
            return await future
        except asyncio.CancelledError as exc:
            # The agent's $/cancel_request can land after the user answered
            # but before this task woke up: the answer wins. Any other cancel
            # (Stop, restart, close) still ends the task.
            task = asyncio.current_task()
            if (
                exc.args == (CANCEL_REQUEST_METHOD,)
                and future.done()
                and not future.cancelled()
                and task is not None
            ):
                task.uncancel()
                return future.result()
            raise
        finally:
            self._drop_request(key)

    def _public_requests(self) -> list[dict[str, Any]]:
        requests = [p.public for p in self._requests.values()]
        if self._sign_in.public is not None:
            requests.append(self._sign_in.public)
        return requests

    def _publish_requests(self) -> None:
        requests = self._public_requests()
        if requests:
            self._settled.set()
        self._timeline.patch_state(requests=requests, urgent=True)
        self._follow_attention_request()

    def _attention_request(self) -> dict[str, Any] | None:
        """The only open request, when a notification can answer it with Allow or Deny.

        None for a form, the folder trust, a plan decision, a sign-in, or two
        or more requests.
        """
        if (
            self._attention != "awaiting_permission"
            or len(self._requests) != 1
            or self._sign_in.public is not None
        ):
            return None
        pending = next(iter(self._requests.values()))
        if pending.quick is None or pending.future.done():
            return None
        return {
            "id": pending.key,
            "title": nz.alert_title(str(pending.public.get("title") or "")),
            "tool_kind": pending.public.get("tool_kind") or "other",
            "choices": list(nz.QUICK_CHOICES),
        }

    def _attention_request_id(self) -> str | None:
        request = self._attention_request()
        return request["id"] if request is not None else None

    def _follow_attention_request(self) -> None:
        """Raise the attention again when the request a notification can
        answer changes while the session keeps waiting, so the request left
        after an answer gets an alert of its own. A change to none only
        refreshes the session row: a shown alert keeps its actions, which
        answer their own request by id."""
        if self._attention != "awaiting_permission" or not self._requests:
            return
        key = self._attention_request_id()
        if key == self._alerted_request:
            return
        self._alerted_request = key
        if key is None:
            self._put_event(SessionEvent("requests", self.session_id))
        else:
            self._put_event(
                SessionEvent("attention", self.session_id, attention="awaiting_permission")
            )

    def _drop_request(self, key: str) -> None:
        if self._requests.pop(key, None) is None:
            return
        self._publish_requests()
        if not self._requests and self._attention == "awaiting_permission":
            self._clear_attention()

    @staticmethod
    def _cancel_outcome(pending: _PendingRequest) -> Any:
        if pending.kind == "permission":
            return {"outcome": {"outcome": "cancelled"}}
        return {"action": "cancel"}

    def _resolve_all_requests_cancelled(
        self, *, keep_running_subagents: bool = False, subagent_id: str | None = None
    ) -> None:
        """``keep_running_subagents``: the requests of a subagent that has not
        reported idle stay open (Claude's background subagents outlive the
        prompt and the parent's cancel); its idle ends them. ``subagent_id``:
        only the requests of that subagent."""
        dropped = False
        for key, pending in list(self._requests.items()):
            if subagent_id is not None and pending.subagent_id != subagent_id:
                continue
            child = self._subagents.get(pending.subagent_id)
            if keep_running_subagents and child is not None and child.state != "idle":
                continue
            if not pending.future.done():
                pending.future.set_result(self._cancel_outcome(pending))
            del self._requests[key]
            dropped = True
        if dropped:
            self._publish_requests()
            if not self._requests and self._attention == "awaiting_permission":
                self._clear_attention()

    def _on_exit(self, returncode: int | None) -> None:
        # A Restart closes the old process itself: that exit is not news.
        if self._stopping or self._restarting:
            return
        self._keep_exit_record()
        self._external_turn = False
        self._resumed_turn = False
        self._disarm_cancel_watchdog()
        conn = self._conn
        message = "The agent process exited"
        if self._cancel_forced:
            message = "The agent did not stop, so Mobaide closed it. Use Restart to continue."
        elif conn is not None:
            tail = conn.stderr_tail().splitlines()
            message = (
                f"The agent process exited with code {returncode}"
                if returncode is not None
                else message
            )
            if tail:
                message = f"{message}: {tail[-1][:300]}"
        logger.warning("chat.agent_exited session=%s: %s", self.session_id, message)
        # Restart drops it anyway: the wait must not read as armed meanwhile.
        self._cancel_limit_wait()
        self._release_presence()
        self._resolve_all_requests_cancelled()
        self._mark_running_tools("failed")
        if self._timeline.state.get("status") != "error":
            item_id = self._next_id("err")
            self._timeline.upsert({"id": item_id, "type": "error", "text": message})
            if not self._ready.is_set():
                # The agent died while it started: a failed start like any
                # other. A crash in a running chat stays as its history.
                self._start_error_item = item_id
        self._timeline.patch_state(status="error", error=message, prompt_suggestions=[], urgent=True)
        if not self._cancel_forced:
            self._set_attention("ended", exit_reason="process_exited")

    def _keep_exit_record(self) -> None:
        if self._records is None:
            return
        record = self._exit_record if self._holding else None
        if record is None:
            self._drop_exit_record()
            record = self.to_record()
        if self._plan.shared_host:
            # Nobody can stop its turn in the host now, as after a crash.
            record = replace(record, crashed=True)
        self._exit_record = record
        if not self._holding:
            self._exit_record_timer = asyncio.get_running_loop().call_later(
                EXIT_RECORD_SECONDS, self._drop_exit_record
            )

    def _drop_exit_record(self) -> None:
        if self._exit_record_timer is not None:
            self._exit_record_timer.cancel()
            self._exit_record_timer = None
        if self._exit_record is not None:
            self._exit_record = None
            self._save_soon()

    def _with_prefix(self, title: str | None) -> str | None:
        prefix = self._title_prefix
        if title is None or not prefix or title.startswith(prefix):
            return title
        return prefix + title[: max(0, 200 - len(prefix))]

    def _set_title(self, title: str | None) -> None:
        if title is not None:
            title = self._with_prefix(" ".join(title.split())[:200])
        self._timeline.patch_state(title=title)
        if title != self._title:
            self._title = title
            self._put_event(SessionEvent("title", self.session_id))

    def _on_timeline_state(self, keys: Set[str]) -> None:
        if not keys.isdisjoint(_SAVED_STATE):
            self._save_soon()

    def _save_soon(self) -> None:
        if self._records is not None:
            self._records.changed()

    def _on_timeline_status(self, status: Any) -> None:
        """Mirror a turn starting or ending (own or another app's) onto the
        session row, so the sessions list can show which chats are busy."""
        if status not in ("starting", "loading"):
            self._settled.set()
        if status not in _ACTIVITY_BY_STATUS:
            # No agent process to send hooks (starting, error, stopped): what
            # the last one reported is void.
            self._hooks_live = False
            self._gate_activity = None
            if self._gate is not None:
                self._gate.forget_tasks()
            self._reset_wake()
            self._end_subagents()
        if status != "running":
            # The turn the wait belonged to ended (an answer, a Stop, an
            # exit, a restart, a new conversation).
            self._clear_retry()
        self._publish_activity()

    def _publish_activity(self) -> None:
        activity = _ACTIVITY_BY_STATUS.get(str(self._timeline.state.get("status")))
        background: str | None = None
        if activity == "idle" and self._gate_activity is not None:
            # No turn runs, and the hooks know what the last one left behind.
            activity = self._gate_activity
            parked = self._gate is not None and self._gate.parked_activity is not None
            if parked and activity in ("working", "waiting"):
                # Work the turn left in flight. Not the quiet window after a
                # turn that left nothing: the chat header shows "Ready" then.
                background = activity
        elif activity == "idle" and (
            self._children or (self._gate is None and self._subagents.running())
        ):
            # Subagents still run after the turn: OpenCode's, whose end wakes
            # the parent, or ACP subagent sessions of an agent with no hooks
            # (Codex). Claude's hooks report its own.
            activity = background = "working"
        elif activity == "working" and self._foreground_idle:
            # Copilot: the turn waits only on attached background work.
            activity = background = "waiting"
        if self._timeline.state.get("background") != background:
            self._timeline.patch_state(background=background)
        if activity == self._activity:
            return
        self._activity = activity
        self._put_event(SessionEvent("activity", self.session_id))

    def on_claude_hook(self, kind: HookKind, payload: Mapping[str, Any]) -> None:
        """Apply one Claude Code hook (see ``ChatLaunchPlan.hook_port``).

        The ``session/prompt`` answer ends a turn for the chat screen. The
        hooks add what it cannot say: the work a turn left behind, which keeps
        the session ``working`` or ``waiting`` and holds the "turn finished"
        alert back, and the turns the agent starts by itself, which the chat
        shows as running and which the user can stop.
        """
        gate = self._gate
        if gate is None or kind not in _TURN_HOOKS:
            return
        if (
            not self._ready.is_set()
            or self._stopping
            or self._timeline.state.get("status") not in _ACTIVITY_BY_STATUS
        ):
            # A hook of an agent process that is closing, gone or not open yet.
            return
        own_turn = self._own_turn_running()
        self_turn = self._external_turn and self._self_turn
        if kind is HookKind.STOP_FAILURE:
            if own_turn:
                # The prompt answer reports the failure of a turn the user
                # sent. A turn that began after its Stop has ended here too.
                self._turn_reopened = False
            elif self_turn:
                self._fail_self_turn()
            return
        if (
            kind is HookKind.TOOL
            and not own_turn
            and not self_turn
            and not is_subagent_call(payload)
        ):
            # A call that was on its way when its turn was interrupted. No
            # Stop hook follows an interrupt, so it must not revive the turn.
            return
        self._hooks_live = True
        if kind is HookKind.PROMPT_SUBMIT:
            if self._attention in ("turn_finished", "turn_failed"):
                # The agent works again, and this turn alerts at its own end.
                self._clear_attention()
            if own_turn and self._turn_stop is not None:
                # A turn began after the Stop of the prompt that still waits
                # for its answer. That Stop no longer ends anything.
                self._turn_stop = None
                self._turn_reopened = True
            # No-op for a prompt this session sent: its own turn runs.
            self._on_agent_busy(True, self_started=True)
        elif kind is HookKind.STOP and own_turn:
            self._turn_stop = dict(payload)
            self._turn_reopened = False
            return
        gate.handle(kind, payload)
        if kind is HookKind.STOP:
            self._save_soon()
            if self_turn:
                self._on_agent_busy(False, finished=True)

    def _fail_self_turn(self) -> None:
        """A turn the agent started by itself ended on an error (a rate
        limit, a lost login): the user has to act, as after a failed prompt."""
        self._settle_gate()
        if self._queue_held or not any(not q.steering for q in self._queue):
            # Otherwise the next queued message starts now and reports its own end.
            self._set_attention("turn_failed")
        self._on_agent_busy(False)

    def _on_gate_activity(self, activity: str) -> None:
        self._gate_activity = activity
        self._publish_activity()

    def _on_gate_alert(self, attention: str, _exit_reason: str | None) -> None:
        self._set_attention(attention)

    def _settle_gate(self) -> None:
        """Nothing is in flight any more and no "turn finished" alert is due:
        the turn was stopped or failed, which no ``Stop`` hook reports."""
        if self._gate is not None and self._hooks_live:
            self._gate.settle()

    def _set_attention(self, attention: str, exit_reason: str | None = None) -> None:
        changed = attention != self._attention or (
            exit_reason is not None and exit_reason != self._exit_reason
        )
        if changed and not self._admit_attention(attention):
            return
        self._attention = attention
        if exit_reason is not None:
            self._exit_reason = exit_reason
        if changed:
            self._alerted_request = self._attention_request_id()
            self._put_event(SessionEvent("attention", self.session_id, attention=attention))
            self._save_soon()

    def _admit_attention(self, attention: str) -> bool:
        """``False`` when a terminal session showing the same live thread
        already alerted this event (see ``core.attention_dedupe``). A chat on a
        private app server shares its thread with no one."""
        if self._attention_dedupe is None or not self._plan.shared_host:
            return True
        if self._real_cwd is None:
            self._real_cwd = real_cwd(self._plan.cwd)
        kind = self._config.kind
        admitted = self._attention_dedupe.admit(
            session_id=self.session_id,
            ui="chat",
            app=kind.value if isinstance(kind, SessionKind) else kind,
            cwd=self._real_cwd,
            reason=attention,
        )
        if not admitted:
            logger.info(
                "chat.attention_shared session=%s reason=%s: already alerted by the terminal",
                self.session_id,
                attention,
            )
        return admitted

    def _clear_attention(self) -> None:
        if self._attention is None:
            return
        self._attention = None
        self._alerted_request = None
        self._put_event(SessionEvent("attention", self.session_id, attention=None))
        self._save_soon()

    def _emit_frame(self, payload: bytes) -> None:
        self._put_event(SessionEvent("chat", self.session_id, data=payload))

    def _send_result(
        self, cmd_id: str | None, *, ok: bool, error: str | None = None, data: Any = None
    ) -> None:
        if cmd_id is None:
            return
        body: dict[str, Any] = {"t": "result", "id": cmd_id, "ok": ok}
        if error is not None:
            body["error"] = error
        if data:
            body["data"] = data
        self._emit_frame(orjson.dumps(body))

    def _put_event(self, event: SessionEvent) -> None:
        event.timestamp = time.time()
        try:
            self._event_queue.put_nowait(event)
        except asyncio.QueueFull:
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._event_queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def _next_id(self, prefix: str) -> str:
        # The colon keeps generated ids apart from agent tool call ids.
        self._counter += 1
        return f"{prefix}:{self._counter}"


# The whole text of the note Claude Code writes as a user message when a turn
# is interrupted: ``[Request interrupted by user]``, ``… for tool use]``.
_INTERRUPT_NOTE = re.compile(re.escape(INTERRUPT_MARKER) + r"[^\]\n]*\]")
# What Claude Code itself stores as the answer when it opens a conversation
# whose last turn was cut.
_NO_ANSWER_NOTE = "No response requested."
# Codex's warning when it opens a conversation that ran on another model.
_MODEL_NOTE = re.compile(r"This session was recorded with model `([^`]+)` but is resuming with ")
_OUTPUT_ONLY_KEYS = frozenset({"sessionUpdate", "toolCallId", "_meta"})
_CONTENT_ONLY_KEYS = frozenset({"sessionUpdate", "toolCallId", "content"})


def _retrieve_exception(future: asyncio.Future[Any]) -> None:
    if not future.cancelled():
        future.exception()


def _release_acquired(future: asyncio.Future[PresenceHold | None]) -> None:
    if future.cancelled() or future.exception() is not None:
        return
    hold = future.result()
    if hold is not None:
        hold.release()


def _starts_retry(update: Mapping[str, Any]) -> bool:
    """A model-retry wait: the agent works, even before its first content."""
    if update.get("sessionUpdate") != "session_info_update":
        return False
    present, retry = nz.retry_status(update, wk.OPENCODE_RETRY_META)
    return present and retry is not None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="seconds")


def _usage_limit_reset(exc: AcpRpcError) -> tuple[float, str | None] | None:
    """The reset time (epoch seconds) and type of the usage limit that
    refused a prompt, by the shape of the error, whichever agent sent it:

    * claude-agent-acp ≥ 0.107: ``{errorKind: "rate_limit", rateLimit:
      {rateLimitType, resetsAt}}``. Read first: only it names the limit, and
      newer versions send it with the standard code;
    * the ACP quota error (codex-acp ≥ 2.14): code -32003, ``{resetsAt}`` as
      an ISO time;
    * OpenCode ≥ 2.5.1: ``{errorName: "provider.quota", retryAfterMs}``, with
      a code that depends on its version.
    """
    data = exc.data
    if not isinstance(data, dict):
        return None
    limit = _claude_limit_reset(data)
    if limit is not None:
        return limit
    if exc.code == ERR_QUOTA_EXCEEDED:
        moment = nz.iso_moment(data.get("resetsAt"))
        if moment is not None and moment.tzinfo is not None and moment.timestamp() > 0:
            return moment.timestamp(), None
    if data.get("errorName") == "provider.quota":
        delay_ms = data.get("retryAfterMs")
        if isinstance(delay_ms, bool) or not isinstance(delay_ms, int | float):
            return None
        # Bounded before it is added to the clock; NaN fails the check too.
        if 0 < delay_ms <= LIMIT_WAIT_MAX * 1000:
            return time.time() + delay_ms / 1000, None
    return None


def _claude_limit_reset(data: Mapping[str, Any]) -> tuple[float, str | None] | None:
    if data.get("errorKind") != "rate_limit":
        return None
    info = data.get("rateLimit")
    if not isinstance(info, dict):
        return None
    resets_at = info.get("resetsAt")
    if isinstance(resets_at, bool) or not isinstance(resets_at, int | float):
        return None
    resets_at = float(resets_at)
    if not math.isfinite(resets_at) or resets_at <= 0:
        return None
    if resets_at > 1e12:
        # Milliseconds.
        resets_at /= 1000
    limit_type = info.get("rateLimitType")
    return resets_at, limit_type if isinstance(limit_type, str) and limit_type else None


def _prompt_blocks(
    text: str, images: list[dict[str, str]], mentions: Sequence[_Mention] = ()
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if text:
        blocks.append({"type": "text", "text": text})
    for img in images:
        blocks.append({"type": "image", "mimeType": img["mime"], "data": img["data"]})
    for mention in mentions:
        uri = Path(mention.abs_path).as_uri()
        link: dict[str, Any] = {
            "type": "resource_link",
            # A folder's URI ends with "/", so a replay can tell it apart.
            "uri": uri + "/" if mention.is_dir else uri,
            "name": mention.path.rsplit("/", 1)[-1],
            "title": mention.path,
        }
        if not mention.is_dir:
            # Only a type the host's table gets right: it maps ``.ts`` to
            # video/mp2t on many hosts. Without one an agent reads text.
            mime, _ = mimetypes.guess_type(mention.path)
            if mime and (mime.startswith(("text/", "image/")) or mime in _LINK_MIMES):
                link["mimeType"] = mime
        blocks.append(link)
    return blocks


def _resolve_mention(cwd: str, real_root: str, raw: Any) -> _Mention | None:
    """``raw`` as a mention of a path that exists inside the session folder
    ``cwd`` (real path ``real_root``), or None: absolute paths, ``..``, and
    symlinks that lead out of the folder are refused."""
    if not isinstance(raw, str) or not raw or len(raw) > MENTION_PATH_MAX or "\0" in raw:
        return None
    if raw.startswith(("/", "\\")) or _DRIVE_PREFIX.match(raw) or os.path.isabs(raw):
        return None
    # On POSIX a "\" is part of a file name, which the listing offers as is.
    rel = (raw.replace("\\", "/") if os.sep == "\\" else raw).rstrip("/")
    parts = rel.split("/")
    if not rel or any(part in ("", ".", "..") for part in parts):
        return None
    joined = os.path.normpath(os.path.join(cwd, *parts))
    try:
        real = os.path.realpath(joined)
        root = os.path.normcase(real_root)
        if not os.path.exists(real) or os.path.commonpath([root, os.path.normcase(real)]) != root:
            return None
        is_dir = os.path.isdir(real)
    except (OSError, ValueError):
        return None
    return _Mention(path=rel, abs_path=joined, is_dir=is_dir)
