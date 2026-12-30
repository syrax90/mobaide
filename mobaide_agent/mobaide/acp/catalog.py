"""Lists the sessions an ACP agent has stored on this host.

This is what lets a user continue, in the chat UI, a session that was
started outside Mobaide (for example by running ``claude`` in a terminal):
``session/list`` finds it, and a chat session then opens it with
``session/load``. One connection per agent kind is kept for a short idle
period so that paging through the list does not respawn the agent.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from mobaide import __version__

from .agents import ChatAgentSpec, ChatAgentUnavailableError, ChatLaunchPlan
from .authenticate import open_with_key
from .install import PROBE_POOL, AdapterInstallError
from .rpc import (
    ERR_AUTH_REQUIRED,
    ERR_INVALID_PARAMS,
    ERR_METHOD_NOT_FOUND,
    ERR_NOT_FOUND,
    AcpConnection,
    AcpProcessError,
    AcpRpcError,
)

logger = logging.getLogger(__name__)

IDLE_SECONDS = 60.0
INIT_TIMEOUT = 120.0
LIST_TIMEOUT = 30.0
DELETE_TIMEOUT = 20.0
# How long a request waits for a first-use adapter install. The relay gives
# up on a request after 30 s, so a longer install keeps running in the
# background and the request asks the user to try again.
SETUP_WAIT = 15.0
PAGE_MAX = 200
# How many agent pages one request reads on while each holds hidden rows only.
HIDDEN_PAGE_HOPS = 10
TITLE_MAX = 200


OPEN_IN_MOBAIDE_DETAIL = "This session is open in a Mobaide chat. Close the chat first."
OPEN_ELSEWHERE_DETAIL = "Another app on your PC has this session open. Close it there first."


class ChatCatalogError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class _Lister:
    def __init__(self, conn: AcpConnection, can_list: bool, can_delete: bool = False) -> None:
        self.conn = conn
        self.can_list = can_list
        self.can_delete = can_delete
        self.idle_handle: asyncio.TimerHandle | None = None


class ChatCatalog:
    def __init__(
        self,
        specs: Mapping[str, ChatAgentSpec],
        *,
        hidden_folders: Iterable[str | os.PathLike[str]] = (),
    ) -> None:
        """``hidden_folders`` hold sessions that are the agent's own work,
        not the user's (the voice cleanup runs): they are never listed."""
        self._specs = specs
        hidden = [os.fspath(folder) for folder in hidden_folders]
        self._hidden = (
            frozenset(hidden)
            | frozenset(os.path.realpath(f) for f in hidden)
            | frozenset(_path_key(f) for f in hidden)
        )
        self._listers: dict[str, _Lister] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._setups: dict[str, asyncio.Future[ChatLaunchPlan]] = {}

    async def list_sessions(
        self, kind: str, *, cwd: str | None, cursor: str | None
    ) -> dict[str, Any]:
        spec = self._specs.get(kind)
        if spec is None or not spec.supports_resume:
            raise ChatCatalogError(404, f"Chat sessions are not available for {kind}")
        if cwd is not None and (not os.path.isabs(cwd) or "\x00" in cwd):
            raise ChatCatalogError(400, "cwd must be an absolute path")
        lock = self._locks.setdefault(kind, asyncio.Lock())
        async with lock:
            real_cwd: str | None = None
            if cwd and getattr(spec, "lists_real_folder", False):
                loop = asyncio.get_running_loop()
                real_cwd = await loop.run_in_executor(PROBE_POOL, os.path.realpath, cwd)
            lister = await self._lister(kind, spec)
            params: dict[str, Any] = {}
            if cwd:
                params["cwd"] = real_cwd or cwd
            if cursor:
                params["cursor"] = cursor
            try:
                if not lister.can_list:
                    raise ChatCatalogError(409, f"{spec.display_name} cannot list its sessions")
                # One time budget for every hop: the relay stops waiting
                # for the whole request after 30 s.
                loop = asyncio.get_running_loop()
                deadline = loop.time() + LIST_TIMEOUT
                for _ in range(HIDDEN_PAGE_HOPS):
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        raise TimeoutError("The agent did not answer in time")
                    result = await lister.conn.request("session/list", params, remaining)
                    page = await self._page(spec, result, cwd)
                    # A page of hidden rows alone would read as "no sessions":
                    # clients drop the cursor of an empty page.
                    if page["sessions"] or not page["next_cursor"] or not self._hidden:
                        break
                    params = {**params, "cursor": page["next_cursor"]}
            except (AcpRpcError, AcpProcessError, TimeoutError) as exc:
                raise await self._failure(kind, spec, exc) from None
            finally:
                self._arm_idle(kind)
        page["can_delete"] = lister.can_delete
        if real_cwd is not None and real_cwd != cwd:
            # The agent answers with the real path: give the rows back the
            # folder as the client asked for it, so they match its workspace.
            for row in page["sessions"]:
                if row["cwd"] == real_cwd:
                    row["cwd"] = cwd
        return page

    async def delete_session(
        self, kind: str, session_id: str, *, open_in_mobaide: Callable[[], bool]
    ) -> None:
        """Sends ``session/delete``. The agent picks a soft or a hard delete.

        ``open_in_mobaide`` is asked again right before the request: the
        agent process can take seconds to start, and a chat session may open
        the conversation meanwhile.
        """
        spec = self._specs.get(kind)
        if spec is None or not spec.supports_resume:
            raise ChatCatalogError(404, f"Chat sessions are not available for {kind}")
        lock = self._locks.setdefault(kind, asyncio.Lock())
        async with lock:
            lister = await self._lister(kind, spec)
            try:
                if not lister.can_delete:
                    raise ChatCatalogError(409, f"{spec.display_name} cannot delete its sessions")
                presence = getattr(spec, "presence", None)
                if presence is not None:
                    loop = asyncio.get_running_loop()
                    if await loop.run_in_executor(PROBE_POOL, presence.open_elsewhere, session_id):
                        raise ChatCatalogError(409, OPEN_ELSEWHERE_DETAIL)
                if open_in_mobaide():
                    raise ChatCatalogError(409, OPEN_IN_MOBAIDE_DETAIL)
                try:
                    await lister.conn.request(
                        "session/delete", {"sessionId": session_id}, DELETE_TIMEOUT
                    )
                except AcpRpcError as exc:
                    # Already gone: what the user asked for.
                    if exc.code != ERR_NOT_FOUND:
                        raise
            except (AcpRpcError, AcpProcessError, TimeoutError) as exc:
                raise await self._failure(kind, spec, exc) from None
            finally:
                self._arm_idle(kind)

    async def _failure(
        self, kind: str, spec: ChatAgentSpec, exc: AcpRpcError | AcpProcessError | TimeoutError
    ) -> ChatCatalogError:
        """The client error for a failed request to the lister."""
        if isinstance(exc, AcpRpcError):
            if exc.code == ERR_AUTH_REQUIRED:
                # An agent can read its login only when it starts: the
                # next request must get a new process.
                await self._drop(kind)
                return ChatCatalogError(
                    502,
                    f"{spec.display_name} is not signed in on the PC. "
                    "Start a new chat session to sign in.",
                )
            # The message can be a generic JSON-RPC line; ``details`` has the reason.
            details = exc.data.get("details") if isinstance(exc.data, dict) else None
            reason = details if isinstance(details, str) and details.strip() else exc.message
            return ChatCatalogError(400 if exc.code == ERR_INVALID_PARAMS else 502, reason)
        await self._drop(kind)
        return ChatCatalogError(502, str(exc) or "The agent did not answer")

    async def _page(self, spec: ChatAgentSpec, result: Any, cwd: str | None) -> dict[str, Any]:
        """One ``session/list`` answer as a client page, hidden folders left out."""
        if not getattr(spec, "lists_all_folders", False):
            return _normalize_page(result, self._hidden)
        # The agent ignored ``cwd`` and listed every folder: filter and order
        # here, off the event loop (one realpath per row).
        presence = getattr(spec, "presence", None)
        return await asyncio.get_running_loop().run_in_executor(
            PROBE_POOL, _local_page, result, cwd, presence, self._hidden
        )

    async def close(self) -> None:
        for setup in self._setups.values():
            setup.cancel()
        self._setups.clear()
        for kind in list(self._listers):
            await self._drop(kind)

    async def _lister(self, kind: str, spec: ChatAgentSpec) -> _Lister:
        existing = self._listers.get(kind)
        if existing is not None:
            # A dead lister's idle timer would otherwise drop its replacement.
            if existing.idle_handle is not None:
                existing.idle_handle.cancel()
                existing.idle_handle = None
            if existing.conn.alive:
                return existing
            self._listers.pop(kind, None)
            await existing.conn.close(grace=0.5)
        try:
            plan = await self._plan(kind, spec)
        except TimeoutError:
            raise ChatCatalogError(
                503,
                f"Setting up {spec.display_name} chat for first use. Try again in a minute.",
            ) from None
        except ChatAgentUnavailableError as exc:
            raise ChatCatalogError(503, str(exc)) from None
        except AdapterInstallError as exc:
            raise ChatCatalogError(502, str(exc)) from None

        async def no_requests(method: str, params: Any) -> Any:
            raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method}")

        def make_conn(env: Mapping[str, str]) -> AcpConnection:
            return AcpConnection(
                plan.argv,
                cwd=plan.process_cwd or os.path.expanduser("~"),
                env=dict(env),
                on_notification=lambda _m, _p: None,
                on_request=no_requests,
                name=f"acp-catalog-{kind}",
                min_grace=plan.min_close_grace,
            )

        async def initialize(conn: AcpConnection) -> Any:
            return await conn.request(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "mobaide", "title": "Mobaide", "version": __version__},
                },
                INIT_TIMEOUT,
            )

        try:
            # The list needs the same login as the chats (``agy acp``
            # refuses ``session/list`` while signed out).
            conn, init = await open_with_key(make_conn, plan.env, initialize, plan.authenticate)
        except (OSError, AcpProcessError, AcpRpcError, TimeoutError) as exc:
            raise ChatCatalogError(502, f"Could not start {spec.display_name}: {exc}") from None
        caps = init.get("agentCapabilities") if isinstance(init, dict) else None
        session_caps = caps.get("sessionCapabilities") if isinstance(caps, dict) else None
        can_list = isinstance(session_caps, dict) and session_caps.get("list") is not None
        # ACP: a client must not call ``session/delete`` unless advertised.
        can_delete = isinstance(session_caps, dict) and session_caps.get("delete") is not None
        lister = _Lister(
            conn,
            can_list and bool(caps.get("loadSession")),  # type: ignore[union-attr]
            can_delete,
        )
        self._listers[kind] = lister
        return lister

    async def _plan(self, kind: str, spec: ChatAgentSpec) -> ChatLaunchPlan:
        """The launch plan, waiting at most :data:`SETUP_WAIT` seconds. On a
        timeout the setup goes on, and the next request joins it."""
        setup = self._setups.get(kind)
        if setup is None:
            setup = asyncio.ensure_future(spec.catalog_plan())  # type: ignore[attr-defined]
            self._setups[kind] = setup

            def done(future: asyncio.Future[ChatLaunchPlan]) -> None:
                if self._setups.get(kind) is future:
                    del self._setups[kind]
                if not future.cancelled():
                    future.exception()  # retrieved: nobody may await a late failure

            setup.add_done_callback(done)
        return await asyncio.wait_for(asyncio.shield(setup), SETUP_WAIT)

    def _arm_idle(self, kind: str) -> None:
        lister = self._listers.get(kind)
        if lister is None:
            return
        if lister.idle_handle is not None:
            lister.idle_handle.cancel()
        loop = asyncio.get_running_loop()
        lister.idle_handle = loop.call_later(
            IDLE_SECONDS, lambda: asyncio.ensure_future(self._drop(kind))
        )

    async def drop(self, kind: str) -> None:
        """Close the lister of ``kind``: the next request starts one with the
        current login (after the Antigravity key or its switches changed)."""
        await self._drop(kind)

    async def _drop(self, kind: str) -> None:
        lister = self._listers.pop(kind, None)
        if lister is None:
            return
        if lister.idle_handle is not None:
            lister.idle_handle.cancel()
        await lister.conn.close(grace=1.0)


# agy on Windows stores its folders as "/D:/work": a rooted path on the
# current drive, which is not the folder "D:/work".
_SLASHED_DRIVE = re.compile(r"^/[A-Za-z]:[\\/]")
_WINDOWS = os.name == "nt"


def _native_cwd(entry: Any) -> Any:
    """The row with a Windows folder written as the OS writes it."""
    if not _WINDOWS or not isinstance(entry, dict):
        return entry
    cwd = entry.get("cwd")
    if isinstance(cwd, str) and _SLASHED_DRIVE.match(cwd):
        return {**entry, "cwd": cwd[1:]}
    return entry


def _path_key(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.normpath(os.fspath(path)))


def _in_hidden_folder(entry: Any, hidden: frozenset[str]) -> bool:
    cwd = entry.get("cwd") if isinstance(entry, dict) else None
    return isinstance(cwd, str) and (cwd in hidden or _path_key(cwd) in hidden)


def _local_page(
    result: Any, cwd: str | None, presence: Any, hidden: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """A page of an agent that lists every folder at once: the rows of
    ``cwd`` (compared as real paths), newest first, each marked when another
    app on the PC has it open (``open_elsewhere``). Rows of a ``hidden``
    folder are left out before the page is cut."""
    raw = result.get("sessions") if isinstance(result, dict) else None
    rows = [_native_cwd(entry) for entry in raw if isinstance(entry, dict)] if isinstance(raw, list) else []
    if hidden:
        rows = [entry for entry in rows if not _in_hidden_folder(entry, hidden)]
    if cwd:
        wanted = os.path.realpath(cwd)
        real: dict[str, str] = {}

        def same(row_cwd: Any) -> bool:
            if not isinstance(row_cwd, str):
                return False
            if row_cwd not in real:
                real[row_cwd] = os.path.realpath(row_cwd)
            return row_cwd == cwd or real[row_cwd] == wanted

        rows = [entry for entry in rows if same(entry.get("cwd"))]
    rows.sort(
        key=lambda entry: entry.get("updatedAt") if isinstance(entry.get("updatedAt"), str) else "",
        reverse=True,
    )
    page = _normalize_page({**(result if isinstance(result, dict) else {}), "sessions": rows})
    if presence is not None:
        for row in page["sessions"]:
            row["open_elsewhere"] = bool(presence.open_elsewhere(row["session_id"]))
    return page


def _normalize_page(result: Any, hidden: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Rows of a ``hidden`` folder are left out before the page is cut, so
    they do not take the places of the user's sessions."""
    sessions: list[dict[str, Any]] = []
    raw = result.get("sessions") if isinstance(result, dict) else None
    if isinstance(raw, list):
        raw = [_native_cwd(e) for e in raw]
        if hidden:
            raw = [e for e in raw if not _in_hidden_folder(e, hidden)]
        for entry in raw[:PAGE_MAX]:
            if not isinstance(entry, dict):
                continue
            sid = entry.get("sessionId")
            cwd = entry.get("cwd")
            if not isinstance(sid, str) or not sid or not isinstance(cwd, str):
                continue
            title = entry.get("title")
            updated = entry.get("updatedAt")
            sessions.append(
                {
                    "session_id": sid,
                    "cwd": cwd,
                    "title": " ".join(title.split())[:TITLE_MAX] if isinstance(title, str) else None,
                    "updated_at": updated if isinstance(updated, str) else None,
                    "open_session_id": None,
                    "open_elsewhere": False,
                }
            )
    next_cursor = result.get("nextCursor") if isinstance(result, dict) else None
    return {
        "sessions": sessions,
        "next_cursor": next_cursor if isinstance(next_cursor, str) and next_cursor else None,
    }
