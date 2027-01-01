"""Outbound WebSocket relay client connecting the agent to a Central Server.

The agent connects TO the Central Server's ``/ws/agent-tunnel`` endpoint,
authenticates, and multiplexes all session I/O, session-list updates, and
events through a single binary-envelope tunnel.  The existing direct-connection
mode (mobile connects to agent via LAN) continues to work alongside the relay.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import ssl
import struct
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import certifi
import orjson
import websockets
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from mobaide._ws_liveness import StampedConnection, abort_transport, wait_for_silence

from mobaide.core.cli_launcher import (
    await_model_cache_warmup,
    build_cli_capabilities,
    refresh_stale_model_caches,
    CliAuthRequiredError,
    CliBinaryNotFoundError,
    prepend_path_dir,
)
from mobaide.core.codex_auth import codex_login_with_api_key
from mobaide.core.session_manager import MaxSessionsError
from mobaide.core.models import (
    CustomCommandUnresolvedError,
    SessionConfig,
    SessionEvent,
    SessionState,
    resolve_spawn_args,
    session_to_wire_dict,
)
from mobaide.core.workspaces_store import safe_path_exists
from mobaide.core.shell import resolve_default_shell

from pydantic import ValidationError

from mobaide.agent.workspaces.models import (
    WorkspaceUpdateModel,
    WorkspaceWriteModel,
    ReorderRequest,
)
from mobaide.agent.workspaces.service import (
    DuplicateWorkspaceError,
    WorkspaceInUseError,
    ReorderSetMismatchError,
    create_workspace,
    delete_workspace,
    list_workspaces,
    reorder_workspaces,
    update_workspace,
)

from mobaide.agent.git.changes_conflicts import (
    get_session_conflict,
    resolve_session_conflict,
    restore_session_conflict,
    take_session_conflict,
)
from mobaide.agent.fs.models import FS_CAPABILITIES
from mobaide.agent.restart import request_restart
from mobaide.agent.updater import newer_version
from mobaide.agent.fs.service import FsListError, list_dirs
from mobaide.agent.fs.session_files import list_session_files
from mobaide.agent.git.changes_jobs import job_registry
from mobaide.agent.git.changes_models import (
    GIT_CAPABILITIES,
    GitCommitRequest,
    GitConflictResolveRequest,
    GitConflictRestoreRequest,
    GitConflictTakeRequest,
    GitDiscardRequest,
    GitPathsRequest,
    GitPullRequest,
    GitPushRequest,
    GitRebaseRequest,
)
from mobaide.agent.git.changes_mutations import (
    commit_session,
    discard_session_paths,
    get_session_commit_context,
    stage_session_paths,
    unstage_session_paths,
)
from mobaide.agent.git.changes_rebase import (
    abort_session_rebase,
    continue_session_rebase,
    skip_session_rebase,
    start_session_rebase,
)
from mobaide.agent.git.changes_service import (
    get_session_git_diff,
    get_session_git_status,
)
from mobaide.agent.git.changes_service import (
    http_error_for as git_changes_http_error_for,
)
from mobaide.agent.git.delete_jobs import delete_job_registry
from mobaide.agent.sessions.stop import stop_session as stop_session_and_worktree
from mobaide.agent.git.models import (
    BusyByResponse,
    GitBranchCreateRequest,
    GitCheckoutRequest,
    GitDeleteRequest,
    GitItemsQuery,
    GitItemsResponse,
    WorktreeBasesQuery,
)
from mobaide.agent.git.service import (
    GitItemBusyError,
    checkout_ref,
    create_branch,
    delete_git_items,
    list_git_items,
    list_worktree_bases,
)
from mobaide.linear.client import LinearApiClient
from mobaide.linear.rate_limiter import LinearRateLimiter

from mobaide.agent.autoscan.models import (
    AUTOSCAN_CAPABILITIES,
    GitHubSetupRequest,
    SaveTemplateRequest,
    StartScanRequest,
)
from mobaide.agent.autoscan.service import (
    delete_template,
    github_labels_for,
    github_status_for,
    list_templates,
    save_template,
    start_github_setup,
    template_not_found,
)
from mobaide.agent.autoscan.templates import TemplateLimitError
from mobaide.linear.sources import AutoScanSourceError
from mobaide.agent.autoscan.stream import run_autoscan_stream
from mobaide.agent.codex.models import CodexLoginRequest
from mobaide.agent.sessions.models import (
    AntigravityOptionsModel,
    OpenCodeOptionsModel,
    ClaudeOptionsModel,
    CodexOptionsModel,
    CopilotOptionsModel,
    CursorOptionsModel,
    JunieOptionsModel,
    PiOptionsModel,
    ChatRespondRequest,
    CreateSessionRequest,
)
from mobaide.agent.ws.session_list import (
    _serialize_sessions as _list_session_dicts,
)
from mobaide.linear.scanner import (
    AutoScanAlreadyRunning,
    AutoScanCapacityReached,
)
from mobaide.linear.worktree import WorktreeCreationError
from mobaide.agent.settings.models import (
    AGENT_SETTINGS_CAPABILITIES,
    AntigravityKeyRequest,
    AntigravityUseForRequest,
    ContinueInterruptedChatsRequest,
    KeepAwakeSettingsRequest,
    PreviewsSettingsRequest,
)
from mobaide.agent.settings.service import (
    EVENT_TYPE as AGENT_SETTINGS_EVENT,
    AgentSettingsError,
    AgentSettingsService,
    SettingsCaller,
)
from mobaide.preview.models import PREVIEWS_EVENT, CreatePreviewRequest
from mobaide.preview.service import PreviewError, PreviewService
from mobaide.preview.socket import PREVIEW_SOCKET_PATH, PreviewSocket
from mobaide.voice.errors import VoiceError
from mobaide.voice.errors import http_error_for as voice_http_error_for
from mobaide.voice.models import (
    VOICE_CAPABILITIES,
    VoiceCleanupRequest,
    VoiceCleanupSettingsRequest,
    VoiceDictationAudioRequest,
    VoiceDictationCreateRequest,
    VoiceDictationFinishRequest,
    VoiceInstallRequest,
)
from mobaide.voice.service import VoiceService
from mobaide.acp.agents import ChatAgentUnavailableError, build_chat_capabilities
from mobaide.acp.wire import (
    FRAME_CHAT,
    chat_request_error,
    is_valid_chat_resume_id,
    FRAME_CHAT_COMMAND,
    LEGACY_CLIENT_NOTICE,
    is_chat_session,
    answer_chat_request,
    delete_chat_session,
    list_chat_sessions,
    match_chat_respond_route,
    match_chat_session_route,
    match_chat_sessions_route,
)

from mobaide import __version__
from mobaide.secure_channel.connections import CLOSE_OPEN_REFUSED, SecureConnections
from mobaide.secure_channel.orders import is_secure_api_path
from mobaide.secure_channel.state import SecureChannelState
from mobaide.secure_channel.store import SecureSettings
from mobaide.agent.custom_types.models import (
    CUSTOM_AGENT_TYPES_CAPABILITIES,
    CUSTOM_AGENT_TYPES_EVENT,
    CreateCustomAgentTypeRequest,
    UpdateCustomAgentTypeRequest,
)
from mobaide.agent.custom_types.store import CustomAgentTypesStore
from mobaide.agent.custom_types.service import (
    NOT_FOUND_DETAIL as CUSTOM_TYPE_NOT_FOUND,
    CustomTypeConflict,
    CustomTypeNotFound,
    create_type as create_custom_type,
    delete_type as delete_custom_type,
    list_payload as custom_types_payload,
    resolve_launch as resolve_custom_launch,
    update_type as update_custom_type,
)
from .config import RelayConfig
from .secure_handlers import (
    SECURE_STREAM_PREFIX,
    RequestIdMemory,
    open_secure_handler,
    record_device_enrolled,
)
from .envelope import (
    CH_AUTOSCAN,
    CH_CONTROL,
    CH_EVENTS,
    CH_SECURE,
    CH_SESSION_IO,
    CH_SESSIONS_LIST,
    MIN_CLIENT_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    SECURE_CHANNEL_REQUIRED_REASON,
    SUPPORTED_PROTOCOL_VERSIONS,
    decode,
    encode,
)

logger = logging.getLogger(__name__)

# Env opt-in permitting a cleartext ws:// relay (loopback / local E2E only).
# Mirrors the cleartext-refusal precedent in ``install_paths.py`` /
# ``pairing_monitor.py``. ``MOBAIDE_ENV=test`` implies this opt-in.
ALLOW_INSECURE_WS_ENV = "MOBAIDE_AGENT_ALLOW_INSECURE_WS"


def _build_relay_ssl_context(
    server_url: str, *, allow_insecure_ws: bool,
) -> ssl.SSLContext | None:
    """Return the per-connection TLS context for the relay tunnel.

    The agent owns its TLS trust store instead of depending on the host
    interpreter's default CA bundle: a python.org macOS build whose bundled
    *Install Certificates.command* never ran has an empty store and would fail
    to verify a valid public cert. So ``wss://`` always gets an explicit
    certifi-backed verifying context.

    ``ws://`` (cleartext) returns ``None`` and is **refused** unless
    ``allow_insecure_ws`` is set (``MOBAIDE_AGENT_ALLOW_INSECURE_WS=1`` or
    ``MOBAIDE_ENV=test``) — a misconfigured production relay URL fails loudly at
    boot instead of silently downgrading to plaintext. A verifying context is
    never returned for a non-TLS URL (``websockets`` rejects that), and
    ``CERT_NONE``/insecure never reaches ``wss://``.

    The scheme is matched case-insensitively: ``websockets`` normalizes scheme
    case (``WS://`` connects plaintext, ``WSS://`` secure), so a case-sensitive
    check would let an uppercase scheme slip past this gate — connecting
    ``WS://`` in plaintext without the opt-in, or routing ``WSS://`` through
    ``websockets``' default system trust store instead of certifi.
    """
    scheme = urlsplit(server_url).scheme.lower()
    if scheme == "wss":
        return ssl.create_default_context(cafile=certifi.where())
    if scheme == "ws":
        if not allow_insecure_ws:
            raise RuntimeError(
                f"Relay server_url uses cleartext ws:// ({server_url!r}); refused "
                f"by default. Set {ALLOW_INSECURE_WS_ENV}=1 or run with "
                f"MOBAIDE_ENV=test to allow a plaintext relay (loopback / local "
                f"testing only)."
            )
        return None
    # Any other scheme: no TLS context — websockets surfaces the error itself.
    return None

# Voice proxy requests run as their own tasks instead of inline in the tunnel
# reader: ``finish`` may wait up to 20 s for the transcript, and an inline
# await would stall input to every session meanwhile. Bounded so a flood of
# requests cannot pile up tasks.
_VOICE_PATH_PREFIX = "/api/voice/"
MAX_VOICE_PROXY_TASKS = 32
MAX_CHAT_PROXY_TASKS = 8
# Auto Scan routes that ask GitHub or Linear (``gh`` status, labels, setup,
# a scan start that checks its tracker, the wizard's Linear labels and
# states) also run aside. The bound answers before the central server's
# 30 s proxy timeout.
MAX_AUTOSCAN_PROXY_TASKS = 4
_AUTOSCAN_PROXY_TIMEOUT = 25.0
_AUTOSCAN_GITHUB_PREFIX = "/api/autoscan/github/"
_AUTOSCAN_TEMPLATES = "/api/autoscan/templates"
_AUTOSCAN_TEMPLATE_ROUTE = re.compile(r"^/api/autoscan/templates/([^/]+)$")
_LINEAR_DISCOVERY_ROUTE = re.compile(r"^/api/projects/[^/]+/linear/(labels|states)$")
# The synchronous workspace delete batch runs aside too: removing many
# worktrees takes minutes, and an inline await freezes the whole tunnel —
# even the Git screen's own list request — until it ends.
_GIT_ITEMS_DELETE_ROUTE = re.compile(r"^/api/projects/[^/]+/git/items:delete$")
MAX_GIT_PROXY_TASKS = 4
# The base-branch listing fetches the remotes first, so it runs aside too, in
# its own set: four long delete batches must not turn the picker into a 503.
_GIT_WORKTREE_BASES_ROUTE = re.compile(r"^/api/projects/[^/]+/git/worktree-bases$")
MAX_WORKTREE_BASES_TASKS = 4
# Every other git route runs aside as well: a commit waits for the hooks of
# the repository, and a rebase, status or diff can take as long on a large one.
_GIT_ROUTE = re.compile(r"^/api/(?:sessions|projects)/[^/]+/git/")
MAX_GIT_ROUTE_TASKS = 16
# The composer's @ suggestions list a session's folder: git or a walk can
# take seconds on a large tree, so they run aside too.
_SESSION_FILES_ROUTE = re.compile(r"^/api/sessions/([^/]+)/files$")
MAX_FILES_PROXY_TASKS = 8
# ``GET /api/version`` may wait on a CLI model refresh, so it runs aside from
# the tunnel reader. Waiters share one refresh, so the cap only bounds memory;
# a low one would 503 devices reconnecting together after a restart.
MAX_VERSION_PROXY_TASKS = 32
# "Install now" downloads and builds a release, which takes minutes, so it
# runs aside too. One at a time: a second tap while one installs gets a 503.
_FORCE_UPDATE_PATH = "/api/agent/update/force_now"
MAX_UPDATE_PROXY_TASKS = 1
# Session creation runs aside as well: a worktree create fetches from the
# remote and holds the repo lock, and an inline await would freeze input to
# every session and the pings until it ends.
MAX_SESSION_CREATE_TASKS = 8
# A stop waits for the child to exit, up to the grace period, so stops run
# aside as well: one slow stop must not hold up every other request. A stop
# removes its session at once, so the stops in flight stay below the session
# count, and the cap only bounds a client that repeats them.
_SESSION_STOP_ROUTE = re.compile(r"^/api/sessions/([^/]+)$")
MAX_SESSION_STOP_TASKS = 64
_VOICE_ROUTE = re.compile(r"^/api/voice/(status|install|install/cancel|model|dictations|cleanup|cleanup/settings)$")
_VOICE_DICTATION_ROUTE = re.compile(r"^/api/voice/dictations/([^/]+)(?:/(audio|finish))?$")
# Applying keep-awake on Linux starts an inhibitor and waits for it to take
# its lock, so these routes run aside from the tunnel reader too.
_AGENT_SETTINGS_PATH = "/api/agent/settings"
_AGENT_SETTINGS_PATHS = frozenset(
    {
        _AGENT_SETTINGS_PATH,
        _AGENT_SETTINGS_PATH + "/keep_awake",
        _AGENT_SETTINGS_PATH + "/antigravity_key",
        _AGENT_SETTINGS_PATH + "/antigravity_use_for",
        _AGENT_SETTINGS_PATH + "/previews",
        _AGENT_SETTINGS_PATH + "/continue_interrupted_chats",
    }
)
MAX_SETTINGS_PROXY_TASKS = 8
# A grant checks the port with a TCP connect and the list scans the session's
# processes, so preview routes run aside too.
_PREVIEWS_PATH = "/api/previews"
_PREVIEW_GRANT_ROUTE = re.compile(r"^/api/previews/([^/]+)$")
MAX_PREVIEW_PROXY_TASKS = 8

# PTY frame type bytes — must stay in sync with agent/ws/session_io.py.
FRAME_OUTPUT = b"o"
FRAME_INPUT = b"i"
FRAME_RESIZE = b"r"
FRAME_EXECUTE = b"x"
FRAME_SUBMIT = b"m"
FRAME_STATE = b"s"
FRAME_REPLAY = b"b"
FRAME_REPLAY_END = b"e"

# Bound on each session's inbound PTY-frame queue. Input is human-rate;
# the bound only guards memory if a PTY write wedges. Overflow drops the
# frame with a warning (mirrors the autoscan inbox policy).
INPUT_QUEUE_MAXSIZE = 256

_EVENT_TO_STATUS = {
    "started": "running",
    "stopped": "stopped",
    "error": "crashed",
}

# Fields whose raw input must never be echoed back in a validation error —
# mirrors the handler registered in ``agent/app.py`` so direct HTTP and
# relay-forwarded 422 responses have identical redaction guarantees.
_SECRET_VALIDATION_FIELDS = frozenset({"linear_api_key", "api_key"})


def _input_carries_secret(value: object, secret_fields: frozenset[str]) -> bool:
    """True if a validation error's ``input`` payload embeds a secret field.

    Mirrors the agent ``app.py`` helper: the ``loc`` check misses body-level
    errors (a malformed body is reported at ``loc=("body",)`` with the whole raw
    body as ``input``), so walk the parsed payload to catch a secret nested under
    a key ``loc`` never names.
    """
    if isinstance(value, dict):
        return any(
            key in secret_fields or _input_carries_secret(val, secret_fields)
            for key, val in value.items()
        )
    if isinstance(value, list):
        return any(_input_carries_secret(item, secret_fields) for item in value)
    return False


def _scrub_validation_errors(exc: "ValidationError") -> list[dict[str, object]]:
    """Return Pydantic error records with raw inputs stripped from secret fields."""
    scrubbed: list[dict[str, object]] = []
    for err in exc.errors():
        loc = err.get("loc", ())
        cleaned: dict[str, object] = dict(err)
        if any(part in _SECRET_VALIDATION_FIELDS for part in loc) or _input_carries_secret(
            err.get("input"), _SECRET_VALIDATION_FIELDS
        ):
            cleaned.pop("input", None)
        ctx = cleaned.get("ctx")
        if isinstance(ctx, dict):
            # A model_validator's `raise ValueError(...)` surfaces here as the
            # raw exception instance under ctx["error"], which json.dumps on
            # the proxy-response path cannot serialize — stringify every value.
            cleaned["ctx"] = {k: str(v) for k, v in ctx.items()}
        scrubbed.append(cleaned)
    return scrubbed

_STATE_MAP = {
    SessionState.STARTING: "starting",
    SessionState.RUNNING: "running",
    SessionState.STOPPING: "stopping",
    SessionState.STOPPED: "stopped",
    SessionState.CRASHED: "crashed",
}

MAX_AUTOSCAN_STREAMS = 10

# The answer of an agent in strict mode to a plaintext request of the relay.
SECURE_CHANNEL_REQUIRED = SECURE_CHANNEL_REQUIRED_REASON
# How often a tunnel reads the mode and the previews choice, so a change at the
# computer applies soon.
MODE_WATCH_SECONDS = 2.0


class _RelayInput(bytes):
    """Session input that the relay sent in plaintext. Secure input shares the
    session's input queue; strict mode drops only this kind, also when it was
    queued before the mode changed."""


def _settings_caller(ctrl: dict) -> SettingsCaller:
    """Only the request channel sets the two callables: JSON of the relay cannot."""
    if not callable(ctrl.get("_reply")):
        return "relay"
    is_browser = ctrl.get("_is_browser")
    return "phone" if callable(is_browser) and not is_browser() else "browser"


UNKNOWN_SESSION_NOTIFY_CAP = 256


class ProtocolIncompatibleError(ConnectionError):
    """Raised when the relay rejects the agent's ``protocol_version``.

    Carries the server-provided ``manifest_url`` hint (when present in
    the ``incompatible`` payload) so the connect loop's recovery
    callback can prefer it over the agent-side derived URL. The hint
    is a relative path (e.g. ``/api/v1/agent/manifest.json``) — callers
    must resolve it against the relay's HTTPS origin.
    """

    def __init__(self, reason: str, *, manifest_url_hint: str | None = None) -> None:
        super().__init__(f"Relay rejected protocol version: {reason}")
        self.reason = reason
        self.manifest_url_hint = manifest_url_hint


class AgentUninstallRequested(ConnectionError):
    """Raised when the relay answers the auth handshake with
    ``agent_uninstall``: this agent was removed from its account and asked
    to uninstall itself while it was offline."""


class RelayReadTimeout(ConnectionError):
    """Raised when the tunnel brought no data for ``read_timeout``
    seconds: the path is gone without a reset."""


# The connection of the relay tunnel: it stamps each read for the watchdog.
_TunnelConnection = StampedConnection


# Control-frame type for the relay's uninstall order; the relay sends it on
# the live tunnel and as its reply to a removed agent's auth.
AGENT_UNINSTALL_TYPE = "agent_uninstall"

# The control messages that strict mode still takes from the relay: they run
# no request and return no session content.
_STRICT_ALLOWED_CONTROL_TYPES = frozenset({
    "ping",
    "plaintext_streams",
    "secure_open",
    "secure_close",
    "close_autoscan",
    "mobile_session_detach",
    "agent_manifest_update",
    AGENT_UNINSTALL_TYPE,
})
# The plaintext requests that answer the relay with a refusal of their own.
# A type in neither set is dropped in strict mode before any handler, so a
# message type that a later change adds is refused until it is listed here.
_STRICT_ANSWERED_CONTROL_TYPES = frozenset({
    "create_session",
    "stop_session",
    "proxy_request",
    "open_autoscan",
    "mobile_session_attach",
    "request_events_snapshot",
})


def _validate_adhoc_cwd_or_error(cwd: str) -> str | None:
    """Return a human-readable error string if ``cwd`` is unfit for an
    ad-hoc launch, else ``None``.

    Mirrors :func:`mobaide.agent.sessions.router._validate_adhoc_cwd` —
    the duplication is intentional (same rationale as the
    ``FileNotFoundError`` handling at lines 752–766 below): the relay
    must remain independently importable from the FastAPI app.
    """
    if not cwd:
        return "Custom path cannot be empty"
    p = Path(cwd)
    if not p.is_absolute():
        return f"Custom path must be absolute: {cwd}"
    if not p.exists():
        return f"Custom path does not exist: {cwd}"
    if not p.is_dir():
        return f"Custom path is not a directory: {cwd}"
    return None


def _state_frame(status: str, pid: int | None = None) -> bytes:
    payload: dict[str, object] = {"status": status}
    if pid is not None:
        payload["pid"] = pid
    return FRAME_STATE + json.dumps(payload).encode("utf-8")


def session_handshake_frames(session: Any):
    """The frames a client gets when it attaches: state, then the replay.

    ``FRAME_REPLAY``, the output chunks, ``FRAME_REPLAY_END``. The plaintext
    tunnel and each secure connection send the same frames.
    """
    yield _state_frame(_STATE_MAP.get(session.state, "running"), session.pid)
    yield FRAME_REPLAY
    if is_chat_session(session):
        # Chat clients ask for the timeline with a ``sync`` command; a client
        # without chat support shows this notice instead.
        yield FRAME_OUTPUT + LEGACY_CLIENT_NOTICE
        yield FRAME_REPLAY_END
        return
    # The ring is DA-stripped at write time inside ``_append_ring``;
    # ``iter_ring_chunks`` takes a single snapshot of the (already clean) ring
    # and yields chunks of ``REPLAY_CHUNK_BYTES`` each.
    emitted_any = False
    for chunk in session.iter_ring_chunks():
        yield FRAME_OUTPUT + chunk
        emitted_any = True
    if not emitted_any:
        yield FRAME_OUTPUT
    yield FRAME_REPLAY_END


def replay_snapshot(session: Any) -> tuple[list[bytes], int]:
    """The handshake frames of an attach and the session's ``output_seq`` at
    that moment, taken together with no await between them."""
    frames = list(session_handshake_frames(session))
    seq = getattr(session, "output_seq", 0)
    return frames, seq if isinstance(seq, int) else 0


def in_replay(event: SessionEvent, replayed_seq: int) -> bool:
    """Whether a replay taken at ``replayed_seq`` already holds ``event``.

    Sent after the replay end, its output would be drawn a second time.
    """
    return event.seq is not None and event.seq <= replayed_seq


class _Replay(NamedTuple):
    """The handshake frames of one attach, queued for the session's bridge
    pump: live output sent between two replay chunks would be drawn inside
    the replayed history."""

    frames: list[bytes]


def _queue_replay(queue: asyncio.Queue, replay: _Replay, replayed_seq: int) -> None:
    """Put ``replay`` in the bridge queue, behind the events already in it.

    Never beside the queue: the pump can be in the middle of an earlier
    replay, and a second writer would mix the two. A full queue holds only
    events from before the snapshot. The output events the replay holds make
    room; if that is not enough, the oldest events go, since the replay's
    state frame is newer than all of them.
    """
    try:
        queue.put_nowait(replay)
        return
    except asyncio.QueueFull:
        pass
    kept = []
    while not queue.empty():
        event = queue.get_nowait()
        if isinstance(event, _Replay) or not in_replay(event, replayed_seq):
            kept.append(event)
    del kept[: max(0, len(kept) + 1 - queue.maxsize)]
    for event in kept:
        queue.put_nowait(event)
    queue.put_nowait(replay)


async def session_event_frame(
    session_manager: Any, session_id: str, event: SessionEvent
) -> bytes | None:
    """The session frame for one live event, or ``None`` when it has none.

    The plaintext tunnel and each secure connection send the same frames.
    """
    if event.event_type == "output" and event.data:
        return FRAME_OUTPUT + event.data
    if event.event_type == "chat" and event.data:
        return FRAME_CHAT + event.data
    if event.event_type in _EVENT_TO_STATUS:
        session = await session_manager.get_session(session_id)
        return _state_frame(
            _EVENT_TO_STATUS[event.event_type], session.pid if session else None
        )
    return None


def _attention_user_event(
    payload: object, *, plaintext_copy: bool = True
) -> dict[str, object] | None:
    """Build the CH_CONTROL ``user_event`` wake notice for a
    ``session.attention`` bus event, or ``None`` when the bus payload is
    malformed.

    The full alert goes to devices inside the secure channel; this notice only
    lets the relay wake a device. ``plaintext_copy`` adds the title and the
    workspace for apps from before the secure channel; strict mode leaves them
    out. The server stamps ``agent_id`` itself, so it is absent here.
    """
    if not isinstance(payload, dict):
        return None
    session = payload.get("session")
    if not isinstance(session, dict):
        return None
    session_id = session.get("session_id")
    reason = session.get("attention")
    if not isinstance(session_id, str) or not session_id:
        return None
    if not isinstance(reason, str) or not reason:
        return None
    slim: dict[str, object] = {"session_id": session_id, "reason": reason}
    if plaintext_copy:
        for key in ("title", "project_name", "exit_reason", "kind", "kind_label"):
            value = session.get(key)
            if value is not None:
                slim[key] = value
    # Never the request's title: it can hold the command itself, and an APNs
    # alert built from this payload passes through Apple.
    request = session.get("attention_request")
    if isinstance(request, dict) and isinstance(request.get("id"), str) and request["id"]:
        slim["request_id"] = request["id"]
        tool_kind = request.get("tool_kind")
        if isinstance(tool_kind, str) and tool_kind:
            slim["request_tool_kind"] = tool_kind
    return {
        "type": "user_event",
        "kind": "session.attention",
        "payload": slim,
    }


def _attention_cleared_user_event(session_id: str) -> dict[str, object]:
    """The CH_CONTROL ``user_event`` that ends an announced attention: the
    user answered it, or its session is gone. Clients drop the alert."""
    return {
        "type": "user_event",
        "kind": "session.attention_cleared",
        "payload": {"session_id": session_id},
    }


def _cleared_attention_ids(event: Any, announced: set[str]) -> list[str]:
    """The announced sessions that a bus event shows without attention or
    no longer lists. ``sessions.changed`` carries the whole list, so a
    session missing from it was removed."""
    if not announced or not isinstance(event.payload, dict):
        return []
    if event.type == "session.updated":
        session = event.payload.get("session")
        if not isinstance(session, dict):
            return []
        session_id = session.get("session_id")
        if isinstance(session_id, str) and session_id in announced and not session.get("attention"):
            return [session_id]
        return []
    if event.type == "sessions.changed":
        sessions = event.payload.get("sessions")
        if not isinstance(sessions, list):
            return []
        attention = {
            s.get("session_id"): s.get("attention") for s in sessions if isinstance(s, dict)
        }
        return [sid for sid in sorted(announced) if not attention.get(sid)]
    return []


class RelayClient:
    """Manages the outbound WebSocket connection to a Central Server relay.

    Responsibilities:
    - Authenticate with the central server and maintain a persistent tunnel
    - Reconnect with exponential backoff on disconnection
    - Bridge local session I/O through the tunnel (both directions)
    - Forward session-list updates and EventBus events through the tunnel
    - Handle control messages (ping, create_session, stop_session)
    """

    def __init__(
        self,
        config: RelayConfig,
        session_manager: Any,  # SessionManager
        event_bus: Any,  # EventBus
        broadcaster: Any,  # SessionListBroadcaster
        app_state: Any,  # FastAPI app.state (for fanout access)
        allow_insecure_ws: bool = False,
        secure_channel: SecureChannelState | None = None,
        secure_settings: SecureSettings | None = None,
    ) -> None:
        self._config = config
        self._session_manager = session_manager
        self._event_bus = event_bus
        self._broadcaster = broadcaster
        self._app_state = app_state
        # Per-config TLS context, built once here instead of at module import.
        # wss:// → certifi-verifying context; ws:// → None (refused unless
        # allow_insecure_ws). Raises now so a bad relay URL fails at boot.
        self._ssl_context = _build_relay_ssl_context(
            config.server_url, allow_insecure_ws=allow_insecure_ws,
        )

        self._ws: ClientConnection | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False

        # Per-connection concurrent tasks (reset on each connection).
        self._heartbeat_task: asyncio.Task | None = None
        self._event_fwd_task: asyncio.Task | None = None
        self._sesslist_fwd_task: asyncio.Task | None = None
        self._session_watch_task: asyncio.Task | None = None

        # Session bridge state: session_id -> bridge pump task, and the
        # pump's queue and tunnel. An attach puts its replay in that queue,
        # so one task sends every frame of the session in order.
        self._bridges: dict[str, asyncio.Task] = {}
        self._bridge_queues: dict[str, tuple[asyncio.Queue, ClientConnection]] = {}
        # Sessions whose queued replay the pump has not taken yet.
        self._pending_replays: set[str] = set()
        # The ``output_seq`` of each session's last replay on the tunnel: the
        # pump drops the events that replay holds.
        self._replayed_seq: dict[str, int] = {}

        # Inbound PTY-frame dispatch: session_id -> (queue, consumer task).
        # CH_SESSION_IO frames must not be awaited inline in the tunnel
        # reader — write_submit/write_execute sleep 0.2-0.3 s, and an inline
        # await would head-of-line block every other session and all
        # CH_CONTROL traffic. One FIFO queue + one consumer per session
        # keeps the per-session ordering invariant (raw input can never
        # overtake a queued submit) while the tunnel loop stays non-blocking.
        self._input_queues: dict[str, asyncio.Queue[bytes]] = {}
        self._input_pumps: dict[str, asyncio.Task] = {}

        # Per-mobile auto-scan subscriptions: subscription_id -> stream task.
        # Each mobile device opens its own /relay/ws/autoscan/{agent_id}
        # connection, which the central server tags with a fresh
        # subscription_id and forwards as CH_AUTOSCAN envelopes; we run
        # one run_autoscan_stream task per subscription, owning its own
        # inbox queue for mobile-to-agent text frames.
        self._autoscan_streams: dict[str, asyncio.Task] = {}
        self._autoscan_inboxes: dict[str, asyncio.Queue[str]] = {}

        # In-flight ``/api/voice/*`` proxy requests. They outlive a reconnect
        # (the reply goes out on whichever tunnel is live when they finish)
        # and are cancelled only by ``stop()``.
        self._voice_proxy_tasks: set[asyncio.Task] = set()
        self._settings_proxy_tasks: set[asyncio.Task] = set()
        self._preview_proxy_tasks: set[asyncio.Task] = set()
        # In-flight ``/api/chat/{kind}/sessions`` listings, run aside for the
        # same reason (the first one starts the agent process).
        self._chat_proxy_tasks: set[asyncio.Task] = set()
        self._autoscan_proxy_tasks: set[asyncio.Task] = set()
        # In-flight ``POST /api/projects/{name}/git/items:delete`` batches.
        self._git_proxy_tasks: set[asyncio.Task] = set()
        self._worktree_bases_tasks: set[asyncio.Task] = set()
        # In-flight requests to the other git routes.
        self._git_route_tasks: set[asyncio.Task] = set()
        # In-flight ``GET /api/sessions/{id}/files`` listings.
        self._files_proxy_tasks: set[asyncio.Task] = set()
        # In-flight ``GET /api/version`` probes (may wait on a model refresh).
        self._version_proxy_tasks: set[asyncio.Task] = set()
        # In-flight "Install now" requests, and manifest pointers handed to
        # the updater: staging a release must not stop the tunnel reader.
        self._update_proxy_tasks: set[asyncio.Task] = set()
        self._manifest_tasks: set[asyncio.Task] = set()
        # In-flight session creates (``POST /api/sessions`` and the legacy
        # ``create_session`` control message).
        self._session_create_tasks: set[asyncio.Task] = set()
        # Not cancelled in stop(): a stop cancelled after it removed its
        # session would leave the child running, out of the manager's reach.
        self._session_stop_tasks: set[asyncio.Task] = set()

        # Latest manifest pointer received from central_server (auth_ok or a
        # mid-connection ``agent_manifest_update`` control frame). Consumed by
        # the staged-binary auto-updater. Never raises on absence.
        self._latest_manifest: dict[str, object] | None = None
        self._on_manifest_update: Any | None = None
        # Callback fired when the relay rejects on protocol-incompatible
        # (close code 4002). Receives the optional ``manifest_url_hint``
        # the server may have placed in the ``incompatible`` payload.
        # Wired by the agent's lifespan to ``run_https_update_check``
        # against the env-derived manifest URL; the hint, when present,
        # takes priority. Exceptions are logged and never propagated
        # back into the reconnect loop.
        self._on_protocol_incompatible: Any | None = None
        # Fired once when the relay orders this agent to uninstall itself.
        # Wiring it is also what advertises the ``uninstall`` capability.
        self._on_uninstall_requested: Any | None = None
        self._uninstall_task: asyncio.Task | None = None
        self._unknown_control_type_total = 0
        self._unknown_session_input_total = 0
        self._unknown_session_notified: set[str] = set()
        # Sessions whose ``session.attention`` user event went out and whose
        # ``session.attention_cleared`` has not. Kept across reconnects, so a
        # clear missed while the tunnel was down is still sent on the next one.
        self._attention_announced: set[str] = set()

        # Requests that the tunnel reader used to run one at a time still run
        # one at a time, now that devices also send them on their own
        # request-channel connections.
        self._inline_proxy_lock = asyncio.Lock()
        # Plaintext listeners at the relay, as the relay reports them
        # (``plaintext_streams``). While a count is zero the agent sends that
        # stream only inside secure connections. A relay from before proto-v8
        # reports nothing, and then every stream goes out as before.
        self._plaintext_demand = False
        self._plaintext_events = 0
        self._plaintext_sessions_list = 0
        self._plaintext_sessions: dict[str, int] = {}
        self._plaintext_list_tasks: set[asyncio.Task] = set()
        # Secure channel connections (proto-v8). ``None`` when this agent has
        # no usable key store: it then speaks only the plaintext paths.
        self._secure: SecureConnections | None = None
        self._request_ids = RequestIdMemory()
        # Request-channel requests that started. Each one runs to its end
        # when its device connection closes, as a proxy request does: a
        # half-run request with a claimed ID would answer a repeat with a
        # false "it ran". Only stop() cancels them.
        self._secure_request_tasks: set[asyncio.Task] = set()
        # The mode is read also when the key store is unusable: strict mode
        # then refuses everything, which is the safe side.
        self._secure_settings = (
            secure_channel.settings if secure_channel is not None else secure_settings
        )
        self._strict = self._read_strict_mode()
        self._mode_watch_task: asyncio.Task | None = None
        self._mode_notice_tasks: set[asyncio.Task] = set()
        # Read deadline of the tunnel: the reader stamps each frame, and the
        # watchdog aborts a tunnel that brings none for ``read_timeout`` s.
        self._last_frame_at = 0.0
        self._read_timed_out = False
        self._read_watchdog_task: asyncio.Task | None = None
        if secure_channel is not None:
            self._secure = SecureConnections(
                agent_id=lambda: self._config.agent_id,
                agent_key=secure_channel.agent_key,
                devices=secure_channel.devices,
                directory=secure_channel.directory,
                send_frame=self._send_secure_frame,
                request_close=self._request_secure_close,
                open_handler=lambda conn: open_secure_handler(self, conn),
                on_enrolled=record_device_enrolled,
                settings=secure_channel.settings,
            )
        previews = getattr(app_state, "previews", None)
        self._previews = previews if isinstance(previews, PreviewService) else None
        self._preview_socket: PreviewSocket | None = None
        if self._previews is not None:
            self._preview_socket = PreviewSocket(
                service=self._previews,
                url=config.server_url.rstrip("/") + PREVIEW_SOCKET_PATH,
                ssl_context=self._ssl_context,
                auth_message=self._preview_auth_message,
                reconnect_base_delay=config.reconnect_base_delay,
                reconnect_max_delay=config.reconnect_max_delay,
                reconnect_stability_threshold=config.reconnect_stability_threshold,
                read_timeout=config.read_timeout,
            )

    async def start(self) -> None:
        """Start the relay client background task."""
        self._stopping = False
        self._task = asyncio.create_task(
            self._connect_loop(),
            name="relay-client",
        )
        logger.info(
            "relay.started server_url=%s agent_id=%s",
            self._config.server_url,
            self._config.agent_id,
        )

    async def stop(self) -> None:
        """Gracefully shut down the relay client."""
        self._stopping = True
        self._cancel_all_subtasks()
        if self._secure is not None:
            self._secure.close_all()
        for task in [
            *self._voice_proxy_tasks,
            *self._settings_proxy_tasks,
            *self._preview_proxy_tasks,
            *self._chat_proxy_tasks,
            *self._autoscan_proxy_tasks,
            *self._git_proxy_tasks,
            *self._worktree_bases_tasks,
            *self._git_route_tasks,
            *self._files_proxy_tasks,
            *self._version_proxy_tasks,
            *self._update_proxy_tasks,
            *self._manifest_tasks,
            *self._session_create_tasks,
            *self._secure_request_tasks,
            *self._mode_notice_tasks,
        ]:
            task.cancel()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._preview_socket is not None:
            await self._preview_socket.stop()
        logger.info("relay.stopped")

    async def _connect_loop(self) -> None:
        """Reconnect loop with stability-gated backoff and decorrelated jitter.

        The backoff state resets to ``reconnect_base_delay`` only after a
        connection survives ``reconnect_stability_threshold`` seconds —
        regardless of HOW it ends. A connection that dies young keeps its
        escalated delay even when it closed cleanly (an instant clean close
        is still a flap). Each sleep is drawn from ``uniform(base, delay*3)``
        capped at ``reconnect_max_delay`` (AWS decorrelated jitter), so when
        a relay restart kills every stable connection at once the herd's
        reconnects spread over ``[base, 3*base]`` instead of landing in the
        same instant.

        On :class:`ProtocolIncompatibleError` the loop fires
        ``self._on_protocol_incompatible`` (if wired) so the HTTPS
        bootstrap can stage an updated release, then pins the next
        delay to exactly ``reconnect_max_delay`` — deliberately skipping
        jitter; retry spread buys nothing when the agent is provably
        wire-incompatible. Hammering the relay faster only generates log
        noise and never succeeds; the recovery path is an HTTPS-driven
        binary swap, not a relay reconnect.
        """
        delay = self._config.reconnect_base_delay
        while not self._stopping:
            started = time.monotonic()
            proto_incompatible = False
            try:
                await self._run_connection()
            except asyncio.CancelledError:
                raise
            except ProtocolIncompatibleError as exc:
                logger.warning("relay.connection_failed: %s", exc)
                if self._on_protocol_incompatible is not None:
                    try:
                        await self._on_protocol_incompatible(exc.manifest_url_hint)
                    except Exception as cb_exc:
                        logger.warning(
                            "relay.protocol_incompatible_callback_failed: %s",
                            cb_exc,
                        )
                proto_incompatible = True
            except AgentUninstallRequested:
                self._request_uninstall()
            except Exception as exc:
                logger.warning("relay.connection_failed: %s", exc)

            if self._stopping:
                break

            uptime = time.monotonic() - started
            if proto_incompatible:
                # If the callback staged a release the updater has
                # already exited; otherwise back off to the max delay
                # to stop the 60s-warning churn the user sees in logs.
                delay = self._config.reconnect_max_delay
            else:
                if uptime >= self._config.reconnect_stability_threshold:
                    delay = self._config.reconnect_base_delay
                delay = min(
                    self._config.reconnect_max_delay,
                    random.uniform(self._config.reconnect_base_delay, delay * 3),
                )

            logger.info(
                "relay.reconnecting delay=%.1fs uptime=%.1fs", delay, uptime
            )
            await asyncio.sleep(delay)

    async def _run_connection(self) -> None:
        """Single connection attempt: connect, authenticate, run tunnel."""
        tunnel_url = self._config.server_url.rstrip("/") + "/ws/agent-tunnel"
        # Per-config context built in __init__: an explicit certifi-verifying
        # context for wss://, or None for an opted-in plaintext ws:// (websockets
        # raises if a context is passed to a non-TLS URL).
        ssl_ctx = self._ssl_context
        async with websockets.connect(
            tunnel_url,
            ssl=ssl_ctx,
            open_timeout=10.0,
            ping_interval=None,  # Application-level pings via CH_CONTROL
            max_size=4 * 1024 * 1024,  # 4 MB max frame
            create_connection=_TunnelConnection,
        ) as ws:
            self._ws = ws

            await self._authenticate(ws)
            logger.info(
                "relay.authenticated agent_id=%s",
                self._config.agent_id,
            )

            self._last_frame_at = time.monotonic()
            self._read_timed_out = False
            if self._preview_socket is not None:
                self._preview_socket.tunnel_up()
            try:
                self._read_watchdog_task = asyncio.create_task(
                    self._read_watchdog(ws), name="relay-read-watchdog"
                )
                self._heartbeat_task = asyncio.create_task(
                    self._heartbeat_loop(ws), name="relay-heartbeat"
                )
                self._event_fwd_task = asyncio.create_task(
                    self._forward_events(ws), name="relay-event-fwd"
                )
                self._sesslist_fwd_task = asyncio.create_task(
                    self._forward_session_list(ws), name="relay-sesslist-fwd"
                )
                self._session_watch_task = asyncio.create_task(
                    self._watch_session_changes(ws), name="relay-session-watch"
                )
                self._mode_watch_task = asyncio.create_task(
                    self._watch_mode(), name="relay-mode-watch"
                )

                await self._bridge_existing_sessions(ws)
                await self._reader(ws)
            except ConnectionClosed:
                if self._read_timed_out:
                    raise RelayReadTimeout(
                        f"No data from the relay for {self._config.read_timeout:.0f} s"
                    ) from None
                raise
            finally:
                self._cancel_all_subtasks()
                self._ws = None
                if self._preview_socket is not None:
                    self._preview_socket.tunnel_down()
                if self._secure is not None:
                    # The relay closes the device side of each connection
                    # when this tunnel goes away.
                    self._secure.close_all()

    def set_manifest_update_callback(self, callback: Any) -> None:
        """Register an async callback fired with (manifest_body, signature_b64,
        latest_version) whenever the central server publishes a new agent
        manifest, either at handshake time or via a mid-connection control
        frame. The body arrives inline (proto-v2 inlined the signed manifest
        on the relay channel — no HTTP fetch on this path). The callback is
        best-effort — exceptions are logged and never propagated to the relay
        reader loop."""
        self._on_manifest_update = callback

    def set_protocol_incompatible_callback(self, callback: Any) -> None:
        """Register an async callback fired when the relay rejects with the
        ``incompatible`` frame (close code 4002).

        Receives one argument — the server-provided ``manifest_url`` hint
        from the rejection payload (or ``None`` if absent). The agent's
        lifespan wires this to the HTTPS-bootstrap update path so a
        protocol-version mismatch self-heals into a binary swap rather
        than looping at the relay layer forever.
        """
        self._on_protocol_incompatible = callback

    def set_uninstall_callback(self, callback: Any) -> None:
        """Register the async no-argument callback run when the relay orders
        this agent to uninstall itself, and advertise the ``uninstall``
        capability in the auth handshake from then on."""
        self._on_uninstall_requested = callback

    def _request_uninstall(self) -> None:
        """Stop reconnecting for good and run the uninstall callback once.

        The callback runs as its own task so the tunnel teardown that
        follows the order cannot cancel it half-way.
        """
        self._stopping = True
        if self._uninstall_task is not None:
            return
        logger.warning("relay.uninstall_requested agent_id=%s", self._config.agent_id)
        if self._on_uninstall_requested is None:
            return

        async def _run() -> None:
            try:
                await self._on_uninstall_requested()
            except Exception as exc:
                logger.warning("relay.uninstall_callback_failed: %s", exc)

        self._uninstall_task = asyncio.create_task(_run(), name="agent-uninstall")

    @property
    def latest_manifest(self) -> dict[str, object] | None:
        return self._latest_manifest

    async def _authenticate(self, ws: ClientConnection) -> None:
        """Send auth message and wait for auth_ok."""
        auth_msg = json.dumps({
            "type": "auth",
            "agent_id": self._config.agent_id,
            "token": self._config.agent_token,
            "protocol_version": PROTOCOL_VERSION,
            "agent_version": __version__,
            "capabilities": self._handshake_capabilities(),
        })
        await ws.send(auth_msg)
        raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        resp = json.loads(raw)
        msg_type = resp.get("type")
        if msg_type == "incompatible":
            reason = resp.get("reason", "protocol incompatible")
            manifest_url_hint = resp.get("manifest_url")
            if not isinstance(manifest_url_hint, str) or not manifest_url_hint:
                manifest_url_hint = None
            raise ProtocolIncompatibleError(
                reason, manifest_url_hint=manifest_url_hint,
            )
        if msg_type == AGENT_UNINSTALL_TYPE:
            raise AgentUninstallRequested("Relay removed this agent")
        if msg_type != "auth_ok":
            raise ConnectionError(f"Relay auth failed: {resp}")
        relay_capabilities = resp.get("capabilities")
        self._plaintext_demand = (
            isinstance(relay_capabilities, dict)
            and relay_capabilities.get("plaintext_streams") is True
        )
        self._apply_rich_answers_switch(relay_capabilities)
        if self._previews is not None:
            self._previews.set_relay_supported(
                isinstance(relay_capabilities, dict)
                and relay_capabilities.get("preview") is True,
                strict=isinstance(relay_capabilities, dict)
                and relay_capabilities.get("preview_strict") is True,
            )
        self._plaintext_events = 0
        self._plaintext_sessions_list = 0
        self._plaintext_sessions = {}
        self._latest_manifest = {
            "version": resp.get("latest_agent_version"),
            "manifest_body": resp.get("manifest_body"),
            "manifest_signature": resp.get("manifest_signature"),
        }
        self._spawn_manifest_update(self._latest_manifest)

    def _apply_rich_answers_switch(self, relay_capabilities: object) -> None:
        """The relay's kill switch for rich answers: only an explicit
        ``false`` turns them off. A relay from before rich answers sends no
        key, which allows them."""
        allowed = not (
            isinstance(relay_capabilities, dict)
            and relay_capabilities.get("rich_answers") is False
        )
        manager = self._session_manager
        if manager is None or getattr(manager, "rich_answers_allowed", True) == allowed:
            return
        manager.rich_answers_allowed = allowed
        logger.info("relay.rich_answers allowed=%s", allowed)

    def _handle_plaintext_streams(self, ctrl: dict) -> None:
        """Take the relay's count of plaintext listeners for each stream."""

        def count(value: object) -> int:
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
            return 0

        sessions = ctrl.get("sessions")
        list_listeners_before = self._plaintext_sessions_list
        self._plaintext_events = count(ctrl.get("events"))
        self._plaintext_sessions_list = count(ctrl.get("sessions_list"))
        if (
            not list_listeners_before
            and self._plaintext_sessions_list
            and not self.check_strict_mode()
        ):
            # A list client that stayed connected through a new tunnel has
            # no other way to get the current list.
            self._spawn_plaintext_session_list()
        self._plaintext_sessions = (
            {
                str(session_id): count(listeners)
                for session_id, listeners in list(sessions.items())[:4096]
                if count(listeners)
            }
            if isinstance(sessions, dict)
            else {}
        )

    def _spawn_plaintext_session_list(self) -> None:
        ws = self._ws
        if ws is None:
            return

        async def send() -> None:
            try:
                await ws.send(
                    encode(
                        CH_SESSIONS_LIST,
                        "",
                        orjson.dumps(_list_session_dicts(self._session_manager)),
                    )
                )
            except Exception:
                logger.debug("relay.sessions_list_send_failed", exc_info=True)

        task = asyncio.create_task(send(), name="relay-sessions-list-once")
        self._plaintext_list_tasks.add(task)
        task.add_done_callback(self._plaintext_list_tasks.discard)

    def _plaintext_session_wanted(self, session_id: str) -> bool:
        if self._strict:
            return False
        return not self._plaintext_demand or session_id in self._plaintext_sessions

    def _plaintext_events_wanted(self) -> bool:
        if self._strict:
            return False
        return not self._plaintext_demand or self._plaintext_events > 0

    def _plaintext_sessions_list_wanted(self) -> bool:
        if self._strict:
            return False
        return not self._plaintext_demand or self._plaintext_sessions_list > 0

    def _handshake_capabilities(self) -> dict[str, bool]:
        capabilities: dict[str, bool] = {"custom_agent_types": True, "preview": True}
        if self._on_uninstall_requested:
            capabilities["uninstall"] = True
        if self._secure is not None:
            capabilities["secure_channel"] = True
            capabilities["device_orders"] = True
            capabilities["approval_tickets"] = True
        self._strict = self._read_strict_mode()
        if self._strict:
            capabilities["strict_mode"] = True
        return capabilities

    def _read_strict_mode(self) -> bool:
        settings = self._secure_settings
        if not isinstance(settings, SecureSettings):
            return False
        try:
            return settings.strict_mode
        except Exception:
            logger.exception("relay.secure_mode_read_failed — treating as strict")
            return True

    def check_strict_mode(self) -> bool:
        """Read the mode now, act on a change, and return it."""
        strict = self._read_strict_mode()
        if strict == self._strict:
            return strict
        self._strict = strict
        logger.info("relay.secure_mode strict=%s", strict)
        self._refresh_previews()
        notices: list[dict] = [{"type": "secure_mode", "strict": strict}]
        if strict:
            notices.extend(self._stop_plaintext_inputs())
        ws = self._ws
        if ws is not None:
            task = asyncio.create_task(
                self._send_controls_live(notices, ws), name="relay-secure-mode-notice"
            )
            self._mode_notice_tasks.add(task)
            task.add_done_callback(self._mode_notice_tasks.discard)
        return strict

    def _refresh_previews(self) -> None:
        """Each mode has its own previews choice, and ``mobaide-agent previews``
        changes it from another process. Closes the grants and the preview
        socket when the choice of now is off."""
        settings = getattr(self._app_state, "agent_settings", None)
        if isinstance(settings, AgentSettingsService):
            settings.refresh_previews()
        elif self._previews is not None:
            self._previews.settle()

    def _stop_plaintext_inputs(self) -> list[dict]:
        """Stop the plaintext Auto Scan streams and return the
        ``close_autoscan`` notices for the relay. Secure streams (keys
        ``secure:…``) keep running. Queued plaintext session input is
        dropped by the input pump (``_RelayInput``)."""
        notices: list[dict] = []
        # Only plaintext subscriptions have an inbox here.
        for subscription_id in list(self._autoscan_inboxes):
            task = self._autoscan_streams.get(subscription_id)
            if task is not None and not task.done():
                task.cancel()
            notices.append({
                "type": "close_autoscan",
                "subscription_id": subscription_id,
                "reason": SECURE_CHANNEL_REQUIRED,
            })
        return notices

    async def _send_controls_live(self, messages: list[dict], ws: ClientConnection) -> None:
        for message in messages:
            await self._send_control_live(message, ws)

    def _strict_refuses(self, what: str) -> bool:
        """True when strict mode refuses this plaintext message of the relay."""
        if not self.check_strict_mode():
            return False
        logger.info("relay.strict_mode_refused type=%s", what)
        return True

    async def _watch_mode(self) -> None:
        try:
            while True:
                await asyncio.sleep(MODE_WATCH_SECONDS)
                self.check_strict_mode()
                self._refresh_previews()
        except asyncio.CancelledError:
            pass

    async def _send_secure_frame(self, connection_id: str, data: bytes) -> None:
        """Put one handshake message or one record of a secure connection on the tunnel."""
        ws = self._ws
        if ws is None:
            raise ConnectionError("relay tunnel is down")
        await ws.send(encode(CH_SECURE, connection_id, data))

    async def _request_secure_close(self, connection_id: str, code: int) -> None:
        """Ask the relay to close the device side of a secure connection."""
        ws = self._ws
        if ws is None:
            return
        notice = {"type": "secure_close", "connection_id": connection_id, "code": code}
        await ws.send(encode(CH_CONTROL, "", json.dumps(notice).encode()))

    def _spawn_manifest_update(self, manifest: dict[str, object]) -> None:
        """Hand a manifest pointer to the updater in its own task: staging a
        release takes minutes, and the tunnel reader must keep reading."""
        task = asyncio.create_task(
            self._maybe_dispatch_manifest_update(manifest),
            name="relay-manifest-update",
        )
        self._manifest_tasks.add(task)
        task.add_done_callback(self._manifest_tasks.discard)

    async def _maybe_dispatch_manifest_update(
        self, manifest: dict[str, object]
    ) -> None:
        if self._on_manifest_update is None:
            return
        if not manifest.get("version") or not manifest.get("manifest_body"):
            return
        try:
            await self._on_manifest_update(
                manifest.get("manifest_body"),
                manifest.get("manifest_signature"),
                manifest.get("version"),
            )
        except Exception as exc:
            logger.warning(
                "relay.manifest_update_callback_failed: %s", exc,
            )

    async def _reader(self, ws: ClientConnection) -> None:
        """Read messages from the relay tunnel and dispatch. Each frame
        feeds the read watchdog."""
        async for message in ws:
            self._last_frame_at = time.monotonic()
            if isinstance(message, bytes):
                await self._handle_binary(message, ws)
            elif isinstance(message, str):
                await self._handle_text(message, ws)

    async def _handle_binary(self, data: bytes, ws: ClientConnection) -> None:
        """Dispatch a binary envelope from the central server."""
        try:
            channel, session_id, payload = decode(data)
        except ValueError as exc:
            logger.debug("relay.decode_error: %s", exc)
            return

        if channel == CH_SESSION_IO:
            # A fresh read (one stat): relay input is a command sink.
            if not self.check_strict_mode():
                self._enqueue_session_input(session_id, _RelayInput(payload), ws)
        elif channel == CH_AUTOSCAN:
            if not self.check_strict_mode():
                self._deliver_autoscan_inbound(session_id, payload)
        elif channel == CH_SECURE:
            if self._secure is not None:
                self._secure.handle_frame(session_id, payload)
        elif channel == CH_CONTROL:
            await self._handle_control(payload, ws)

    def _deliver_autoscan_inbound(self, subscription_id: str, payload: bytes) -> None:
        """Drop a mobile-origin CH_AUTOSCAN payload into the matching inbox.

        Silently ignores frames for unknown or closed subscriptions — those
        are stale frames from a mobile that disconnected before its
        ``close_autoscan`` reached us.
        """
        inbox = self._autoscan_inboxes.get(subscription_id)
        if inbox is None:
            return
        try:
            inbox.put_nowait(payload.decode("utf-8"))
        except asyncio.QueueFull:
            logger.warning(
                "relay.autoscan.inbox_full subscription_id=%s — dropping mobile frame",
                subscription_id,
            )

    async def _handle_text(self, text: str, ws: ClientConnection) -> None:
        """Handle text-frame control messages (e.g. pairing_token response)."""
        try:
            msg = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return
        msg_type = msg.get("type")
        if msg_type == "ping":
            await self._send_heartbeat(ws)
        elif msg_type == "pairing_token":
            logger.info(
                "relay.pairing_token expires_at=%s",
                msg.get("expires_at"),
            )

    async def _handle_control(
        self, payload: bytes, ws: ClientConnection
    ) -> None:
        """Handle a CH_CONTROL envelope payload."""
        try:
            ctrl = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return

        msg_type = ctrl.get("type")

        if (
            msg_type not in _STRICT_ALLOWED_CONTROL_TYPES
            and msg_type not in _STRICT_ANSWERED_CONTROL_TYPES
            and self._strict_refuses(str(msg_type))
        ):
            return

        if msg_type == "ping":
            await self._send_heartbeat(ws)

        elif msg_type == "create_session":
            if self._strict_refuses(msg_type):
                await self._send_control_live({
                    "type": "session_create_failed",
                    "session_id": ctrl.get("session_id", ""),
                    "error": SECURE_CHANNEL_REQUIRED,
                }, ws)
            else:
                self._spawn_legacy_session_create(ctrl, ws)

        elif msg_type == "stop_session":
            if self._strict_refuses(msg_type):
                await self._send_control_live({
                    "type": "session_stop_failed",
                    "session_id": ctrl.get("session_id", ""),
                    "error": SECURE_CHANNEL_REQUIRED,
                }, ws)
            else:
                await self._handle_stop_session(ctrl, ws)

        elif msg_type == "proxy_request":
            # Only the request channel sets a reply target; the relay cannot.
            ctrl.pop("_reply", None)
            if self._strict_refuses(msg_type):
                await self._deliver_proxy_response(ctrl, {
                    "type": "proxy_response",
                    "request_id": ctrl.get("request_id", ""),
                    "status": 403,
                    "body": {"detail": SECURE_CHANNEL_REQUIRED},
                }, ws)
            else:
                await self._route_proxy_request(ctrl, ws)

        elif msg_type == "plaintext_streams":
            self._handle_plaintext_streams(ctrl)

        elif msg_type == "secure_open":
            if self._secure is not None:
                self._secure.handle_open(ctrl)
            else:
                # No usable key store: refuse at once, so the device does not
                # wait for a handshake answer that cannot come.
                connection_id = ctrl.get("connection_id")
                if isinstance(connection_id, str) and connection_id:
                    await self._request_secure_close(connection_id, CLOSE_OPEN_REFUSED)

        elif msg_type == "secure_close":
            if self._secure is not None:
                self._secure.handle_close(ctrl)

        elif msg_type == "open_autoscan":
            subscription_id = ctrl.get("subscription_id")
            if not self._strict_refuses(msg_type):
                await self._handle_open_autoscan(ctrl, ws)
            elif isinstance(subscription_id, str) and subscription_id:
                await self._send_autoscan_close(
                    ws, subscription_id, reason=SECURE_CHANNEL_REQUIRED
                )

        elif msg_type == "close_autoscan":
            self._handle_close_autoscan(ctrl)

        elif msg_type == "mobile_session_attach":
            if not self._strict_refuses(msg_type):
                await self._handle_mobile_attach(ctrl, ws)

        elif msg_type == "mobile_session_detach":
            self._handle_mobile_detach(ctrl)

        elif msg_type == "request_events_snapshot":
            if not self._strict_refuses(msg_type):
                await self._handle_request_events_snapshot(ws)

        elif msg_type == "agent_manifest_update":
            manifest = {
                "version": ctrl.get("version"),
                "manifest_body": ctrl.get("manifest_body"),
                "manifest_signature": ctrl.get("manifest_signature"),
            }
            self._latest_manifest = manifest
            self._spawn_manifest_update(manifest)

        elif msg_type == AGENT_UNINSTALL_TYPE:
            self._request_uninstall()

        else:
            self._unknown_control_type_total += 1
            logger.warning(
                "relay.unknown_control_type type=%s total=%d",
                msg_type, self._unknown_control_type_total,
            )

    async def _route_proxy_request(self, ctrl: dict, ws: ClientConnection) -> None:
        """Run one agent API request and deliver its response.

        The request comes from the relay's HTTP proxy, or from a device on the
        secure request channel (``ctrl["_reply"]`` then takes the response).
        Slow routes run aside, so they hold up neither the tunnel reader nor
        the device connection.
        """
        path = str(ctrl.get("path", ""))
        if is_secure_api_path(path):
            # The device orders exist only on the request channel, which
            # answers them before this point. A plaintext request for them
            # comes from the relay, never from an enrolled device.
            logger.warning("relay.secure_api_refused method=%s", ctrl.get("method"))
            await self._deliver_proxy_response(
                ctrl,
                {
                    "type": "proxy_response",
                    "request_id": ctrl.get("request_id", ""),
                    "status": 404,
                    "body": {"detail": "Not Found"},
                },
                ws,
            )
            return
        if path.startswith(_VOICE_PATH_PREFIX):
            self._spawn_voice_proxy(ctrl)
        elif path == _AGENT_SETTINGS_PATH or path.startswith(_AGENT_SETTINGS_PATH + "/"):
            self._spawn_settings_proxy(ctrl)
        elif path == _PREVIEWS_PATH or path.startswith(_PREVIEWS_PATH + "/"):
            self._spawn_aside(
                ctrl,
                self._preview_proxy_tasks,
                MAX_PREVIEW_PROXY_TASKS,
                self._run_previews_proxy,
                "relay-previews-proxy",
            )
        elif (
            match_chat_sessions_route(path) is not None
            or match_chat_session_route(path) is not None
        ):
            self._spawn_chat_proxy(ctrl)
        elif (
            path.startswith(_AUTOSCAN_GITHUB_PREFIX)
            or path == "/api/autoscan/start"
            or _LINEAR_DISCOVERY_ROUTE.match(path)
        ):
            self._spawn_autoscan_proxy(ctrl, ws)
        elif _GIT_ITEMS_DELETE_ROUTE.match(path):
            self._spawn_git_proxy(ctrl)
        elif _GIT_WORKTREE_BASES_ROUTE.match(path):
            self._spawn_aside(
                ctrl,
                self._worktree_bases_tasks,
                MAX_WORKTREE_BASES_TASKS,
                self._run_git_proxy,
                "relay-worktree-bases",
            )
        elif _GIT_ROUTE.match(path):
            self._spawn_aside(
                ctrl,
                self._git_route_tasks,
                MAX_GIT_ROUTE_TASKS,
                lambda c: self._run_proxy_aside(c, ws),
                "relay-git-route",
            )
        elif _SESSION_FILES_ROUTE.match(path):
            self._spawn_files_proxy(ctrl)
        elif path == "/api/version":
            self._spawn_aside(
                ctrl,
                self._version_proxy_tasks,
                MAX_VERSION_PROXY_TASKS,
                lambda c: self._run_proxy_aside(c, ws),
                "relay-version",
            )
        elif (
            path == _FORCE_UPDATE_PATH
            and str(ctrl.get("method", "GET")).upper() == "POST"
        ):
            self._spawn_aside(
                ctrl,
                self._update_proxy_tasks,
                MAX_UPDATE_PROXY_TASKS,
                lambda c: self._run_proxy_aside(c, ws),
                "relay-force-update",
                busy_detail="An update is already being installed.",
            )
        elif (
            path == "/api/sessions"
            and str(ctrl.get("method", "GET")).upper() == "POST"
        ):
            self._spawn_session_create(ctrl, ws)
        elif (
            _SESSION_STOP_ROUTE.match(path)
            and str(ctrl.get("method", "GET")).upper() == "DELETE"
        ):
            self._spawn_session_stop(ctrl, ws)
        else:
            # The lock covers only the work. A response that waits for the
            # flow control of one slow device must not hold up the requests
            # of every other device, or the tunnel reader behind them.
            async with self._inline_proxy_lock:
                resp = await self._proxy_response(ctrl, ws)
            await self._deliver_proxy_response(ctrl, resp, ws)

    async def _handle_mobile_attach(
        self, ctrl: dict, ws: ClientConnection
    ) -> None:
        """Re-send the PTY handshake because a mobile just attached to a session.

        Emitted by the central server every time a mobile opens
        ``/relay/ws/session/{agent_id}/{session_id}`` and on agent tunnel
        reconnect for every already-attached mobile. Replaces the old lazy
        "first-input triggers handshake" path, which left the mobile's
        keyboard grayed out on exit-and-reopen because the in-memory
        idempotency cache kept the state frame from ever being re-sent.

        If the session is unknown (agent restarted, session crashed and was
        cleaned up, or mobile is resuming a stale id from preferences), we
        emit a synthetic ``stopped`` state frame back to the mobile so the
        UI leaves the "Connecting" banner and renders a stopped session —
        rather than hang forever waiting for a state frame that would never
        come under the old silent-noop path.
        """
        session_id = ctrl.get("session_id", "")
        if not session_id:
            return
        # An attach means a plaintext listener, also when its count was lost.
        self._plaintext_sessions.setdefault(str(session_id), 1)
        session = await self._session_manager.get_session(session_id)
        if session is None:
            logger.debug(
                "relay.mobile_attach.unknown_session session_id=%s",
                session_id,
            )
            await self._send_stopped_frame(session_id, ws, "mobile_attach")
            return
        await self._send_session_handshake(session_id, session, ws)

    async def _handle_request_events_snapshot(
        self, ws: ClientConnection
    ) -> None:
        """Re-publish the current sessions / workspaces snapshots on event_bus.

        Central server emits this control message whenever a mobile opens
        ``/relay/ws/events/{agent_id}`` or ``/relay/ws/sessions/{agent_id}``.
        ``_forward_events`` is already subscribed to ``event_bus`` and will
        turn the published envelopes into CH_EVENTS frames; the central
        server then routes those frames to the newly-connected mobile.

        Sending a direct CH_SESSIONS_LIST envelope additionally covers the
        legacy sessions-list channel, where subscribers of
        ``/relay/ws/sessions/{agent_id}`` don't go through event_bus.
        """
        # The request means a plaintext listener, also when its count was lost.
        self._plaintext_events = max(self._plaintext_events, 1)
        self._plaintext_sessions_list = max(self._plaintext_sessions_list, 1)
        session_dicts = _list_session_dicts(self._session_manager)
        for event_type, payload in self._events_snapshot(session_dicts):
            try:
                self._event_bus.publish(event_type, payload)
            except Exception:
                logger.exception(
                    "relay.events_snapshot.publish_failed type=%s", event_type
                )

        try:
            await ws.send(
                encode(
                    CH_SESSIONS_LIST, "", orjson.dumps(session_dicts)
                )
            )
        except Exception:
            logger.debug(
                "relay.events_snapshot.sessions_list_send_failed",
                exc_info=True,
            )

    def _events_snapshot(
        self, session_dicts: list[dict] | None = None
    ) -> list[tuple[str, dict]]:
        """The events that seed a client that just connected to the events stream."""
        if session_dicts is None:
            session_dicts = _list_session_dicts(self._session_manager)
        events: list[tuple[str, dict]] = [
            ("sessions.changed", {"sessions": session_dicts})
        ]

        workspaces_store = getattr(self._app_state, "workspaces_store", None)
        if workspaces_store is not None:
            try:
                events.append(
                    ("projects.changed", {"projects": workspaces_store.list_public()})
                )
            except Exception:
                logger.exception("relay.events_snapshot.workspaces_failed")

        voice = getattr(self._app_state, "voice", None)
        if isinstance(voice, VoiceService):
            try:
                events.append(
                    ("voice.changed", voice.status().model_dump(mode="json"))
                )
            except Exception:
                logger.exception("relay.events_snapshot.voice_failed")

        agent_settings = getattr(self._app_state, "agent_settings", None)
        if isinstance(agent_settings, AgentSettingsService):
            try:
                events.append(
                    (AGENT_SETTINGS_EVENT, agent_settings.status().model_dump(mode="json"))
                )
            except Exception:
                logger.exception("relay.events_snapshot.agent_settings_failed")

        if self._previews is not None:
            try:
                events.append((PREVIEWS_EVENT, self._previews.snapshot()))
            except Exception:
                logger.exception("relay.events_snapshot.previews_failed")

        custom_types = getattr(self._app_state, "custom_agent_types", None)
        if isinstance(custom_types, CustomAgentTypesStore):
            try:
                events.append(
                    (CUSTOM_AGENT_TYPES_EVENT, custom_types_payload(custom_types))
                )
            except Exception:
                logger.exception("relay.events_snapshot.custom_agent_types_failed")
        return events

    def _handle_mobile_detach(self, ctrl: dict) -> None:
        """Record that a mobile detached from a session.

        Present for protocol symmetry with ``mobile_session_attach`` so the
        central server can notify the agent when a mobile goes away; the
        agent currently has no per-mobile state to unwind, so this is a
        debug log. Left as a named method so a future per-device routing
        change has an obvious hook.
        """
        session_id = ctrl.get("session_id", "")
        logger.debug(
            "relay.mobile_detach session_id=%s", session_id,
        )

    async def _handle_open_autoscan(
        self, ctrl: dict, ws: ClientConnection
    ) -> None:
        """Spawn a per-subscription auto-scan stream task.

        Uses the same ``run_autoscan_stream`` coroutine as the direct-mode
        ``/ws/autoscan`` handler, wrapped in adapter callables that encode
        outbound frames as CH_AUTOSCAN envelopes keyed on
        ``subscription_id`` and dequeue inbound frames from the
        per-subscription inbox.
        """
        subscription_id = ctrl.get("subscription_id")
        if not isinstance(subscription_id, str) or not subscription_id:
            logger.warning("relay.autoscan.open_missing_subscription_id")
            return
        if subscription_id.startswith(SECURE_STREAM_PREFIX):
            # That key space belongs to the secure streams of enrolled devices.
            logger.warning("relay.autoscan.open_reserved_subscription_id")
            await self._send_autoscan_close(ws, subscription_id, reason="invalid_subscription")
            return
        if subscription_id in self._autoscan_streams:
            logger.warning(
                "relay.autoscan.open_duplicate subscription_id=%s",
                subscription_id,
            )
            return

        if len(self._autoscan_streams) >= MAX_AUTOSCAN_STREAMS:
            logger.warning(
                "relay.autoscan.open_capacity_reached active=%d max=%d subscription_id=%s",
                len(self._autoscan_streams),
                MAX_AUTOSCAN_STREAMS,
                subscription_id,
            )
            await self._send_autoscan_close(
                ws, subscription_id, reason="capacity_reached"
            )
            return

        mgr = getattr(self._app_state, "autoscan_manager", None)
        if mgr is None:
            await self._send_autoscan_close(
                ws, subscription_id, reason="autoscan_not_configured"
            )
            return

        inbox: asyncio.Queue[str] = asyncio.Queue(maxsize=1000)
        self._autoscan_inboxes[subscription_id] = inbox

        # Pre-compute the 34-byte CH_AUTOSCAN header (channel + sid_len + sid
        # bytes) once per task rather than re-encoding the constant
        # subscription_id on every live event frame. At verbose-scan rates
        # (dozens of log events per second) this is a measurable allocation
        # reduction on the hot send path.
        sid_bytes = subscription_id.encode("utf-8")
        header = bytes([CH_AUTOSCAN, len(sid_bytes)]) + sid_bytes

        async def send_text(text: str) -> None:
            if self._strict:
                return
            await ws.send(header + text.encode("utf-8"))

        async def receive_text() -> str:
            return await inbox.get()

        task = asyncio.create_task(
            self._run_autoscan_subscription(
                subscription_id, mgr, send_text, receive_text
            ),
            name=f"relay-autoscan-{subscription_id}",
        )
        self._autoscan_streams[subscription_id] = task

    async def _send_autoscan_close(
        self, ws: ClientConnection, subscription_id: str, *, reason: str
    ) -> None:
        """Send a ``close_autoscan`` control frame back to the central server.

        Used when the agent declines to open a stream (cap reached,
        autoscan not configured). The central server's control handler
        closes the matching mobile WebSocket so the client sees a clean
        disconnect rather than a silent hang.
        """
        close_msg = {
            "type": "close_autoscan",
            "subscription_id": subscription_id,
            "reason": reason,
        }
        await ws.send(encode(CH_CONTROL, "", json.dumps(close_msg).encode()))

    async def _run_autoscan_subscription(
        self,
        subscription_id: str,
        mgr: Any,
        send_text: Any,
        receive_text: Any,
    ) -> None:
        """Run a single auto-scan stream until cancelled or the peer goes away."""
        try:
            await run_autoscan_stream(
                mgr,
                send_text,
                receive_text,
                grace_timeout_s=1.0,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "relay.autoscan.stream_error subscription_id=%s: %s",
                subscription_id, exc,
            )
        finally:
            self._autoscan_inboxes.pop(subscription_id, None)
            self._autoscan_streams.pop(subscription_id, None)

    def _handle_close_autoscan(self, ctrl: dict) -> None:
        """Cancel the stream task for a subscription id; best-effort cleanup."""
        subscription_id = ctrl.get("subscription_id")
        if not isinstance(subscription_id, str) or not subscription_id:
            return
        if subscription_id not in self._autoscan_inboxes:
            # Only plaintext streams are the relay's to close; a secure stream
            # (key ``secure:…``) ends with its device connection.
            return
        task = self._autoscan_streams.get(subscription_id)
        if task is not None and not task.done():
            task.cancel()

    async def _handle_create_session(
        self, ctrl: dict, ws: ClientConnection
    ) -> None:
        """Handle a create_session control message from the relay."""
        session_id = ctrl.get("session_id") or uuid.uuid4().hex[:12]

        claude_options = None
        raw_options = ctrl.get("claude_options")
        if raw_options is not None:
            try:
                claude_options = ClaudeOptionsModel.model_validate(
                    raw_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_claude_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid claude_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        codex_options = None
        raw_codex_options = ctrl.get("codex_options")
        if raw_codex_options is not None:
            try:
                codex_options = CodexOptionsModel.model_validate(
                    raw_codex_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_codex_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid codex_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        antigravity_options = None
        raw_antigravity_options = ctrl.get("antigravity_options")
        if raw_antigravity_options is not None:
            try:
                antigravity_options = AntigravityOptionsModel.model_validate(
                    raw_antigravity_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_antigravity_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid antigravity_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        opencode_options = None
        raw_opencode_options = ctrl.get("opencode_options")
        if raw_opencode_options is not None:
            try:
                opencode_options = OpenCodeOptionsModel.model_validate(
                    raw_opencode_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_opencode_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid opencode_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        copilot_options = None
        raw_copilot_options = ctrl.get("copilot_options")
        if raw_copilot_options is not None:
            try:
                copilot_options = CopilotOptionsModel.model_validate(
                    raw_copilot_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_copilot_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid copilot_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        cursor_options = None
        raw_cursor_options = ctrl.get("cursor_options")
        if raw_cursor_options is not None:
            try:
                cursor_options = CursorOptionsModel.model_validate(
                    raw_cursor_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_cursor_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid cursor_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        junie_options = None
        raw_junie_options = ctrl.get("junie_options")
        if raw_junie_options is not None:
            try:
                junie_options = JunieOptionsModel.model_validate(
                    raw_junie_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_junie_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid junie_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        pi_options = None
        raw_pi_options = ctrl.get("pi_options")
        if raw_pi_options is not None:
            try:
                pi_options = PiOptionsModel.model_validate(
                    raw_pi_options
                ).to_options()
            except ValidationError as exc:
                logger.warning(
                    "relay.create_session_invalid_pi_options session_id=%s: %s",
                    session_id, exc,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": f"Invalid pi_options: {exc}",
                }
                await self._send_control_live(resp, ws)
                return

        try:
            custom_command, custom_label = resolve_custom_launch(
                getattr(self._app_state, "custom_agent_types", None),
                ctrl.get("cli"),
                ctrl.get("resolved_command"),
                ctrl.get("resolved_name"),
            )
        except CustomTypeNotFound:
            await self._send_control_live({
                "type": "session_create_failed",
                "session_id": session_id,
                "error": CUSTOM_TYPE_NOT_FOUND,
            }, ws)
            return

        ctrl_cwd = ctrl.get("cwd")
        ctrl_workspace_name = ctrl.get("project_name")
        if ctrl_workspace_name is None and ctrl_cwd is not None:
            err = _validate_adhoc_cwd_or_error(ctrl_cwd)
            if err is not None:
                logger.warning(
                    "relay.create_session_adhoc_path_invalid session_id=%s error=%s",
                    session_id, err,
                )
                resp = {
                    "type": "session_create_failed",
                    "session_id": session_id,
                    "error": err,
                }
                await self._send_control_live(resp, ws)
                return
        try:
            (
                kind,
                spawn_command,
                spawn_env,
                claude_options,
                codex_options,
                antigravity_options,
                opencode_options,
                copilot_options,
                cursor_options,
                junie_options,
                pi_options,
            ) = resolve_spawn_args(
                ctrl.get("cli"),
                claude_options,
                codex_options,
                antigravity_options,
                ctrl.get("command"),
                ctrl.get("env"),
                resolve_default_shell(),
                resolved_command=custom_command,
                opencode_options=opencode_options,
                copilot_options=copilot_options,
                cursor_options=cursor_options,
                junie_options=junie_options,
                pi_options=pi_options,
            )
        except CustomCommandUnresolvedError as exc:
            logger.warning(
                "relay.create_session_custom_unresolved session_id=%s error=%s",
                session_id, exc,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": str(exc),
            }
            await self._send_control_live(resp, ws)
            return
        raw_resume = ctrl.get("chat_resume_id")
        chat_resume_id = raw_resume if isinstance(raw_resume, str) else None
        chat_error = chat_request_error(
            ctrl.get("ui"), kind, chat_resume_id, self._session_manager
        ) or (
            "Invalid chat_resume_id"
            if chat_resume_id is not None and not is_valid_chat_resume_id(chat_resume_id)
            else None
        )
        if chat_error is not None:
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": chat_error,
            }
            await self._send_control_live(resp, ws)
            return
        config = SessionConfig(
            session_id=session_id,
            command=spawn_command,
            cwd=ctrl_cwd,
            env=spawn_env,
            rows=ctrl.get("rows", 24),
            cols=ctrl.get("cols", 80),
            project_name=ctrl_workspace_name,
            claude_options=claude_options,
            codex_options=codex_options,
            antigravity_options=antigravity_options,
            opencode_options=opencode_options,
            copilot_options=copilot_options,
            cursor_options=cursor_options,
            junie_options=junie_options,
            pi_options=pi_options,
            worktree=bool(ctrl.get("worktree", False)),
            branch_name=ctrl.get("branch_name"),
            base_branch=ctrl.get("base_branch"),
            kind=kind,
            kind_label=custom_label if isinstance(kind, str) else None,
            ui="chat" if ctrl.get("ui") == "chat" else "terminal",
            chat_resume_id=chat_resume_id,
            rich_answers=ctrl.get("rich_answers") is True,
            restorable=True,
        )
        try:
            session = await self._session_manager.create_session(config)
            # Bridge is auto-created via _watch_session_changes, but ensure
            # it's bridged immediately.
            self._bridge_on_live_tunnel(session, ws)
            resp = {
                "type": "session_created",
                "session_id": session.session_id,
                "pid": session.pid,
            }
        except CliBinaryNotFoundError as exc:
            logger.warning(
                "relay.create_session_cli_missing session_id=%s cli=%s",
                session_id, exc.cli_name,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": f"{exc.cli_name.capitalize()} CLI not found: {exc}",
                # Back-compat: ``claude_cli_missing`` for Claude; ``codex_cli_missing``
                # for Codex. Lets the mobile client surface a CLI-specific hint.
                f"{exc.cli_name}_cli_missing": True,
                "searched_paths": list(exc.searched_paths),
            }
        except ChatAgentUnavailableError as exc:
            logger.warning(
                "relay.create_session_chat_unavailable session_id=%s kind=%s",
                session_id, exc.kind,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": str(exc),
                "chat_unavailable": True,
            }
        except CliAuthRequiredError as exc:
            logger.warning(
                "relay.create_session_auth_required session_id=%s cli=%s",
                session_id, exc.cli_name,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": str(exc),
                # Parallel to ``<cli>_cli_missing``: CLI present but not signed
                # in. Lets the mobile client surface a login prompt.
                f"{exc.cli_name}_auth_required": True,
            }
        except FileNotFoundError as exc:
            # Mirror the HTTP router: interpolate ``exc.filename`` as a plain
            # string rather than ``str(exc)``, which would embed
            # ``repr(filename)`` and produce ``D:\\\\ML\\\\...`` on the wire
            # once the relay frame is JSON-encoded.
            missing = exc.filename or "workspace path"
            logger.warning(
                "relay.create_session_path_missing session_id=%s path=%s",
                session_id, missing,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": f"Workspace path not found: {missing}",
            }
        except WorktreeCreationError as exc:
            logger.warning(
                "relay.create_session_worktree_failed session_id=%s: %s",
                session_id, exc.stderr,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": (
                    f"Could not create worktree on branch {exc.branch}: "
                    f"{exc.stderr}"
                ),
            }
        except OSError as exc:
            strerror = exc.strerror or "cannot launch session"
            filename = exc.filename or ""
            error = f"{strerror}: {filename}" if filename else strerror
            logger.warning(
                "relay.create_session_oserror session_id=%s error=%s",
                session_id, error,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": error,
            }
        except Exception as exc:
            logger.warning(
                "relay.create_session_failed session_id=%s: %s",
                session_id,
                exc,
            )
            resp = {
                "type": "session_create_failed",
                "session_id": session_id,
                "error": str(exc),
            }
        await self._send_control_live(resp, ws)

    async def _handle_stop_session(
        self, ctrl: dict, ws: ClientConnection
    ) -> None:
        """Handle a stop_session control message from the relay."""
        session_id = ctrl.get("session_id", "")
        force = ctrl.get("force", False)
        try:
            await self._session_manager.stop_session(session_id, force=force)
            resp = {"type": "session_stopped", "session_id": session_id}
        except KeyError:
            resp = {
                "type": "session_stop_failed",
                "session_id": session_id,
                "error": "Session not found",
            }
        except Exception as exc:
            resp = {
                "type": "session_stop_failed",
                "session_id": session_id,
                "error": str(exc),
            }
        await ws.send(encode(CH_CONTROL, "", json.dumps(resp).encode()))

    async def _dispatch_autoscan_github(
        self,
        method: str,
        path: str,
        body: dict | None,
        query: dict | None,
        ws: ClientConnection,
    ) -> dict | None:
        """The ``/api/autoscan/github/*`` routes, with the REST router's status
        codes; ``None`` for any other route."""
        if not path.startswith(_AUTOSCAN_GITHUB_PREFIX):
            return None
        if method == "GET" and not (query or {}).get("project_name"):
            # Same answer as the REST router's required query parameter.
            return {"status": 422, "body": {"detail": "project_name is required"}}
        try:
            if method == "GET" and path == "/api/autoscan/github/status":
                name = (query or {}).get("project_name") or ""
                status = await github_status_for(self._app_state, name)
                return {"status": 200, "body": status.model_dump()}
            if method == "GET" and path == "/api/autoscan/github/labels":
                name = (query or {}).get("project_name") or ""
                labels = await github_labels_for(self._app_state, name)
                return {"status": 200, "body": labels.model_dump()}
            if method == "POST" and path == "/api/autoscan/github/setup":
                try:
                    parsed = GitHubSetupRequest.model_validate(body or {})
                except ValidationError as exc:
                    return {
                        "status": 422,
                        "body": {"detail": _scrub_validation_errors(exc)},
                    }
                info = await start_github_setup(
                    self._app_state, parsed.project_name, parsed.action,
                    parsed.rows, parsed.cols,
                )
                session = await self._session_manager.get_session(info.session_id)
                if session is not None:
                    self._bridge_on_live_tunnel(session, ws)
                return {"status": 201, "body": session_to_wire_dict(info)}
        except KeyError as exc:
            return {"status": 404, "body": {"detail": str(exc).strip("'")}}
        except AutoScanSourceError as exc:
            return {"status": 400, "body": {"detail": str(exc)}}
        except MaxSessionsError as exc:
            return {"status": 409, "body": {"detail": str(exc)}}
        return None

    def _dispatch_autoscan_templates(
        self, method: str, path: str, body: dict | None,
    ) -> dict | None:
        """The ``/api/autoscan/templates`` routes, with the REST router's
        status codes; ``None`` for any other route."""
        if path == _AUTOSCAN_TEMPLATES:
            if method == "GET":
                return {"status": 200, "body": list_templates(self._app_state).model_dump()}
            if method == "POST":
                try:
                    parsed = SaveTemplateRequest.model_validate(body or {})
                except ValidationError as exc:
                    return {"status": 422, "body": {"detail": _scrub_validation_errors(exc)}}
                try:
                    saved = save_template(self._app_state, parsed)
                except TemplateLimitError as exc:
                    return {"status": 409, "body": {"detail": str(exc)}}
                return {"status": 200, "body": saved.model_dump()}
            return None
        match = _AUTOSCAN_TEMPLATE_ROUTE.match(path)
        if match is not None and method == "DELETE":
            try:
                left = delete_template(self._app_state, match.group(1))
            except KeyError:
                return {"status": 404, "body": {"detail": template_not_found(match.group(1))}}
            return {"status": 200, "body": left.model_dump()}
        return None

    async def _deliver_proxy_response(
        self, ctrl: dict, resp: dict, ws: ClientConnection
    ) -> None:
        reply: Any = ctrl.get("_reply")
        if callable(reply):
            await reply(resp.get("status", 200), resp.get("body"))
            return
        await ws.send(encode(CH_CONTROL, "", json.dumps(resp).encode()))

    async def _proxy_response(self, ctrl: dict, ws: ClientConnection) -> dict:
        """The ``proxy_response`` message for a proxied request, with every
        error mapped to its status."""
        request_id = ctrl.get("request_id", "")
        if not callable(ctrl.get("_reply")) and self._strict_refuses("proxy_request"):
            # A relay request that waited in line while strict mode turned on.
            return {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 403,
                "body": {"detail": SECURE_CHANNEL_REQUIRED},
            }
        method = ctrl.get("method", "GET").upper()
        path: str = ctrl.get("path", "")
        body: dict | None = ctrl.get("body")
        query: dict | None = ctrl.get("query")

        try:
            result = await self._dispatch_proxy(method, path, body, query, ws)
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": result.get("status", 200),
                "body": result.get("body"),
            }
        except CliBinaryNotFoundError as exc:
            logger.warning(
                "relay.proxy_request_cli_missing path=%s cli=%s",
                path, exc.cli_name,
            )
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 503,
                "body": {
                    "detail": f"{exc.cli_name.capitalize()} CLI not found: {exc}",
                    f"{exc.cli_name}_cli_missing": True,
                    "searched_paths": list(exc.searched_paths),
                },
            }
        except ChatAgentUnavailableError as exc:
            logger.warning(
                "relay.proxy_request_chat_unavailable path=%s kind=%s",
                path, exc.kind,
            )
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 503,
                "body": {"detail": str(exc), "chat_unavailable": True},
            }
        except CliAuthRequiredError as exc:
            logger.warning(
                "relay.proxy_request_auth_required path=%s cli=%s",
                path, exc.cli_name,
            )
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                # 409 (not 401) so the Android AuthInterceptor doesn't refresh +
                # retry on it and swallow the marker. Mirrors the REST router.
                "status": 409,
                "body": {
                    f"{exc.cli_name}_auth_required": True,
                    "detail": str(exc),
                },
            }
        except FileNotFoundError as exc:
            # Same rationale as ``_handle_create_session``: mobile clients
            # proxying ``POST /api/sessions`` through the central server
            # otherwise re-hit the 4-backslash symptom via ``str(exc)``.
            missing = exc.filename or "workspace path"
            logger.warning(
                "relay.proxy_request_path_missing path=%s missing=%s",
                path, missing,
            )
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 400,
                "body": {"detail": f"Workspace path not found: {missing}"},
            }
        except WorktreeCreationError as exc:
            logger.warning(
                "relay.proxy_request_worktree_failed path=%s: %s",
                path, exc.stderr,
            )
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 400,
                "body": {
                    "detail": (
                        f"Could not create worktree on branch {exc.branch}: "
                        f"{exc.stderr}"
                    ),
                },
            }
        except OSError as exc:
            strerror = exc.strerror or "cannot launch session"
            filename = exc.filename or ""
            detail = f"{strerror}: {filename}" if filename else strerror
            logger.warning(
                "relay.proxy_request_oserror path=%s detail=%s",
                path, detail,
            )
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 400,
                "body": {"detail": detail},
            }
        except ValueError as exc:
            # The REST router answers a launch the request cannot have with
            # 400 too (a Code Mode that needs a newer Claude Code).
            logger.warning("relay.proxy_request_invalid path=%s: %s", path, exc)
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 400,
                "body": {"detail": str(exc)},
            }
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            resp = {
                "type": "proxy_response",
                "request_id": request_id,
                "status": 500,
                "body": {"detail": str(exc)},
            }
        return resp

    async def _dispatch_proxy(
        self,
        method: str,
        path: str,
        body: dict | None,
        query: dict | None,
        ws: ClientConnection,
    ) -> dict:
        """Route a proxy request to the appropriate internal handler."""
        import re as _re

        if method == "GET" and path == "/api/version":
            manifest = self._latest_manifest
            # Same bounded mid-warmup wait as the direct handler (see
            # await_model_cache_warmup) so both transports advertise the same
            # capabilities to a probe that lands right after agent start; a
            # warm task still running after the wait is reported via
            # models_pending rather than as an authoritative cold shape.
            warm_task = refresh_stale_model_caches(self._app_state)
            await await_model_cache_warmup(warm_task)
            return {
                "status": 200,
                "body": {
                    "name": "mobaide_agent",
                    "server_version": __version__,
                    "protocol_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
                    "min_client_version": MIN_CLIENT_PROTOCOL_VERSION,
                    # Offload the binary probes off the event loop (see the direct
                    # /api/version handler) so a slow filesystem stat on a missing
                    # CLI's fallback path can't stall the relay dispatch loop.
                    "capabilities": {
                        "cli": await asyncio.to_thread(
                            build_cli_capabilities,
                            getattr(self._app_state, "cli_launchers", {}),
                            models_pending=warm_task is not None
                            and not warm_task.done(),
                        ),
                        "git": GIT_CAPABILITIES,
                        "voice": VOICE_CAPABILITIES,
                        "fs": FS_CAPABILITIES,
                        "autoscan": AUTOSCAN_CAPABILITIES,
                        "chat": await asyncio.to_thread(
                            build_chat_capabilities,
                            getattr(self._app_state, "chat_agents", None) or {},
                            rich_answers=getattr(
                                self._session_manager, "rich_answers_allowed", True
                            ),
                        ),
                        "agent_settings": AGENT_SETTINGS_CAPABILITIES,
                        "custom_agent_types": CUSTOM_AGENT_TYPES_CAPABILITIES,
                        "preview": True,
                    },
                    "latest_agent_version": newer_version(
                        (manifest or {}).get("version"), __version__
                    ),
                },
            }

        if method == "POST" and path == _FORCE_UPDATE_PATH:
            updater = getattr(self._app_state, "updater", None)
            if updater is None:
                return {
                    "status": 503,
                    "body": {
                        "detail": "Auto-updater is not configured on this agent.",
                    },
                }
            manifest = self._latest_manifest
            if (
                not manifest
                or not manifest.get("manifest_body")
                or not manifest.get("version")
            ):
                return {
                    "status": 409,
                    "body": {
                        "detail": (
                            "No manifest pointer available — agent has not "
                            "received a rollout yet."
                        ),
                    },
                }
            outcome = await updater.force_update_now(
                manifest["manifest_body"],
                manifest.get("manifest_signature", ""),
                manifest["version"],
                exit_after_stage=False,
            )
            logger.info("relay.force_update_now outcome=%s", outcome)
            if outcome == "staged":
                # Defer the restart so the proxy_response frame reaches
                # central_server first. A bare sys.exit from a loop callback
                # left the process running and offline (see restart.py).
                asyncio.get_running_loop().call_later(1.0, request_restart)
            return {"status": 200, "body": {"outcome": outcome}}

        if method == "GET" and path == "/api/sessions":
            sessions = self._session_manager.list_sessions()
            return {
                "status": 200,
                "body": [session_to_wire_dict(s) for s in sessions],
            }

        if method == "POST" and path == "/api/sessions":
            try:
                parsed = CreateSessionRequest.model_validate(body or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            if parsed.project_name is None and parsed.cwd is not None:
                err = _validate_adhoc_cwd_or_error(parsed.cwd)
                if err is not None:
                    return {"status": 400, "body": {"detail": err}}
            session_id = uuid.uuid4().hex[:12]
            claude_options = (
                parsed.claude_options.to_options()
                if parsed.claude_options is not None
                else None
            )
            codex_options = (
                parsed.codex_options.to_options()
                if parsed.codex_options is not None
                else None
            )
            antigravity_options = (
                parsed.antigravity_options.to_options()
                if parsed.antigravity_options is not None
                else None
            )
            opencode_options = (
                parsed.opencode_options.to_options()
                if parsed.opencode_options is not None
                else None
            )
            copilot_options = (
                parsed.copilot_options.to_options()
                if parsed.copilot_options is not None
                else None
            )
            cursor_options = (
                parsed.cursor_options.to_options()
                if parsed.cursor_options is not None
                else None
            )
            junie_options = (
                parsed.junie_options.to_options()
                if parsed.junie_options is not None
                else None
            )
            pi_options = (
                parsed.pi_options.to_options()
                if parsed.pi_options is not None
                else None
            )
            try:
                custom_command, custom_label = resolve_custom_launch(
                    getattr(self._app_state, "custom_agent_types", None),
                    parsed.cli,
                    parsed.resolved_command,
                    parsed.resolved_name,
                )
            except CustomTypeNotFound:
                return {"status": 404, "body": {"detail": CUSTOM_TYPE_NOT_FOUND}}
            try:
                (
                    kind,
                    spawn_command,
                    spawn_env,
                    claude_options,
                    codex_options,
                    antigravity_options,
                    opencode_options,
                    copilot_options,
                    cursor_options,
                    junie_options,
                    pi_options,
                ) = resolve_spawn_args(
                    parsed.cli,
                    claude_options,
                    codex_options,
                    antigravity_options,
                    parsed.command,
                    parsed.env,
                    resolve_default_shell(),
                    resolved_command=custom_command,
                    opencode_options=opencode_options,
                    copilot_options=copilot_options,
                    cursor_options=cursor_options,
                    junie_options=junie_options,
                    pi_options=pi_options,
                )
            except CustomCommandUnresolvedError as exc:
                # An unknown/malformed custom kind, or a relay too old to
                # inject resolved_command — a clean 400, never the generic
                # 500 from _proxy_response's catch-all.
                return {"status": 400, "body": {"detail": str(exc)}}
            chat_error = chat_request_error(
                parsed.ui, kind, parsed.chat_resume_id, self._session_manager
            )
            if chat_error is not None:
                return {"status": 400, "body": {"detail": chat_error}}
            config = SessionConfig(
                session_id=session_id,
                command=spawn_command,
                cwd=parsed.cwd,
                env=spawn_env,
                rows=parsed.rows,
                cols=parsed.cols,
                project_name=parsed.project_name,
                claude_options=claude_options,
                codex_options=codex_options,
                antigravity_options=antigravity_options,
                opencode_options=opencode_options,
                copilot_options=copilot_options,
                cursor_options=cursor_options,
                junie_options=junie_options,
                pi_options=pi_options,
                worktree=parsed.worktree,
                branch_name=parsed.branch_name,
                base_branch=parsed.base_branch,
                kind=kind,
                kind_label=custom_label if isinstance(kind, str) else None,
                ui=parsed.ui or "terminal",
                chat_resume_id=parsed.chat_resume_id,
                rich_answers=parsed.rich_answers is True,
                restorable=True,
            )
            session = await self._session_manager.create_session(config)
            self._bridge_on_live_tunnel(session, ws)
            info = session.to_info()
            return {
                "status": 201,
                "body": session_to_wire_dict(info),
            }

        m = _SESSION_STOP_ROUTE.match(path)
        if m and method == "DELETE":
            session_id = m.group(1)
            force = (query or {}).get("force", "false").lower() == "true"
            remove_worktree = (
                (query or {}).get("remove_worktree", "false").lower() == "true"
            )
            try:
                await stop_session_and_worktree(
                    self._session_manager,
                    session_id,
                    force=force,
                    remove_worktree=remove_worktree,
                    app_state=self._app_state,
                    actor=None,
                )
                return {"status": 204, "body": None}
            except KeyError:
                return {
                    "status": 404,
                    "body": {"detail": "Session not found"},
                }

        chat_session_id = match_chat_respond_route(path)
        if chat_session_id is not None and method == "POST":
            try:
                answer = ChatRespondRequest.model_validate(body or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            status_code, payload = await answer_chat_request(
                self._session_manager, chat_session_id, answer.request_id, answer.choice
            )
            return {"status": status_code, "body": payload}

        m = _re.match(r"^/api/sessions/([^/]+)/scrollback$", path)
        if m and method == "GET":
            session_id = m.group(1)
            lines_param = int((query or {}).get("lines", 1000))
            session = await self._session_manager.get_session(session_id)
            if session is None:
                return {
                    "status": 404,
                    "body": {"detail": "Session not found"},
                }
            scrollback = session.get_scrollback()
            if len(scrollback) > lines_param:
                scrollback = scrollback[-lines_param:]
            return {
                "status": 200,
                "body": {
                    "session_id": session_id,
                    "lines": scrollback,
                    "total": len(scrollback),
                },
            }

        # Workspaces CRUD — delegate to the shared service layer so direct HTTP
        # and relay-forwarded requests produce identical semantics, including
        # audit events and bus broadcasts.
        workspaces_resp = await self._dispatch_workspaces(method, path, body)
        if workspaces_resp is not None:
            return workspaces_resp

        custom_types_resp = self._dispatch_custom_agent_types(method, path, body)
        if custom_types_resp is not None:
            return custom_types_resp

        git_resp = await self._dispatch_git(method, path, body, query)
        if git_resp is not None:
            return git_resp

        session_git_resp = await self._dispatch_session_git(method, path, query, body)
        if session_git_resp is not None:
            return session_git_resp

        files_resp = await self._dispatch_session_files(method, path, query)
        if files_resp is not None:
            return files_resp

        linear_resp = await self._dispatch_linear_discovery(method, path)
        if linear_resp is not None:
            return linear_resp

        voice_resp = await self._dispatch_voice(method, path, body)
        if voice_resp is not None:
            return voice_resp

        settings_resp = await self._dispatch_agent_settings(method, path, body)
        if settings_resp is not None:
            return settings_resp

        if method == "GET" and path == "/api/fs/dirs":
            q = (query or {}).get("q") or None
            try:
                listing = await list_dirs((query or {}).get("path", ""), q)
            except FsListError as exc:
                return {"status": exc.status, "body": {"detail": exc.detail}}
            return {"status": 200, "body": listing.model_dump()}

        if method == "GET" and path == "/api/autoscan/list":
            mgr = getattr(self._app_state, "autoscan_manager", None)
            if mgr is None:
                return {
                    "status": 200,
                    "body": {
                        "scans": [],
                        "capacity": 0,
                        "max_scans": 0,
                        "available_projects": [],
                    },
                }
            return {"status": 200, "body": mgr.list_response()}

        if method == "POST" and path == "/api/autoscan/start":
            mgr = getattr(self._app_state, "autoscan_manager", None)
            if mgr is None:
                return {
                    "status": 503,
                    "body": {"detail": "Auto-scan not available"},
                }
            try:
                parsed = StartScanRequest.model_validate(body or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            claude_options = (
                parsed.claude_options.to_options()
                if parsed.claude_options is not None
                else None
            )
            try:
                instance = await mgr.start(
                    parsed.project_name,
                    client_options=claude_options,
                    request=parsed.to_start(),
                )
            except AutoScanSourceError as exc:
                return {"status": 400, "body": {"detail": str(exc)}}
            except AutoScanAlreadyRunning as exc:
                return {"status": 409, "body": {"detail": str(exc)}}
            except AutoScanCapacityReached as exc:
                return {"status": 429, "body": {"detail": str(exc)}}
            except ValueError as exc:
                return {"status": 404, "body": {"detail": str(exc)}}
            return {"status": 200, "body": instance.to_dto()}

        github_resp = await self._dispatch_autoscan_github(method, path, body, query, ws)
        if github_resp is not None:
            return github_resp

        templates_resp = self._dispatch_autoscan_templates(method, path, body)
        if templates_resp is not None:
            return templates_resp

        if method == "POST" and path == "/api/autoscan/stop":
            mgr = getattr(self._app_state, "autoscan_manager", None)
            if mgr is None:
                return {
                    "status": 503,
                    "body": {"detail": "Auto-scan not available"},
                }
            body = body or {}
            workspace_name = body.get("project_name", "")
            try:
                await mgr.stop(workspace_name)
                return {"status": 200, "body": {"status": "stopped"}}
            except KeyError:
                return {
                    "status": 404,
                    "body": {"detail": "No active scan for workspace"},
                }

        if method == "POST" and path == "/api/autoscan/run-now":
            mgr = getattr(self._app_state, "autoscan_manager", None)
            if mgr is None:
                return {
                    "status": 503,
                    "body": {"detail": "Auto-scan not available"},
                }
            body = body or {}
            workspace_name = body.get("project_name", "")
            instance = mgr.get(workspace_name)
            if instance is None:
                return {
                    "status": 404,
                    "body": {"detail": "No active scan for workspace"},
                }
            instance.request_immediate_scan()
            dto = instance.to_dto()
            return {
                "status": 200,
                "body": {
                    "ok": True,
                    "project_name": workspace_name,
                    "next_scan_at": dto.get("next_scan_at"),
                },
            }

        if method == "POST" and path == "/api/codex/login":
            # Mirrors the direct-HTTP ``/api/codex/login`` handler so relay and
            # LAN clients get identical semantics. ``resolve_binary`` raising
            # ``CliBinaryNotFoundError`` propagates to ``_proxy_response``'s
            # 503 handler (as ``POST /api/sessions`` does).
            launcher = getattr(self._app_state, "codex_launcher", None)
            if launcher is None:
                return {
                    "status": 503,
                    "body": {"detail": "Codex is not configured on this agent."},
                }
            try:
                parsed = CodexLoginRequest.model_validate(body or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            codex_bin = launcher.resolve_binary()
            env = os.environ.copy()
            prepend_path_dir(env, os.path.dirname(codex_bin))
            ok, detail = await codex_login_with_api_key(
                parsed.api_key.get_secret_value(),
                codex_bin=codex_bin,
                env=env,
            )
            if ok:
                return {"status": 200, "body": {"authenticated": True}}
            # 400 (not 401): a rejected key is bad input — a 401 would make the
            # Android AuthInterceptor refresh + retry, re-running the subprocess.
            return {
                "status": 400,
                "body": {"detail": f"Codex login failed: {detail}"},
            }

        return {
            "status": 404,
            "body": {"detail": f"Unknown proxy route: {method} {path}"},
        }

    def _dispatch_custom_agent_types(
        self, method: str, path: str, body: dict | None
    ) -> dict | None:
        """Handle ``/api/custom-agent-types`` through the shared service, or
        return ``None`` for another path."""
        prefix = "/api/custom-agent-types"
        if path != prefix and not path.startswith(prefix + "/"):
            return None
        store = getattr(self._app_state, "custom_agent_types", None)
        if not isinstance(store, CustomAgentTypesStore):
            return {"status": 500, "body": {"detail": "custom agent types store not configured"}}
        event_bus = getattr(self._app_state, "event_bus", None)
        rest = path[len(prefix):]

        def invalid(exc: ValidationError) -> dict:
            return {"status": 422, "body": {"detail": _scrub_validation_errors(exc)}}

        try:
            if rest == "" and method == "GET":
                return {"status": 200, "body": custom_types_payload(store)}
            if rest == "" and method == "POST":
                try:
                    create = CreateCustomAgentTypeRequest.model_validate(body or {})
                except ValidationError as exc:
                    return invalid(exc)
                row = create_custom_type(store, create, event_bus=event_bus, actor=None)
                return {"status": 201, "body": row}
            m = re.fullmatch(r"/([^/]+)", rest)
            if m and method == "PATCH":
                try:
                    update = UpdateCustomAgentTypeRequest.model_validate(body or {})
                except ValidationError as exc:
                    return invalid(exc)
                row = update_custom_type(
                    store, m.group(1), update, event_bus=event_bus, actor=None
                )
                return {"status": 200, "body": row}
            if m and method == "DELETE":
                delete_custom_type(store, m.group(1), event_bus=event_bus, actor=None)
                return {"status": 204, "body": None}
        except CustomTypeNotFound:
            return {"status": 404, "body": {"detail": CUSTOM_TYPE_NOT_FOUND}}
        except CustomTypeConflict as exc:
            return {"status": 409, "body": {"detail": str(exc)}}
        return {"status": 405, "body": {"detail": "Method Not Allowed"}}

    async def _dispatch_workspaces(
        self,
        method: str,
        path: str,
        body: dict | None,
    ) -> dict | None:
        """Handle ``/api/projects`` requests through the shared service layer.

        Returns a proxy-response dict for a matching route, or ``None`` to
        signal that the caller should fall through to the next handler.
        """
        import re as _re

        store = getattr(self._app_state, "workspaces_store", None)
        if store is None:
            if path == "/api/projects" or path.startswith("/api/projects/"):
                return {
                    "status": 500,
                    "body": {"detail": "workspaces store not configured"},
                }
            return None

        autoscan_manager = getattr(self._app_state, "autoscan_manager", None)
        event_bus = getattr(self._app_state, "event_bus", None)
        # The relay channel has already authenticated the agent token but we
        # don't thread a per-request username through the proxy today;
        # audit events therefore carry ``actor=None`` from this code path.
        actor: str | None = None

        if path == "/api/projects":
            if method == "GET":
                return {"status": 200, "body": list_workspaces(store)}
            if method == "POST":
                try:
                    model = WorkspaceWriteModel.model_validate(body or {})
                except ValidationError as exc:
                    return {
                        "status": 422,
                        "body": {"detail": _scrub_validation_errors(exc)},
                    }
                try:
                    created = create_workspace(
                        store, model, event_bus=event_bus, actor=actor,
                    )
                    return {"status": 201, "body": created}
                except DuplicateWorkspaceError as exc:
                    return {"status": 409, "body": {"detail": str(exc)}}

        if path == "/api/projects/order" and method == "PATCH":
            try:
                model = ReorderRequest.model_validate(body or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            try:
                result = reorder_workspaces(
                    store, model, event_bus=event_bus, actor=actor,
                )
                return {"status": 200, "body": result}
            except ReorderSetMismatchError as exc:
                return {"status": 400, "body": {"detail": str(exc)}}

        m = _re.match(r"^/api/projects/([^/]+)$", path)
        if m:
            name = m.group(1)
            if method == "PUT":
                try:
                    patch = WorkspaceUpdateModel.model_validate(body or {})
                except ValidationError as exc:
                    return {
                        "status": 422,
                        "body": {"detail": _scrub_validation_errors(exc)},
                    }
                try:
                    updated = update_workspace(
                        store, autoscan_manager, name, patch,
                        event_bus=event_bus, actor=actor,
                    )
                    return {"status": 200, "body": updated}
                except KeyError as exc:
                    return {
                        "status": 404,
                        "body": {"detail": str(exc).strip("'")},
                    }
                except (WorkspaceInUseError, ValueError) as exc:
                    return {"status": 409, "body": {"detail": str(exc)}}
            if method == "DELETE":
                try:
                    delete_workspace(
                        store, autoscan_manager, name,
                        event_bus=event_bus, actor=actor,
                    )
                    return {"status": 204, "body": None}
                except KeyError as exc:
                    return {
                        "status": 404,
                        "body": {"detail": str(exc).strip("'")},
                    }
                except WorkspaceInUseError as exc:
                    return {"status": 409, "body": {"detail": str(exc)}}

        return None

    async def _dispatch_git(
        self,
        method: str,
        path: str,
        body: dict | None,
        query: dict | None = None,
    ) -> dict | None:
        """Handle ``/api/projects/{name}/git/...`` requests through the shared
        service layer so direct HTTP and relay-forwarded requests produce
        byte-identical responses (matters for the mobile busy-conflict dialog,
        which expects ``body.detail.busy_by`` on 409, not ``body.busy_by``).

        Returns a proxy-response dict for a matching route, or ``None`` to
        signal that the caller should fall through to the next handler.
        """
        match = re.match(
            r"^/api/projects/([^/]+)/git/"
            r"(items|items:delete|branches|checkout|worktree-bases|delete-jobs"
            r"|delete-jobs/([^/]+))$",
            path,
        )
        if match is None:
            return None
        name, route, job_id = match.group(1), match.group(2), match.group(3)
        if job_id is not None:
            route = "delete-jobs/{job_id}"
        is_items = route == "items"

        store = getattr(self._app_state, "workspaces_store", None)
        if store is None:
            return {
                "status": 500,
                "body": {"detail": "workspaces store not configured"},
            }

        manager = getattr(self._app_state, "worktree_manager", None)
        if manager is None:
            return {
                "status": 500,
                "body": {"detail": "worktree manager not configured"},
            }

        workspace = store.get(name)
        if workspace is None:
            return {
                "status": 404,
                "body": {"detail": f"Workspace '{name}' not found"},
            }
        workspace_root = workspace.path
        if not safe_path_exists(Path(workspace_root) / ".git"):
            return {
                "status": 400,
                "body": {"detail": f"Workspace '{name}' is not a git repository"},
            }

        if is_items and method == "GET":
            try:
                q = GitItemsQuery.model_validate(query or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            try:
                items = await list_git_items(workspace_root, manager, remote=q.remote)
            except Exception as exc:
                mapped = git_changes_http_error_for(exc)
                if mapped is None:
                    raise
                return {"status": mapped[0], "body": mapped[1]}
            return {
                "status": 200,
                "body": GitItemsResponse(items=items).model_dump(),
            }

        if route == "worktree-bases" and method == "GET":
            try:
                bases_query = WorktreeBasesQuery.model_validate(query or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            try:
                bases = await list_worktree_bases(
                    workspace_root,
                    manager,
                    last_used=store.get_last_worktree_base(workspace.name),
                    refresh=bases_query.refresh,
                )
            except Exception as exc:
                mapped = git_changes_http_error_for(exc)
                if mapped is None:
                    raise
                return {"status": mapped[0], "body": mapped[1]}
            return {"status": 200, "body": bases.model_dump()}

        if route == "delete-jobs/{job_id}" and method == "GET":
            try:
                job = delete_job_registry.get(job_id or "")
            except Exception as exc:
                mapped = git_changes_http_error_for(exc)
                if mapped is None:
                    raise
                return {"status": mapped[0], "body": mapped[1]}
            return {"status": 200, "body": job.model_dump()}

        post_routes = {
            "items:delete": (GitDeleteRequest, delete_git_items),
            "delete-jobs": (GitDeleteRequest, delete_job_registry.start),
            "branches": (GitBranchCreateRequest, create_branch),
            "checkout": (GitCheckoutRequest, checkout_ref),
        }
        if route in post_routes and method == "POST":
            model, handler = post_routes[route]
            try:
                req = model.model_validate(body or {})
            except ValidationError as exc:
                return {
                    "status": 422,
                    "body": {"detail": _scrub_validation_errors(exc)},
                }
            try:
                resp = await handler(
                    req,
                    workspace_name=workspace.name,
                    workspace_root=workspace_root,
                    manager=manager,
                    session_manager=getattr(
                        self._app_state, "session_manager", None,
                    ),
                    autoscan_manager=getattr(
                        self._app_state, "autoscan_manager", None,
                    ),
                    event_bus=getattr(self._app_state, "event_bus", None),
                    actor=None,
                )
            except GitItemBusyError as exc:
                return {
                    "status": 409,
                    "body": {
                        "detail": BusyByResponse(
                            busy_by=exc.busy_by,
                        ).model_dump(),
                    },
                }
            except Exception as exc:
                mapped = git_changes_http_error_for(exc)
                if mapped is None:
                    raise
                return {"status": mapped[0], "body": mapped[1]}
            status_code = 202 if route == "delete-jobs" else 200
            return {"status": status_code, "body": resp.model_dump()}

        return None

    async def _dispatch_session_git(
        self,
        method: str,
        path: str,
        query: dict | None,
        body: dict | None = None,
    ) -> dict | None:
        """Handle ``/api/sessions/{id}/git/*`` through the shared service
        layer — same 200/400/404/409/422/503/504 bodies as the FastAPI
        router."""
        m = re.match(
            r"^/api/sessions/([^/]+)/git/"
            r"(status|diff|stage|unstage|discard|commit|commit/context"
            r"|fetch|pull|push|jobs/([^/]+)|jobs/([^/]+)/cancel"
            r"|rebase|rebase/continue|rebase/skip|rebase/abort"
            r"|conflict|conflict/resolve|conflict/take|conflict/restore)$",
            path,
        )
        if m is None:
            return None
        session_id, route = m.group(1), m.group(2)
        job_id = m.group(3) or m.group(4)
        if job_id is not None:
            route = "jobs/cancel" if route.endswith("/cancel") else "jobs"
        expected = (
            "GET"
            if route in ("status", "diff", "commit/context", "jobs", "conflict")
            else "POST"
        )
        if method != expected:
            return None
        session = await self._session_manager.get_session(session_id)
        if session is None:
            return {
                "status": 404,
                "body": {"detail": f"Session '{session_id}' not found"},
            }
        info = session.to_info()
        cwd = info.cwd
        workspace_name = getattr(info, "project_name", None)
        event_bus = getattr(self._app_state, "event_bus", None)
        q = query or {}
        request_models = {
            "stage": GitPathsRequest,
            "unstage": GitPathsRequest,
            "discard": GitDiscardRequest,
            "commit": GitCommitRequest,
            "pull": GitPullRequest,
            "push": GitPushRequest,
            "rebase": GitRebaseRequest,
            "conflict/resolve": GitConflictResolveRequest,
            "conflict/take": GitConflictTakeRequest,
            "conflict/restore": GitConflictRestoreRequest,
        }
        req = None
        if route in request_models:
            try:
                req = request_models[route].model_validate(body or {})
            except ValidationError as exc:
                return {"status": 422, "body": {"detail": _scrub_validation_errors(exc)}}
        try:
            if route == "fetch":
                resp = await job_registry.start(
                    "fetch", cwd=cwd, session_id=session_id,
                    workspace_name=workspace_name, event_bus=event_bus,
                )
            elif route == "pull":
                resp = await job_registry.start(
                    "pull", cwd=cwd, session_id=session_id,
                    workspace_name=workspace_name, event_bus=event_bus,
                    pull_mode=req.mode,
                )
            elif route == "push":
                resp = await job_registry.start(
                    "push", cwd=cwd, session_id=session_id,
                    workspace_name=workspace_name, event_bus=event_bus,
                    force=req.force,
                )
            elif route == "jobs":
                resp = job_registry.get(str(job_id))
            elif route == "jobs/cancel":
                resp = await job_registry.cancel(str(job_id))
            elif route == "status":
                resp = await get_session_git_status(
                    session_id=session_id, cwd=cwd, etag=q.get("etag"),
                )
            elif route == "diff":
                resp = await get_session_git_diff(
                    cwd=cwd,
                    path=q.get("path"),
                    scope=q.get("scope"),
                    context=q.get("context", 3),
                    orig_path=q.get("orig_path"),
                )
            elif route == "commit/context":
                resp = await get_session_commit_context(cwd=cwd)
            elif route == "rebase":
                resp = await start_session_rebase(
                    cwd=cwd, onto=req.onto, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
            elif route == "rebase/continue":
                resp = await continue_session_rebase(
                    cwd=cwd, workspace_name=workspace_name, event_bus=event_bus,
                )
            elif route == "rebase/skip":
                resp = await skip_session_rebase(
                    cwd=cwd, workspace_name=workspace_name, event_bus=event_bus,
                )
            elif route == "rebase/abort":
                resp = await abort_session_rebase(
                    cwd=cwd, workspace_name=workspace_name, event_bus=event_bus,
                )
            elif route == "conflict":
                resp = await get_session_conflict(cwd=cwd, path=q.get("path"))
            elif route == "conflict/resolve":
                resp = await resolve_session_conflict(
                    cwd=cwd, request=req, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
            elif route == "conflict/take":
                resp = await take_session_conflict(
                    cwd=cwd, request=req, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
            elif route == "conflict/restore":
                resp = await restore_session_conflict(
                    cwd=cwd, request=req, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
            elif route == "stage":
                resp = await stage_session_paths(
                    cwd=cwd, paths=req.paths, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
            elif route == "unstage":
                resp = await unstage_session_paths(
                    cwd=cwd, paths=req.paths, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
            elif route == "discard":
                resp = await discard_session_paths(
                    cwd=cwd, paths=req.paths, scope=req.scope,
                    workspace_name=workspace_name, event_bus=event_bus,
                )
            else:
                resp = await commit_session(
                    cwd=cwd, request=req, workspace_name=workspace_name,
                    event_bus=event_bus,
                )
        except Exception as exc:
            mapped = git_changes_http_error_for(exc)
            if mapped is None:
                raise
            return {"status": mapped[0], "body": mapped[1]}
        return {"status": 200, "body": resp.model_dump(mode="json")}

    def _spawn_aside(
        self,
        ctrl: dict,
        tasks: set[asyncio.Task],
        limit: int,
        run: Callable[[dict], Awaitable[None]],
        name: str,
        busy_detail: Any = "Too many requests in flight",
    ) -> None:
        """Run a slow proxy route aside from the tunnel reader, so it never
        holds up other frames; past ``limit`` in flight it answers 503."""
        if len(tasks) >= limit:
            coro = self._send_proxy_result(
                ctrl, {"status": 503, "body": {"detail": busy_detail}},
            )
        else:
            coro = run(ctrl)
        task = asyncio.create_task(coro, name=name)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def _spawn_session_create(self, ctrl: dict, ws: ClientConnection) -> None:
        self._spawn_aside(
            ctrl,
            self._session_create_tasks,
            MAX_SESSION_CREATE_TASKS,
            lambda c: self._run_proxy_aside(c, ws),
            "relay-session-create",
            busy_detail="Too many sessions are starting. Try again in a moment.",
        )

    def _spawn_session_stop(self, ctrl: dict, ws: ClientConnection) -> None:
        self._spawn_aside(
            ctrl,
            self._session_stop_tasks,
            MAX_SESSION_STOP_TASKS,
            lambda c: self._run_proxy_aside(c, ws),
            "relay-session-stop",
            busy_detail="Too many sessions are stopping. Try again in a moment.",
        )

    async def _run_proxy_aside(self, ctrl: dict, ws: ClientConnection) -> None:
        resp = await self._proxy_response(ctrl, ws)
        await self._send_proxy_result(
            ctrl, {"status": resp.get("status", 200), "body": resp.get("body")},
        )

    def _spawn_legacy_session_create(self, ctrl: dict, ws: ClientConnection) -> None:
        if len(self._session_create_tasks) >= MAX_SESSION_CREATE_TASKS:
            coro = self._send_control_live({
                "type": "session_create_failed",
                "session_id": ctrl.get("session_id", ""),
                "error": "Too many sessions are starting. Try again in a moment.",
            }, ws)
        else:
            coro = self._handle_create_session(ctrl, ws)
        task = asyncio.create_task(coro, name="relay-legacy-session-create")
        self._session_create_tasks.add(task)
        task.add_done_callback(self._session_create_tasks.discard)

    async def _send_control_live(self, msg: dict, ws: ClientConnection) -> None:
        target = self._ws if self._ws is not None else ws
        try:
            await target.send(encode(CH_CONTROL, "", json.dumps(msg).encode()))
        except Exception as exc:
            logger.info("relay.control_send_failed type=%s: %s", msg.get("type"), exc)

    def _bridge_on_live_tunnel(self, session: Any, ws: ClientConnection) -> None:
        """Bridge on the live tunnel, never a closed one.

        A stale entry on a closed tunnel would stop ``_bridge_existing_sessions``
        bridging the session on the next one, so a closed tunnel is skipped."""
        live = self._ws if self._ws is not None else ws
        if getattr(live, "state", None) in (State.CLOSING, State.CLOSED):
            return
        self._bridge_session(session, live)

    def _spawn_voice_proxy(self, ctrl: dict) -> None:
        self._spawn_aside(
            ctrl,
            self._voice_proxy_tasks,
            MAX_VOICE_PROXY_TASKS,
            self._run_voice_proxy,
            "relay-voice-proxy",
            busy_detail={
                "code": "voice_busy",
                "message": "Too many voice requests are in flight.",
            },
        )

    def _spawn_settings_proxy(self, ctrl: dict) -> None:
        self._spawn_aside(
            ctrl,
            self._settings_proxy_tasks,
            MAX_SETTINGS_PROXY_TASKS,
            self._run_settings_proxy,
            "relay-settings-proxy",
        )

    async def _run_settings_proxy(self, ctrl: dict) -> None:
        method = str(ctrl.get("method", "GET")).upper()
        path = str(ctrl.get("path", ""))
        try:
            result = await self._dispatch_agent_settings(
                method, path, ctrl.get("body"), caller=_settings_caller(ctrl)
            )
            if result is None:
                result = {
                    "status": 404,
                    "body": {"detail": f"Unknown proxy route: {method} {path}"},
                }
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            result = {"status": 500, "body": {"detail": str(exc)}}
        await self._send_proxy_result(ctrl, result)

    async def _dispatch_agent_settings(
        self,
        method: str,
        path: str,
        body: dict | None,
        *,
        caller: SettingsCaller = "relay",
    ) -> dict | None:
        """``/api/agent/settings`` with the same service calls, models and
        error bodies as ``mobaide.agent.settings.router``; ``None`` for any
        other path."""
        if path not in _AGENT_SETTINGS_PATHS:
            return None
        service = getattr(self._app_state, "agent_settings", None)
        if not isinstance(service, AgentSettingsService):
            return {
                "status": 503,
                "body": {
                    "detail": {
                        "code": "settings_unavailable",
                        "message": "Agent settings are not available.",
                    }
                },
            }
        try:
            if method == "GET" and path == _AGENT_SETTINGS_PATH:
                resp = service.status()
            elif method == "PUT" and path.endswith("/keep_awake"):
                request = KeepAwakeSettingsRequest.model_validate(body or {})
                resp = await service.set_keep_awake(request.enabled)
            elif method == "PUT" and path.endswith("/continue_interrupted_chats"):
                chats_request = ContinueInterruptedChatsRequest.model_validate(body or {})
                resp = await service.set_continue_interrupted_chats(chats_request.enabled)
            elif method == "PUT" and path.endswith("/antigravity_key"):
                key_request = AntigravityKeyRequest.model_validate(body or {})
                resp = await service.save_antigravity_key(key_request.api_key.get_secret_value())
            elif method == "DELETE" and path.endswith("/antigravity_key"):
                resp = await service.remove_antigravity_key()
            elif method == "PUT" and path.endswith("/antigravity_use_for"):
                use_request = AntigravityUseForRequest.model_validate(body or {})
                resp = await service.set_antigravity_use_for(list(use_request.use_for))
            elif method == "PUT" and path.endswith("/previews"):
                if self._previews is not None:
                    self._previews.require_change_path(secure=caller != "relay")
                previews_request = PreviewsSettingsRequest.model_validate(body or {})
                resp = await service.set_previews_allowed(
                    previews_request.allowed,
                    caller=caller,
                    accept_unencrypted=previews_request.accept_unencrypted,
                )
            else:
                return None
        except ValidationError as exc:
            return {"status": 422, "body": {"detail": _scrub_validation_errors(exc)}}
        except AgentSettingsError as exc:
            return {"status": exc.status, "body": {"detail": exc.detail()}}
        except PreviewError as exc:
            return {"status": exc.status, "body": {"detail": exc.detail()}}
        return {"status": 200, "body": resp.model_dump(mode="json")}

    async def _run_previews_proxy(self, ctrl: dict) -> None:
        method = str(ctrl.get("method", "GET")).upper()
        path = str(ctrl.get("path", ""))
        try:
            result = await self._dispatch_previews(
                method,
                path,
                ctrl.get("body"),
                ctrl.get("query"),
                secure=callable(ctrl.get("_reply")),
            )
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            result = {"status": 500, "body": {"detail": str(exc)}}
        await self._send_proxy_result(ctrl, result)

    async def _dispatch_previews(
        self,
        method: str,
        path: str,
        body: dict | None,
        query: dict | None,
        *,
        secure: bool,
    ) -> dict:
        """``/api/previews`` with the same service calls, models and error
        bodies as ``mobaide.preview.router``. ``secure``: the request came on
        a device's secure request channel."""
        service = self._previews
        if service is None:
            return {
                "status": 503,
                "body": {
                    "detail": {
                        "code": "previews_unavailable",
                        "message": "Previews are not available.",
                    }
                },
            }
        grant_route = _PREVIEW_GRANT_ROUTE.match(path)
        try:
            if path == _PREVIEWS_PATH and method == "GET":
                session_id = (query or {}).get("session_id")
                resp = await service.status(
                    session_id if isinstance(session_id, str) and session_id else None
                )
                return {"status": 200, "body": resp.model_dump(mode="json")}
            if path == _PREVIEWS_PATH and method == "POST":
                service.require_change_path(secure=secure)
                request = CreatePreviewRequest.model_validate(body or {})
                grant, created = await service.create(request.port, request.session_id)
                return {"status": 201 if created else 200, "body": grant.model_dump(mode="json")}
            if grant_route is not None and method == "DELETE":
                service.require_change_path(secure=secure)
                await service.delete(grant_route.group(1))
                return {"status": 204, "body": None}
        except ValidationError as exc:
            return {"status": 422, "body": {"detail": _scrub_validation_errors(exc)}}
        except PreviewError as exc:
            return {"status": exc.status, "body": {"detail": exc.detail()}}
        if path == _PREVIEWS_PATH or grant_route is not None:
            return {"status": 405, "body": {"detail": "Method Not Allowed"}}
        return {"status": 404, "body": {"detail": f"Unknown proxy route: {method} {path}"}}

    def _preview_auth_message(self) -> dict[str, object]:
        """The first message of the preview socket: the tunnel's auth shape."""
        return {
            "type": "auth",
            "agent_id": self._config.agent_id,
            "token": self._config.agent_token,
            "protocol_version": PROTOCOL_VERSION,
            "agent_version": __version__,
            "capabilities": {"preview": True},
        }

    def _spawn_autoscan_proxy(self, ctrl: dict, ws: ClientConnection) -> None:
        """Run an Auto Scan route aside from the tunnel reader: each call to
        GitHub or Linear can take seconds."""
        self._spawn_aside(
            ctrl,
            self._autoscan_proxy_tasks,
            MAX_AUTOSCAN_PROXY_TASKS,
            lambda c: self._run_autoscan_proxy(c, ws),
            "relay-autoscan-proxy",
        )

    async def _run_autoscan_proxy(self, ctrl: dict, ws: ClientConnection) -> None:
        try:
            resp = await asyncio.wait_for(
                self._proxy_response(ctrl, ws), timeout=_AUTOSCAN_PROXY_TIMEOUT,
            )
            result = {"status": resp.get("status", 200), "body": resp.get("body")}
        except TimeoutError:
            logger.warning("relay.autoscan_proxy_timeout path=%s", ctrl.get("path"))
            result = {
                "status": 504,
                "body": {"detail": "The issue tracker did not answer in time. Try again."},
            }
        # On the live tunnel: one that reconnected meanwhile still gets it.
        await self._send_proxy_result(ctrl, result)

    def _spawn_chat_proxy(self, ctrl: dict) -> None:
        """A stored-chat-sessions listing or delete: the first call starts
        the agent process, which takes seconds."""
        self._spawn_aside(
            ctrl,
            self._chat_proxy_tasks,
            MAX_CHAT_PROXY_TASKS,
            self._run_chat_proxy,
            "relay-chat-proxy",
        )

    def _spawn_git_proxy(self, ctrl: dict) -> None:
        self._spawn_aside(
            ctrl,
            self._git_proxy_tasks,
            MAX_GIT_PROXY_TASKS,
            self._run_git_proxy,
            "relay-git-proxy",
        )

    async def _run_git_proxy(self, ctrl: dict) -> None:
        method = str(ctrl.get("method", "GET")).upper()
        path = str(ctrl.get("path", ""))
        try:
            result = await self._dispatch_git(
                method, path, ctrl.get("body"), ctrl.get("query"),
            )
            if result is None:
                result = {
                    "status": 404,
                    "body": {"detail": f"Unknown proxy route: {method} {path}"},
                }
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            result = {"status": 500, "body": {"detail": str(exc)}}
        await self._send_proxy_result(ctrl, result)

    def _spawn_files_proxy(self, ctrl: dict) -> None:
        self._spawn_aside(
            ctrl,
            self._files_proxy_tasks,
            MAX_FILES_PROXY_TASKS,
            self._run_files_proxy,
            "relay-session-files",
        )

    async def _run_files_proxy(self, ctrl: dict) -> None:
        method = str(ctrl.get("method", "GET")).upper()
        path = str(ctrl.get("path", ""))
        try:
            result = await self._dispatch_session_files(method, path, ctrl.get("query"))
            if result is None:
                result = {
                    "status": 404,
                    "body": {"detail": f"Unknown proxy route: {method} {path}"},
                }
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            result = {"status": 500, "body": {"detail": str(exc)}}
        await self._send_proxy_result(ctrl, result)

    async def _dispatch_session_files(
        self, method: str, path: str, query: dict | None
    ) -> dict | None:
        """``GET /api/sessions/{id}/files`` with the same service call and
        bodies as ``mobaide.agent.fs.router``; ``None`` for any other route."""
        m = _SESSION_FILES_ROUTE.match(path)
        if m is None or method != "GET":
            return None
        session_id = m.group(1)
        session = await self._session_manager.get_session(session_id)
        if session is None:
            return {
                "status": 404,
                "body": {"detail": f"Session '{session_id}' not found"},
            }
        q = query or {}
        raw_limit = q.get("limit")
        try:
            limit = int(raw_limit) if raw_limit is not None else None
        except (TypeError, ValueError):
            return {"status": 422, "body": {"detail": "limit must be an integer"}}
        try:
            listing = await list_session_files(session.to_info().cwd, q.get("q"), limit)
        except FsListError as exc:
            return {"status": exc.status, "body": {"detail": exc.detail}}
        return {"status": 200, "body": listing.model_dump()}

    async def _run_chat_proxy(self, ctrl: dict) -> None:
        method = str(ctrl.get("method", "GET")).upper()
        path = str(ctrl.get("path", ""))
        query = ctrl.get("query") or {}
        kind = match_chat_sessions_route(path)
        stored = match_chat_session_route(path)
        try:
            if method == "DELETE" and stored is not None:
                status, body = await delete_chat_session(
                    getattr(self._app_state, "chat_catalog", None),
                    self._session_manager,
                    *stored,
                )
                result = {"status": status, "body": body}
            elif method != "GET" or kind is None:
                result = {
                    "status": 405,
                    "body": {"detail": f"Unknown proxy route: {method} {path}"},
                }
            else:
                status, body = await list_chat_sessions(
                    getattr(self._app_state, "chat_catalog", None),
                    self._session_manager,
                    kind,
                    cwd=query.get("cwd"),
                    cursor=query.get("cursor"),
                )
                result = {"status": status, "body": body}
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            result = {"status": 500, "body": {"detail": str(exc)}}
        await self._send_proxy_result(ctrl, result)

    async def _run_voice_proxy(self, ctrl: dict) -> None:
        method = str(ctrl.get("method", "GET")).upper()
        path = str(ctrl.get("path", ""))
        try:
            result = await self._dispatch_voice(method, path, ctrl.get("body"))
            if result is None:
                result = {
                    "status": 404,
                    "body": {"detail": f"Unknown proxy route: {method} {path}"},
                }
        except Exception as exc:
            logger.warning("relay.proxy_request_failed path=%s: %s", path, exc)
            result = {"status": 500, "body": {"detail": str(exc)}}
        await self._send_proxy_result(ctrl, result)

    async def _send_proxy_result(self, ctrl: dict, result: dict) -> None:
        reply: Any = ctrl.get("_reply")
        if callable(reply):
            # A request-channel request: the answer goes back inside the
            # device's secure connection, or nowhere when that one closed.
            await reply(result.get("status", 200), result.get("body"))
            return
        # Whatever tunnel is live now: the central server matches the reply
        # by request_id, so an answer that outlived a reconnect still lands.
        ws = self._ws
        if ws is None:
            logger.info("relay.aside_proxy_dropped path=%s", ctrl.get("path"))
            return
        resp = {
            "type": "proxy_response",
            "request_id": ctrl.get("request_id", ""),
            "status": result.get("status", 200),
            "body": result.get("body"),
        }
        try:
            await ws.send(encode(CH_CONTROL, "", json.dumps(resp).encode()))
        except Exception as exc:
            logger.info("relay.aside_proxy_send_failed path=%s: %s", ctrl.get("path"), exc)

    async def _dispatch_voice(
        self, method: str, path: str, body: dict | None
    ) -> dict | None:
        """``/api/voice/*`` with the same service calls, models and error
        bodies as ``mobaide.voice.router``; ``None`` for any other path."""
        route_match = _VOICE_ROUTE.match(path)
        dictation_match = None if route_match else _VOICE_DICTATION_ROUTE.match(path)
        if route_match is None and dictation_match is None:
            return None
        voice = getattr(self._app_state, "voice", None)
        if not isinstance(voice, VoiceService):
            return {
                "status": 503,
                "body": {
                    "detail": {
                        "code": "voice_unavailable",
                        "message": "Voice input is not available.",
                    }
                },
            }
        try:
            if route_match is not None:
                route = route_match.group(1)
                if method == "GET" and route == "status":
                    resp = voice.status()
                elif method == "POST" and route == "install":
                    request = VoiceInstallRequest.model_validate(body or {})
                    resp = await voice.install(request.model_id)
                elif method == "POST" and route == "install/cancel":
                    resp = await voice.cancel_install()
                elif method == "DELETE" and route == "model":
                    resp = await voice.remove()
                elif method == "POST" and route == "dictations":
                    VoiceDictationCreateRequest.model_validate(body or {})
                    resp = await voice.create_dictation()
                elif method == "POST" and route == "cleanup":
                    cleanup_request = VoiceCleanupRequest.model_validate(body or {})
                    resp = await voice.cleanup_transcript(
                        cleanup_request.text, cleanup_request.kind
                    )
                elif method == "PUT" and route == "cleanup/settings":
                    settings_request = VoiceCleanupSettingsRequest.model_validate(body or {})
                    resp = voice.set_cleanup_enabled(settings_request.enabled)
                else:
                    return None
            else:
                assert dictation_match is not None
                dictation_id, action = dictation_match.group(1), dictation_match.group(2)
                if method == "POST" and action == "audio":
                    resp = await voice.append_audio(
                        dictation_id, VoiceDictationAudioRequest.model_validate(body or {})
                    )
                elif method == "POST" and action == "finish":
                    resp = await voice.finish_dictation(
                        dictation_id, VoiceDictationFinishRequest.model_validate(body or {})
                    )
                elif method == "DELETE" and action is None:
                    await voice.delete_dictation(dictation_id)
                    return {"status": 204, "body": None}
                else:
                    return None
        except ValidationError as exc:
            return {"status": 422, "body": {"detail": _scrub_validation_errors(exc)}}
        except VoiceError as exc:
            mapped = voice_http_error_for(exc)
            assert mapped is not None
            return {"status": mapped[0], "body": mapped[1]}
        return {"status": 200, "body": resp.model_dump(mode="json")}

    async def _dispatch_linear_discovery(
        self,
        method: str,
        path: str,
    ) -> dict | None:
        """Handle ``GET /api/projects/{name}/linear/(labels|states)`` over relay.

        Mirrors the FastAPI endpoints in ``agent/workspaces/router.py`` so mobile
        clients connecting through the central server reach the same surface.
        Returns 404 if the workspace is unknown, 400 if the workspace has no
        ``linear_api_key``, 502 on upstream Linear failure, otherwise the
        deduped-by-name list returned by the agent's :class:`LinearApiClient`.
        """
        m = re.match(r"^/api/projects/([^/]+)/linear/(labels|states)$", path)
        if not m or method != "GET":
            return None

        name = m.group(1)
        kind = m.group(2)

        store = getattr(self._app_state, "workspaces_store", None)
        if store is None:
            return {
                "status": 500,
                "body": {"detail": "workspaces store not configured"},
            }
        workspace = store.get(name)
        if workspace is None:
            return {
                "status": 404,
                "body": {"detail": f"Workspace '{name}' not found"},
            }
        api_key = workspace.linear_api_key
        if not api_key:
            return {
                "status": 400,
                "body": {
                    "detail": (
                        f"Workspace '{name}' has no linear_api_key configured; "
                        "set one before fetching Linear metadata."
                    ),
                },
            }
        rate_limiter: LinearRateLimiter | None = getattr(
            self._app_state, "linear_rate_limiter", None,
        )
        client = LinearApiClient(api_key=api_key, rate_limiter=rate_limiter)
        try:
            if kind == "labels":
                items = await client.get_labels()
            else:
                items = await client.get_workflow_states()
        except Exception as exc:
            logger.warning(
                "linear.discovery.%s_failed workspace=%s error=%s",
                kind, name, exc,
            )
            return {
                "status": 502,
                "body": {
                    "detail": (
                        f"Failed to fetch {'labels' if kind == 'labels' else 'workflow states'} "
                        "from Linear"
                    ),
                },
            }
        return {"status": 200, "body": items}

    def _enqueue_session_input(
        self,
        session_id: str,
        payload: bytes,
        ws: ClientConnection,
    ) -> None:
        """Queue an inbound CH_SESSION_IO frame for the session's input pump.

        Never blocks the tunnel reader: the pump absorbs the submit/execute
        write delays so other sessions and CH_CONTROL traffic keep flowing.
        On overflow the frame is dropped with a warning.
        """
        queue = self._input_queues.get(session_id)
        if queue is None:
            queue = asyncio.Queue(maxsize=INPUT_QUEUE_MAXSIZE)
            self._input_queues[session_id] = queue
            self._input_pumps[session_id] = asyncio.create_task(
                self._session_input_pump(session_id, queue, ws),
                name=f"relay-input-{session_id}",
            )
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            logger.warning(
                "relay.input_queue_full session_id=%s — dropping frame",
                session_id,
            )

    async def _session_input_pump(
        self,
        session_id: str,
        queue: asyncio.Queue[bytes],
        ws: ClientConnection,
    ) -> None:
        """Consume queued PTY frames for one session, strictly in order.

        A failing frame (e.g. the PTY dies during the delayed-CR window) is
        logged and skipped — it must neither kill the pump nor tear down the
        relay tunnel.
        """
        try:
            while True:
                payload = await queue.get()
                if isinstance(payload, _RelayInput) and self.check_strict_mode():
                    continue
                try:
                    await self._handle_session_input(session_id, payload, ws)
                except Exception as exc:
                    logger.warning(
                        "relay.session_input_failed session_id=%s: %s",
                        session_id,
                        exc,
                    )
        except asyncio.CancelledError:
            pass
        finally:
            # Deregister only our own entries. A successor pump may already
            # be registered for this session (late frame arriving between the
            # removed-session sweep's cancel+pop and this unwind); popping
            # unconditionally would orphan it on an unreachable queue.
            if self._input_queues.get(session_id) is queue:
                self._input_queues.pop(session_id, None)
            if self._input_pumps.get(session_id) is asyncio.current_task():
                self._input_pumps.pop(session_id, None)

    async def _handle_session_input(
        self,
        session_id: str,
        payload: bytes,
        ws: ClientConnection,
    ) -> None:
        """Route incoming PTY frames from relay to a local session.

        A frame naming an unknown session is **dropped**, never treated as a
        request to spawn one. Both mobile clients re-assert their cached PTY
        size on every socket connect, so attaching to a stale session id
        (agent restarted, session swept, resumed id from preferences) would
        otherwise materialize a phantom session out of a resize frame.

        ``_handle_mobile_attach`` normally answers the stale attach with a
        ``stopped`` state frame; this path repeats it once per unknown id to
        cover the case where the attach was missed, so the client never waits
        on a state frame while its frames go in the bin.
        """
        if not payload:
            return

        session = await self._session_manager.get_session(session_id)
        if session is None:
            self._unknown_session_input_total += 1
            # First sight of an id warns; repeats stay at debug. A client left
            # attached to a swept session re-sends on every keystroke and every
            # reconnect, so warning per frame would bury the log.
            log = (
                logger.debug
                if session_id in self._unknown_session_notified
                else logger.warning
            )
            log(
                "relay.session_input.unknown_session session_id=%s total=%d "
                "— dropping frame",
                session_id,
                self._unknown_session_input_total,
            )
            await self._notify_session_unknown(session_id, ws)
            return

        frame_type = payload[:1]
        frame_data = payload[1:]

        if frame_type == FRAME_CHAT_COMMAND:
            if is_chat_session(session) and frame_data:
                await session.handle_command(frame_data)
        elif frame_type == FRAME_INPUT:
            if frame_data:
                await session.write(frame_data)
        elif frame_type == FRAME_EXECUTE:
            if frame_data:
                await session.write_execute(frame_data)
        elif frame_type == FRAME_SUBMIT:
            if frame_data:
                await session.write_submit(frame_data)
        elif frame_type == FRAME_RESIZE:
            if len(frame_data) >= 4:
                rows, cols = struct.unpack(">HH", frame_data[:4])
                await session.resize(rows, cols)

    async def _notify_session_unknown(
        self, session_id: str, ws: ClientConnection
    ) -> None:
        """Tell the mobile once that ``session_id`` does not exist here.

        The set is capped rather than grown without bound: a client that keeps
        pushing frames for ids this agent never had must not be able to inflate
        agent memory. Clearing on overflow at worst re-sends a duplicate state
        frame, which is idempotent for the client.
        """
        if session_id in self._unknown_session_notified:
            return
        if len(self._unknown_session_notified) >= UNKNOWN_SESSION_NOTIFY_CAP:
            self._unknown_session_notified.clear()
        self._unknown_session_notified.add(session_id)
        await self._send_stopped_frame(session_id, ws, "session_input")

    async def _send_stopped_frame(
        self, session_id: str, ws: ClientConnection, source: str
    ) -> None:
        """Tell the mobile this agent has no such session.

        Shared by the attach path and the dropped-input path, which must agree
        on what a client sees for an unknown id. Deliberately *not* shared with
        the once-per-id dedupe above: ``_handle_mobile_attach`` has to re-send
        unconditionally on every attach, or a re-opened terminal keeps a grayed
        out keyboard waiting on a state frame that never comes.
        """
        try:
            stopped = _state_frame("stopped", None)
            await ws.send(encode(CH_SESSION_IO, session_id, stopped))
        except Exception:
            logger.debug(
                "relay.%s.stopped_frame_failed session_id=%s",
                source,
                session_id,
                exc_info=True,
            )

    async def _send_session_handshake(
        self,
        session_id: str,
        session: Any,
        ws: ClientConnection,
    ) -> None:
        """Send state + replay marker + chunked ring + replay-end marker.

        Mirrors ``mobaide.agent.ws.session_io.session_io`` — the chunked
        sequence keeps individual envelope payloads small enough for the
        relay tunnel and for the mobile emulator to process each chunk
        within a UI frame on append.
        """
        # The snapshot and the queued request go together, with no await
        # between them: the pump sends the replay where it is in the queue
        # and drops the events whose output the snapshot already holds; the
        # fan-out can still be handing those over.
        bridge = self._bridges.get(session_id)
        entry = self._bridge_queues.get(session_id)
        bridged = (
            bridge is not None
            and not bridge.done()
            and entry is not None
            and entry[1] is ws
        )
        if bridged and session_id in self._pending_replays:
            # The relay sends each frame of a session to all its clients, so
            # the queued replay, not started yet, reaches this client too.
            return
        frames, seq = replay_snapshot(session)
        self._replayed_seq[session_id] = seq
        if bridged:
            _queue_replay(entry[0], _Replay(frames), seq)
            self._pending_replays.add(session_id)
            return
        try:
            for frame in frames:
                await ws.send(encode(CH_SESSION_IO, session_id, frame))
        except Exception as exc:
            logger.debug(
                "relay.handshake_send_failed session_id=%s: %s",
                session_id,
                exc,
            )

    async def _bridge_existing_sessions(self, ws: ClientConnection) -> None:
        """Bridge all currently-active sessions to the relay tunnel."""
        for info in self._session_manager.list_sessions():
            session = await self._session_manager.get_session(info.session_id)
            if session:
                self._bridge_session(session, ws)

    def _bridge_session(self, session: Any, ws: ClientConnection) -> None:
        """Subscribe to a session's fanout and forward output as envelopes."""
        sid = session.session_id
        if sid in self._bridges:
            return

        from mobaide.agent.ws.session_io import ensure_fanout

        fanout = ensure_fanout(self._app_state, session)
        consumer_queue = fanout.subscribe()

        task = asyncio.create_task(
            self._session_output_pump(sid, consumer_queue, fanout, ws),
            name=f"relay-bridge-{sid}",
        )
        self._bridges[sid] = task
        self._bridge_queues[sid] = (consumer_queue, ws)
        self._pending_replays.discard(sid)

    async def _session_output_pump(
        self,
        session_id: str,
        queue: asyncio.Queue,
        fanout: Any,
        ws: ClientConnection,
    ) -> None:
        """Pump session events and send as CH_SESSION_IO envelopes."""
        try:
            while True:
                event: SessionEvent | _Replay = await queue.get()
                if isinstance(event, _Replay):
                    self._pending_replays.discard(session_id)
                if self._ws is None:
                    break
                if not self._plaintext_session_wanted(session_id):
                    # Only secure connections read this session now.
                    continue
                if not isinstance(event, _Replay) and in_replay(
                    event, self._replayed_seq.get(session_id, 0),
                ):
                    continue
                try:
                    if isinstance(event, _Replay):
                        for frame in event.frames:
                            await ws.send(encode(CH_SESSION_IO, session_id, frame))
                        continue
                    frame = await session_event_frame(
                        self._session_manager, session_id, event
                    )
                    if frame is not None:
                        await ws.send(encode(CH_SESSION_IO, session_id, frame))
                except Exception as exc:
                    logger.debug(
                        "relay.bridge_send_error session_id=%s: %s",
                        session_id,
                        exc,
                    )
                    break
        except asyncio.CancelledError:
            pass
        finally:
            fanout.unsubscribe(queue)
            self._bridges.pop(session_id, None)
            entry = self._bridge_queues.get(session_id)
            if entry is not None and entry[0] is queue:
                del self._bridge_queues[session_id]
                self._pending_replays.discard(session_id)
                self._replayed_seq.pop(session_id, None)

    async def _watch_session_changes(self, ws: ClientConnection) -> None:
        """Watch EventBus for new/removed sessions and auto-bridge."""
        q = self._event_bus.subscribe()
        try:
            while True:
                event = await q.get()
                if event.type != "sessions.changed":
                    continue
                sessions = event.payload.get("sessions", [])
                current_ids = {s["session_id"] for s in sessions}

                for s in sessions:
                    sid = s["session_id"]
                    if sid not in self._bridges:
                        session = await self._session_manager.get_session(sid)
                        if session:
                            self._bridge_session(session, ws)

                for sid in list(self._bridges):
                    if sid not in current_ids:
                        task = self._bridges.pop(sid, None)
                        if task and not task.done():
                            task.cancel()

                for sid in list(self._input_pumps):
                    if sid not in current_ids:
                        pump = self._input_pumps.get(sid)
                        if pump and not pump.done():
                            pump.cancel()
                        # The pump's finally block pops both dicts; pop here
                        # too so a not-yet-scheduled pump cannot linger.
                        self._input_pumps.pop(sid, None)
                        self._input_queues.pop(sid, None)
        except asyncio.CancelledError:
            pass
        finally:
            self._event_bus.unsubscribe(q)

    async def _forward_session_list(self, ws: ClientConnection) -> None:
        """Forward session-list updates as CH_SESSIONS_LIST envelopes."""
        if self._plaintext_sessions_list_wanted():
            initial = orjson.dumps(_list_session_dicts(self._session_manager))
            await ws.send(encode(CH_SESSIONS_LIST, "", initial))

        q = self._broadcaster.subscribe()
        try:
            while True:
                msg = await q.get()  # str, already JSON-serialized
                if not self._plaintext_sessions_list_wanted():
                    continue
                await ws.send(
                    encode(CH_SESSIONS_LIST, "", msg.encode("utf-8"))
                )
        except asyncio.CancelledError:
            pass
        finally:
            self._broadcaster.unsubscribe(q)

    async def _forward_events(self, ws: ClientConnection) -> None:
        """Forward EventBus events as CH_EVENTS envelopes.

        ``session.attention`` additionally goes out as a CH_CONTROL
        ``user_event`` so the server can reach devices without a live
        user-events socket via push (CH_EVENTS is opaque to the server).
        Once such an attention clears or its session goes, a
        ``session.attention_cleared`` user event follows, so clients that
        see only the user-events channel can drop the alert.
        """
        q = self._event_bus.subscribe()
        try:
            await self._send_stale_attention_clears(ws)
            while True:
                event = await q.get()
                attention = event.type == "session.attention"
                if attention:
                    # Alerts carry titles: read the mode fresh, not the cache.
                    self.check_strict_mode()
                if self._plaintext_events_wanted():
                    payload = orjson.dumps(
                        {"type": event.type, "payload": event.payload}
                    )
                    await ws.send(encode(CH_EVENTS, "", payload))
                if attention:
                    ctrl = _attention_user_event(
                        event.payload, plaintext_copy=not self._strict
                    )
                    if ctrl is not None:
                        await ws.send(
                            encode(CH_CONTROL, "", orjson.dumps(ctrl))
                        )
                        self._attention_announced.add(event.payload["session"]["session_id"])
                    continue
                for session_id in _cleared_attention_ids(event, self._attention_announced):
                    await self._send_attention_cleared(ws, session_id)
        except asyncio.CancelledError:
            pass
        finally:
            self._event_bus.unsubscribe(q)

    async def _read_watchdog(self, ws: ClientConnection) -> None:
        """Abort a tunnel that brings no data for ``read_timeout`` seconds.

        The relay pings at least every 30 s, so a quiet tunnel is dead. Data
        counts when it reaches the socket (``_TunnelConnection``), not when
        the reader takes it.
        """
        timeout = self._config.read_timeout
        if timeout <= 0:
            return
        idle = await wait_for_silence(
            ws, timeout, last_seen=lambda: self._last_frame_at, clock=time.monotonic
        )
        self._read_timed_out = True
        logger.warning(
            "relay.read_timeout agent_id=%s idle=%.0fs",
            self._config.agent_id,
            idle,
        )
        abort_transport(ws)

    async def _send_stale_attention_clears(self, ws: ClientConnection) -> None:
        """On a new tunnel, clear the announced attention that ended while
        no tunnel was up: its bus events went to no subscriber."""
        if not self._attention_announced:
            return
        live = {
            info.session_id: info.attention
            for info in self._session_manager.list_sessions()
        }
        for session_id in sorted(self._attention_announced):
            if not live.get(session_id):
                await self._send_attention_cleared(ws, session_id)

    async def _send_attention_cleared(self, ws: ClientConnection, session_id: str) -> None:
        # Forgotten only after the send returns: a send that raises leaves it for the next tunnel.
        ctrl = _attention_cleared_user_event(session_id)
        await ws.send(encode(CH_CONTROL, "", orjson.dumps(ctrl)))
        self._attention_announced.discard(session_id)

    async def _heartbeat_loop(self, ws: ClientConnection) -> None:
        """Send periodic heartbeats via CH_CONTROL."""
        try:
            while True:
                await asyncio.sleep(self._config.heartbeat_interval)
                await self._send_heartbeat(ws)
        except (asyncio.CancelledError, ConnectionError):
            pass

    async def _send_heartbeat(self, ws: ClientConnection) -> None:
        """Send a single heartbeat control message."""
        hb = encode(
            CH_CONTROL, "", json.dumps({"type": "heartbeat"}).encode()
        )
        await ws.send(hb)

    def _cancel_all_subtasks(self) -> None:
        """Cancel all per-connection tasks and bridge pumps."""
        for t in [
            self._read_watchdog_task,
            self._heartbeat_task,
            self._event_fwd_task,
            self._sesslist_fwd_task,
            self._session_watch_task,
            self._mode_watch_task,
        ]:
            if t and not t.done():
                t.cancel()
        for task in list(self._bridges.values()):
            if not task.done():
                task.cancel()
        self._bridges.clear()
        self._bridge_queues.clear()
        self._pending_replays.clear()
        self._replayed_seq.clear()
        for task in list(self._input_pumps.values()):
            if not task.done():
                task.cancel()
        self._input_pumps.clear()
        self._input_queues.clear()
        for task in list(self._autoscan_streams.values()):
            if not task.done():
                task.cancel()
        self._autoscan_streams.clear()
        self._autoscan_inboxes.clear()
