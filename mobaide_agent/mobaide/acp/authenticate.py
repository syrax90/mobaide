"""ACP ``authenticate`` with a key Mobaide keeps.

``agy acp`` takes the key in the undocumented ``_meta.apiKey``, which keeps it out
of the process env. A build that refuses it answers ``-32602``: the caller
restarts the process with the key in its env, and its commands can read it.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any

from mobaide.core.antigravity_auth import AcpKeyAuth

from .rpc import ERR_INVALID_PARAMS, AcpConnection, AcpRpcError

logger = logging.getLogger(__name__)

AUTHENTICATE_TIMEOUT = 60.0


def advertised_methods(init: Any) -> set[str]:
    """The ids of ``initialize``'s ``authMethods``."""
    raw = init.get("authMethods") if isinstance(init, Mapping) else None
    if not isinstance(raw, list):
        return set()
    return {m["id"] for m in raw if isinstance(m, Mapping) and isinstance(m.get("id"), str)}


def key_auth_for(
    factory: Callable[[], AcpKeyAuth | None] | None, init: Any
) -> AcpKeyAuth | None:
    """The key sign-in to send, when one is set and the agent lists its method."""
    if factory is None:
        return None
    auth = factory()
    if auth is None or auth.method_id not in advertised_methods(init):
        return None
    return auth


def env_with_key(env: Mapping[str, str], auth: AcpKeyAuth) -> dict[str, str]:
    return {**env, auth.env_var: auth.api_key}


async def authenticate(conn: AcpConnection, auth: AcpKeyAuth, *, in_env: bool) -> None:
    params: dict[str, Any] = {"methodId": auth.method_id}
    if not in_env:
        params["_meta"] = {"apiKey": auth.api_key}
    await conn.request("authenticate", params, AUTHENTICATE_TIMEOUT)


KEY_ENV_REFUSED_TEXT = (
    "This Antigravity version takes a Gemini API key only from its environment, "
    "where Auto Scan's commands could read it. Use the terminal view or a Google login."
)


def wants_key_in_env(exc: AcpRpcError, *, in_env: bool, allow_env: bool = True) -> bool:
    """The agent refused ``_meta.apiKey``: try again with the key in its env.
    Raises a clear error instead when ``allow_env`` is False."""
    if in_env or exc.code != ERR_INVALID_PARAMS:
        return False
    if not allow_env:
        raise AcpRpcError(exc.code, KEY_ENV_REFUSED_TEXT) from exc
    return True


async def open_with_key(
    make_conn: Callable[[Mapping[str, str]], AcpConnection],
    env: Mapping[str, str],
    initialize: Callable[[AcpConnection], Any],
    factory: Callable[[], AcpKeyAuth | None] | None,
    *,
    in_env: bool = False,
    allow_env: bool = True,
) -> tuple[AcpConnection, Any]:
    """Start an agent process, ``initialize`` it and sign it in with the
    saved key when one applies. Returns the connection and the
    ``initialize`` reply; on any failure the process is closed.
    ``in_env``: ``env`` already holds the key (the agent refused ``_meta``
    before), so ``authenticate`` goes without it."""
    conn = make_conn(env)
    try:
        while True:
            await conn.start()
            init = await initialize(conn)
            auth = key_auth_for(factory, init)
            if auth is None:
                return conn, init
            try:
                await authenticate(conn, auth, in_env=in_env)
                return conn, init
            except AcpRpcError as exc:
                if not wants_key_in_env(exc, in_env=in_env, allow_env=allow_env):
                    raise
            await conn.close(grace=0.5)
            logger.warning("acp.key_auth_in_env: the agent refused the key in _meta")
            in_env = True
            conn = make_conn(env_with_key(env, auth))
    except BaseException:
        await asyncio.shield(conn.close(grace=0.5))
        raise
