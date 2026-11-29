"""Local-only endpoint that turns Claude Code and Junie hooks into attention state.

The agent spawns each interactive ``claude`` with a per-session ``--settings``
file (see :mod:`mobaide.core.hook_settings`) whose ``http`` hooks POST here. A
Junie terminal session's ``command`` hooks run :mod:`mobaide.core.junie_hook_post`,
which posts here with the token in a header. The
``session_id``, a per-agent ``token`` and the gate-facing ``hook`` kind are query
params baked into the hook URL at spawn, so every hook routes to exactly the
right :class:`TerminalSession` even under concurrent sessions sharing a cwd, and
classifies without the handler having to parse the body. A Claude chat session
(:class:`ChatSession`) gets the same hooks through its ACP adapter; its hooks
send the token in a header instead of the URL.

Routing is all this layer does — whether a hook becomes a user-visible alert is
:mod:`mobaide.core.attention_gate`'s decision.

Security: this endpoint is guarded by a loopback source check **and** the
per-agent token, also when a test stack binds another address. A terminal
session that outlived an agent restart (``PERSIST_TERMINAL_SESSIONS``) still
sends the token of the process that started it: that token is accepted for
that session id only. It carries no auth dependency on
purpose — the only intended caller is the local ``claude`` child process, which
cannot present a user JWT. Handlers stay non-blocking (look-up + in-memory
enqueue, then 200) so a ``Stop`` or ``PreToolUse`` hook — which blocks Claude
until it is answered — never stalls the CLI.
"""
from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Request, Response, status

from mobaide.core.attention_gate import (
    HookKind,
    resolve_hook_kind,
    summarize_hook_payload,
)
from mobaide.core.hook_settings import HOOK_TOKEN_HEADER, remove_session_hooks

from ..logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/internal", tags=["internal"])

# request.client.host values that count as same-host. The local child
# connects as 127.0.0.1; the IPv6 forms are defensive for hosts that resolve
# loopback differently.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def _token_matches(token: str, expected: object) -> bool:
    """Constant-time compare (repo convention for secret comparison).

    An unset or non-string ``expected`` never matches, so the digest call
    never sees None. Compared as bytes so a non-ASCII token query param fails
    closed instead of raising.
    """
    if not isinstance(expected, str) or not expected:
        return False
    return secrets.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


@router.post("/hook")
async def receive_hook(
    request: Request, session_id: str = "", token: str = "", hook: str = "",
) -> Response:
    """Route a Claude Code hook to the addressed session's attention gate."""
    client = request.client
    if client is None or client.host not in _LOOPBACK_HOSTS:
        return Response(status_code=status.HTTP_403_FORBIDDEN)
    expected = getattr(request.app.state, "hook_token", None)
    # A chat session's hooks send the token in a header (``chat_hook_settings``).
    token = token or request.headers.get(HOOK_TOKEN_HEADER, "")
    if not _token_matches(token, expected):
        addressed = (
            await request.app.state.session_manager.get_session(session_id)
            if session_id
            else None
        )
        if not _token_matches(token, getattr(addressed, "adopted_hook_token", None)):
            return Response(status_code=status.HTTP_403_FORBIDDEN)

    try:
        parsed = await request.json()
    except Exception:
        parsed = None
    # A hook body is always a JSON object, but the gate reads it field by field,
    # so anything else is normalized away rather than allowed to raise here.
    body: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    event_name = body.get("hook_event_name", "")
    kind = resolve_hook_kind(hook, event_name if isinstance(event_name, str) else "")
    if kind is None or not session_id:
        return Response(status_code=status.HTTP_200_OK)

    session = await request.app.state.session_manager.get_session(session_id)
    if session is None:
        # Late hook fired after liveness cleanup removed the session — normal.
        return Response(status_code=status.HTTP_200_OK)

    session.on_claude_hook(kind, body)
    summary = summarize_hook_payload(body)
    if kind is HookKind.END:
        remove_session_hooks(
            session_id,
            request.app.state.config.port,
            hooks_dir=getattr(request.app.state, "hooks_dir", None),
        )
        logger.info(
            "hook.session_ended",
            session_id=session_id,
            reason=str(body.get("reason") or "other"),
            **summary,
        )
    elif kind is HookKind.TOOL:
        # One per tool call: too frequent for the info log.
        logger.debug(
            "hook.received", session_id=session_id, hook=kind.value, **summary,
        )
    else:
        logger.info(
            "hook.received", session_id=session_id, hook=kind.value, **summary,
        )
    return Response(status_code=status.HTTP_200_OK)
