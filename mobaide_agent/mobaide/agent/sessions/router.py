from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from mobaide.core import (
    CliAuthRequiredError,
    CliBinaryNotFoundError,
    MaxSessionsError,
    SessionConfig,
    SessionManager,
)
from mobaide.acp.agents import ChatAgentUnavailableError
from mobaide.acp.wire import (
    answer_chat_request,
    chat_request_error,
    delete_chat_session,
    list_chat_sessions,
)
from mobaide.core.models import CustomCommandUnresolvedError, resolve_spawn_args
from mobaide.core.shell import resolve_default_shell
from mobaide.linear.worktree import WorktreeCreationError

from ..auth.dependencies import get_current_user
from ..custom_types.service import NOT_FOUND_DETAIL, CustomTypeNotFound, resolve_launch
from ..logging import audit_event, get_logger
from .models import (
    ChatRespondRequest,
    ChatRespondResponse,
    ChatStoredSessionsResponse,
    CreateSessionRequest,
    ScrollbackResponse,
    SessionResponse,
)
from .stop import stop_session as stop_session_and_worktree

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api/sessions",
    tags=["sessions"],
    dependencies=[Depends(get_current_user)],
)


def _validate_adhoc_cwd(cwd: str) -> None:
    """Pre-validate a user-supplied custom-path ``cwd``.

    Raises :class:`HTTPException` 400 for empty / non-absolute /
    non-existent / non-directory inputs so the mobile client surfaces a
    clean error instead of a 500 from a downstream ``FileNotFoundError``
    inside ``ClaudeLauncher`` or ``PtyBackend.spawn``.
    """
    if not cwd:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Custom path cannot be empty",
        )
    p = Path(cwd)
    if not p.is_absolute():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Custom path must be absolute: {cwd}",
        )
    if not p.exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Custom path does not exist: {cwd}",
        )
    if not p.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Custom path is not a directory: {cwd}",
        )


def _get_manager(request: Request) -> SessionManager:
    return request.app.state.session_manager


@router.post("", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    body: CreateSessionRequest,
    request: Request,
) -> SessionResponse:
    """Create a new PTY session."""
    manager = _get_manager(request)
    session_id = uuid.uuid4().hex[:12]
    # A custom kind launches only from this computer's own list: the
    # relay-only ``resolved_*`` fields of the DTO are never read here.
    try:
        custom_command, custom_label = resolve_launch(
            getattr(request.app.state, "custom_agent_types", None), body.cli
        )
    except CustomTypeNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL
        ) from exc
    claude_options = (
        body.claude_options.to_options()
        if body.claude_options is not None
        else None
    )
    codex_options = (
        body.codex_options.to_options()
        if body.codex_options is not None
        else None
    )
    antigravity_options = (
        body.antigravity_options.to_options()
        if body.antigravity_options is not None
        else None
    )
    opencode_options = (
        body.opencode_options.to_options()
        if body.opencode_options is not None
        else None
    )
    copilot_options = (
        body.copilot_options.to_options()
        if body.copilot_options is not None
        else None
    )
    cursor_options = (
        body.cursor_options.to_options()
        if body.cursor_options is not None
        else None
    )
    junie_options = (
        body.junie_options.to_options()
        if body.junie_options is not None
        else None
    )
    pi_options = (
        body.pi_options.to_options()
        if body.pi_options is not None
        else None
    )
    # Pre-validate user-supplied custom paths so the error surfaces as a
    # clean 400 from this layer rather than as a FileNotFoundError-mapped
    # 400 from the launcher or PtyBackend further down. Skipped when a
    # stored workspace is named (server derives cwd from the workspace).
    if body.project_name is None and body.cwd is not None:
        _validate_adhoc_cwd(body.cwd)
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
            body.cli,
            claude_options,
            codex_options,
            antigravity_options,
            body.command,
            body.env,
            resolve_default_shell(),
            resolved_command=custom_command,
            opencode_options=opencode_options,
            copilot_options=copilot_options,
            cursor_options=cursor_options,
            junie_options=junie_options,
            pi_options=pi_options,
        )
    except CustomCommandUnresolvedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    chat_error = chat_request_error(body.ui, kind, body.chat_resume_id, manager)
    if chat_error is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=chat_error)
    config = SessionConfig(
        session_id=session_id,
        command=spawn_command,
        cwd=body.cwd,
        env=spawn_env,
        rows=body.rows,
        cols=body.cols,
        project_name=body.project_name,
        claude_options=claude_options,
        codex_options=codex_options,
        antigravity_options=antigravity_options,
        opencode_options=opencode_options,
        copilot_options=copilot_options,
        cursor_options=cursor_options,
        junie_options=junie_options,
        pi_options=pi_options,
        worktree=body.worktree,
        branch_name=body.branch_name,
        base_branch=body.base_branch,
        kind=kind,
        kind_label=custom_label if isinstance(kind, str) else None,
        ui=body.ui or "terminal",
        chat_resume_id=body.chat_resume_id,
    )
    try:
        session = await manager.create_session(config)
    except MaxSessionsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc).strip("'"),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )
    except CliBinaryNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{exc.cli_name.capitalize()} CLI not found: {exc}",
        )
    except ChatAgentUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"detail": str(exc), "chat_unavailable": True},
        )
    except CliAuthRequiredError as exc:
        # CLI present but not signed in: client-actionable. Uses 409 (not 401) so
        # the Android AuthInterceptor — which refreshes the app JWT and retries on
        # any 401 — can't swallow the marker before the ViewModel reads it. The
        # dict detail carries a `<cli>_auth_required` marker so the app shows a
        # login prompt instead of spawning a session that hangs on the login TUI.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={f"{exc.cli_name}_auth_required": True, "detail": str(exc)},
        )
    except FileNotFoundError as exc:
        # Use ``exc.filename`` (plain str) rather than ``str(exc)`` which
        # embeds ``repr(filename)`` and doubles backslashes — the mobile
        # client would otherwise render ``D:\\\\ML\\\\...`` after one more
        # JSON-encoding layer.
        missing = exc.filename or "workspace path"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Workspace path not found: {missing}",
        )
    except WorktreeCreationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Could not create worktree on branch {exc.branch}: "
                f"{exc.stderr}"
            ),
        )
    except OSError as exc:
        strerror = exc.strerror or "cannot launch session"
        filename = exc.filename or ""
        detail = f"{strerror}: {filename}" if filename else strerror
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )

    # SessionManager.create_session is the single source of truth for
    # `sessions.changed` domain events and fires the eager fanout hook so
    # headless sessions get a SessionEventFanout immediately.
    broadcaster = getattr(request.app.state, "broadcaster", None)
    if broadcaster:
        await broadcaster.notify(manager.list_sessions())

    audit_event(
        "audit.session.created",
        actor=getattr(request.state, "username", None),
        target=session_id,
        outcome="ok",
        command=config.command,
    )
    return SessionResponse.from_info(session.to_info())


@router.get("", response_model=list[SessionResponse])
async def list_sessions(request: Request) -> list[SessionResponse]:
    """List all active sessions."""
    manager = _get_manager(request)
    return [SessionResponse.from_info(info) for info in manager.list_sessions()]


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def stop_session(
    session_id: str,
    request: Request,
    force: bool = False,
    remove_worktree: bool = False,
) -> None:
    """Stop a session by ID; ``remove_worktree`` also removes the worktree
    the agent made for it and that worktree's local branch, in the background."""
    manager = _get_manager(request)
    try:
        await stop_session_and_worktree(
            manager,
            session_id,
            force=force,
            remove_worktree=remove_worktree,
            app_state=request.app.state,
            actor=getattr(request.state, "username", None),
        )
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found",
        )

    # on_session_removed hook (wired in app.py) handles fanout cleanup;
    # stop_session also publishes `sessions.changed`.
    broadcaster = getattr(request.app.state, "broadcaster", None)
    if broadcaster:
        await broadcaster.notify(manager.list_sessions())

    audit_event(
        "audit.session.terminated",
        actor=getattr(request.state, "username", None),
        target=session_id,
        outcome="ok",
        force=force,
        remove_worktree=remove_worktree,
    )


@router.get("/{session_id}/scrollback", response_model=ScrollbackResponse)
async def get_scrollback(
    session_id: str,
    request: Request,
    lines: int = 1000,
) -> ScrollbackResponse:
    """Return the scrollback buffer for a session (for reconnection)."""
    manager = _get_manager(request)
    session = await manager.get_session(session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session '{session_id}' not found",
        )
    buf = session.get_scrollback()
    sliced = buf[-lines:] if lines < len(buf) else buf
    return ScrollbackResponse(
        session_id=session_id,
        lines=sliced,
        total=len(buf),
    )


@router.post(
    "/{session_id}/chat/respond",
    response_model=ChatRespondResponse,
    responses={
        404: {"description": "No chat session with this id"},
        409: {"description": "The request is not pending: answered, cancelled or old"},
        422: {"description": "A notification cannot answer this request"},
    },
)
async def respond_to_chat_request(
    session_id: str, body: ChatRespondRequest, request: Request
) -> ChatRespondResponse:
    """Answer the chat request that a session's ``attention_request`` names
    with its ``allow_once`` or ``reject_once`` option, as a notification's
    Allow or Deny does. The first answer wins."""
    code, payload = await answer_chat_request(
        _get_manager(request), session_id, body.request_id, body.choice
    )
    audit_event(
        "audit.chat.request_answered",
        actor=getattr(request.state, "username", None),
        target=session_id,
        outcome="ok" if code == 200 else "error",
        status=code,
        choice=body.choice,
    )
    if code != 200:
        raise HTTPException(status_code=code, detail=payload["detail"])
    return ChatRespondResponse(**payload)


chat_router = APIRouter(
    prefix="/api/chat",
    tags=["chat"],
    dependencies=[Depends(get_current_user)],
)


@chat_router.get(
    "/{kind}/sessions",
    response_model=ChatStoredSessionsResponse,
    responses={
        400: {"description": "Invalid cwd or cursor"},
        404: {"description": "No chat agent of this kind"},
        409: {"description": "The agent cannot list its sessions"},
        502: {"description": "The agent failed"},
        503: {"description": "The agent cannot run on this host"},
    },
)
async def list_stored_chat_sessions(
    kind: str,
    request: Request,
    cwd: str | None = None,
    cursor: str | None = None,
) -> ChatStoredSessionsResponse:
    """Sessions the agent stored on this host, newest first.

    Includes sessions started outside Mobaide, which a chat session can
    continue (``chat_resume_id`` on create).
    """
    code, body = await list_chat_sessions(
        getattr(request.app.state, "chat_catalog", None),
        _get_manager(request),
        kind,
        cwd=cwd,
        cursor=cursor,
    )
    if code != 200:
        raise HTTPException(status_code=code, detail=body.get("detail"))
    return ChatStoredSessionsResponse.model_validate(body)


@chat_router.delete(
    "/{kind}/sessions/{session_id:path}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={
        400: {"description": "Invalid session id"},
        404: {"description": "No chat agent of this kind"},
        409: {
            "description": (
                "The agent cannot delete its sessions, or the session is open "
                "in a Mobaide chat or in another app on the PC"
            )
        },
        502: {"description": "The agent failed"},
        503: {"description": "The agent cannot run on this host"},
    },
)
async def delete_stored_chat_session(kind: str, session_id: str, request: Request) -> Response:
    """Delete a session the agent stored on this host (ACP ``session/delete``).

    The agent decides how: Claude Code removes the conversation, Codex moves
    it to its archive. An id the agent no longer knows counts as deleted.
    """
    code, body = await delete_chat_session(
        getattr(request.app.state, "chat_catalog", None),
        _get_manager(request),
        kind,
        session_id,
    )
    audit_event(
        "audit.chat_session.deleted",
        actor=getattr(request.state, "username", None),
        target=f"{kind}:{session_id[:200]}",
        outcome="ok" if code == 204 else "error",
        status=code,
    )
    if code != 204:
        raise HTTPException(status_code=code, detail=(body or {}).get("detail"))
    return Response(status_code=status.HTTP_204_NO_CONTENT)
