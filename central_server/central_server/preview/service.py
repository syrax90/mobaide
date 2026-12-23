"""Dev-server previews, relay side: grants, launch codes, access and limits.

State lives in memory on the one relay process: the preview socket of each
agent, the last ``grants`` list each agent announced, launch codes, and a
short cache of the account checks. The cookie is signed, so a relay restart
loses only launch codes and open streams; agents announce their grants again.
No preview path, query, header or body is logged here: only agent IDs, grant
IDs, counters and error codes.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from ..auth.rate_limit import ResendRateLimiter
from .cookie import PreviewPass, mint_pass, preview_cookie_name, read_pass, signing_key
from .frames import MAX_STREAMS_PER_GRANT, RESET_GRANT_CLOSED, header_bytes
from .memory import PreviewMemory
from .socket import WS_CLOSE_POLICY, WS_CLOSE_REPLACED, WS_CLOSE_STRICT, WS_CLOSE_TUNNEL_GONE
from .streams import (
    FAIL_ACCESS_REVOKED,
    FAIL_BUDGET,
    FAIL_BUSY,
    Grant,
    RelayStream,
    StreamFailed,
)
from .usage import UsageMeter

if TYPE_CHECKING:
    from ..auth.models import MobileTokenPayload
    from ..config import CentralServerConfig
    from ..db.database import Database
    from ..relay.routing import RoutingTable
    from .memory import Account
    from .socket import AgentPreviewSocket

logger = logging.getLogger(__name__)

LABEL_RE = re.compile(r"[a-z2-7]{26}")
_GRANT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
# The agent keeps no more; a longer list is cut here.
MAX_GRANTS_PER_AGENT = 8
LAUNCH_CODE_SECONDS = 60
LAUNCH_GRANT_WAIT_SECONDS = 5.0
LAUNCHES_PER_MINUTE = 10
MAX_LAUNCH_CODES = 10_000
MAX_LAUNCH_PATH = 2048
ACCESS_CACHE_SECONDS = 30.0
# A re-check of an open stream takes a result at most this old, so the open
# streams of one browser share one lookup.
ACCESS_FRESH_SECONDS = 5.0
MAX_ACCESS_CACHE = 10_000
STREAM_SLOT_WAIT_SECONDS = 30.0
# Requests of one account that wait for their stream: their header bytes, with
# an overhead for each. No browser has this many requests open at once.
MAX_WAITING_BYTES_PER_ACCOUNT = 8 * 1024 * 1024
_WAITING_OVERHEAD = 4096
# The first body bytes of an upload, which the relay and uvicorn hold meanwhile.
# They can be about 512 KiB; this counts less, so that the 100 uploads of one
# HTTP/2 connection fit.
_WAITING_BODY = 64 * 1024
FLUSH_INTERVAL_SECONDS = 60.0



class PreviewError(Exception):
    """A refusal of the launch route: ``{"detail": {"code", "message"}}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message

    def detail(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class AccessDenied(Exception):
    """The request may not reach the agent. ``offline``: try again later;
    ``budget``: try again tomorrow; ``closed``: the preview must be opened
    again from the app."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class LaunchCode:
    user_id: str
    device_id: str
    agent_id: str
    grant_id: str
    label: str
    port: int
    computer_name: str
    path: str | None
    token_iat: int
    expires_at: float


@dataclass(frozen=True)
class Access:
    grant: Grant
    socket: "AgentPreviewSocket"


class _Slots:
    def __init__(self, size: int) -> None:
        self.semaphore = asyncio.Semaphore(size)
        self.in_use = 0


def valid_launch_path(path: object) -> bool:
    """An origin-form path: one leading slash, printable ASCII, no space,
    fragment or backslash (a browser reads ``/\\`` as ``//``, another host)."""
    return (
        isinstance(path, str)
        and 0 < len(path) <= MAX_LAUNCH_PATH
        and path.startswith("/")
        and not path.startswith("//")
        and path.isascii()
        and path.isprintable()
        and " " not in path
        and "#" not in path
        and "\\" not in path
    )


def _code_key(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


class PreviewService:
    def __init__(
        self, db: "Database", routing: "RoutingTable", config: "CentralServerConfig"
    ) -> None:
        self._db = db
        self._routing = routing
        self.enabled = config.preview_on
        self.domain = config.preview_domain or ""
        self.secure = not config.preview_insecure_http
        self.scheme = "https" if self.secure else "http"
        self.cookie_name = preview_cookie_name(config)
        self._key = signing_key(config.jwt_secret_key)
        self._label_key = hmac.new(
            config.jwt_secret_key.encode("utf-8"), b"mobaide-preview-label-v1", hashlib.sha256
        ).digest()
        self._blocked = frozenset(config.preview_blocked_emails)
        self._user_daily_bytes = config.preview_user_daily_bytes
        self._new_account_daily_bytes = config.preview_new_account_daily_bytes
        self._new_account_days = config.preview_new_account_days
        self.usage = UsageMeter(
            db,
            user_daily_bytes=config.preview_user_daily_bytes,
            global_daily_bytes=config.preview_global_daily_bytes,
        )
        self.memory = PreviewMemory(
            account_mark=config.preview_held_bytes_per_account,
            total_mark=config.preview_held_bytes_total,
            upgrades_per_account=config.preview_upgrades_per_account,
        )
        self._sockets: dict[str, AgentPreviewSocket] = {}
        self._grants: dict[str, dict[str, Grant]] = {}
        self._labels: dict[str, Grant] = {}
        self._changed: dict[str, asyncio.Event] = {}
        self._codes: dict[str, LaunchCode] = {}
        self._launch_limiter = ResendRateLimiter(
            cooldown_seconds=0, hourly_cap=LAUNCHES_PER_MINUTE, window_seconds=60
        )
        self._account_cache: dict[tuple[str, str, str, int], tuple[float, bool]] = {}
        self._slots: dict[tuple[str, str], _Slots] = {}
        self._counters: Counter[str] = Counter()
        self._flush_task: asyncio.Task[None] | None = None

    @classmethod
    def from_config(
        cls, db: "Database", routing: "RoutingTable", config: "CentralServerConfig"
    ) -> "PreviewService":
        service = cls(db, routing, config)
        if service.enabled:
            logger.info("preview.enabled")
            if not service.secure:
                logger.warning(
                    "preview.insecure_http PREVIEW_INSECURE_HTTP=true: preview pages "
                    "use plain HTTP and a cookie without Secure. Local development only."
                )
        elif config.preview_enabled:
            logger.warning("preview.misconfigured missing=PREVIEW_DOMAIN")
        return service

    def origin(self, label: str) -> str:
        return f"{self.scheme}://{label}.{self.domain}"


    def attach_socket(self, socket: "AgentPreviewSocket") -> None:
        old = self._sockets.get(socket.agent_id)
        self._sockets[socket.agent_id] = socket
        if old is not None and old is not socket:
            old.close(WS_CLOSE_REPLACED, "replaced")
        self._notify(socket.agent_id)

    def detach_socket(self, socket: "AgentPreviewSocket") -> None:
        """The socket ended. A newer socket of the agent stays. The grants
        stay too: the agent announces them again when it dials back."""
        if self._sockets.get(socket.agent_id) is socket:
            del self._sockets[socket.agent_id]
            self._notify(socket.agent_id)

    def on_tunnel_registered(
        self, agent_id: str, conn_id: str, *, preview: bool, strict: bool
    ) -> None:
        """A new tunnel of the agent: a preview socket of an older tunnel
        closes, and the agent dials again after the new ``auth_ok``."""
        socket = self._sockets.get(agent_id)
        if socket is not None and socket.tunnel_conn_id != conn_id:
            self._sockets.pop(agent_id, None)
            socket.close(WS_CLOSE_TUNNEL_GONE, "tunnel_replaced")
        if strict or not preview:
            self._drop_grants(agent_id)
        self._notify(agent_id)

    def on_tunnel_closed(self, agent_id: str, conn_id: str) -> None:
        socket = self._sockets.get(agent_id)
        if socket is not None and socket.tunnel_conn_id == conn_id:
            self._sockets.pop(agent_id, None)
            socket.close(WS_CLOSE_TUNNEL_GONE, "tunnel_closed")
        if self._routing.get_agent(agent_id) is None:
            self._drop_grants(agent_id)
        self._notify(agent_id)

    def on_strict(self, agent_id: str) -> None:
        """Strict mode refuses plaintext paths: previews end at once."""
        socket = self._sockets.pop(agent_id, None)
        if socket is not None:
            socket.close(WS_CLOSE_STRICT, "strict_mode")
        self._drop_grants(agent_id)
        self._notify(agent_id)

    def on_block_changed(self, user_id: str, *, blocked: bool) -> None:
        """An admin blocked the account or lifted the block: it holds at once
        for the next request, and a blocked account loses its preview sockets."""
        self._account_cache = {k: v for k, v in self._account_cache.items() if k[0] != user_id}
        if not blocked:
            return
        for socket in list(self._sockets.values()):
            if socket.owner_user_id == user_id:
                socket.close(WS_CLOSE_POLICY, "account_blocked", failure=FAIL_ACCESS_REVOKED)


    def set_grants(self, socket: "AgentPreviewSocket", raw: object) -> None:
        """Replace the agent's grant list with the one it announced."""
        agent_id = socket.agent_id
        if self._sockets.get(agent_id) is not socket or not isinstance(raw, list):
            return
        new: dict[str, Grant] = {}
        for item in raw[:MAX_GRANTS_PER_AGENT]:
            if not isinstance(item, dict):
                continue
            grant_id = item.get("grant_id")
            label = item.get("label")
            port = item.get("port")
            if (
                not isinstance(grant_id, str)
                or not _GRANT_ID_RE.fullmatch(grant_id)
                or not isinstance(label, str)
                or not LABEL_RE.fullmatch(label)
                or not isinstance(port, int)
                or isinstance(port, bool)
                or not 1 <= port <= 65535
            ):
                continue
            new[grant_id] = Grant(agent_id, grant_id, self.host_label(agent_id, label), port)
        old = self._grants.get(agent_id, {})
        for grant in old.values():
            if self._labels.get(grant.label) == grant:
                del self._labels[grant.label]
        self._grants[agent_id] = new
        for grant in new.values():
            self._labels[grant.label] = grant
        gone = {g.grant_id for g in old.values() if new.get(g.grant_id) != g}
        if gone:
            for stream in socket.streams_of(gone):
                stream.fail(RESET_GRANT_CLOSED, notify_agent=False)
            self._prune_slots()
        self._notify(agent_id)

    def host_label(self, agent_id: str, label: str) -> str:
        """The host label of a grant's origin. It depends on the agent, so no
        agent can take the origin of another agent's preview, even one that
        closed: that origin may still hold the other user's storage."""
        digest = hmac.new(
            self._label_key, f"{agent_id}\0{label}".encode("utf-8"), hashlib.sha256
        ).digest()
        return base64.b32encode(digest)[:26].decode("ascii").lower()

    def _drop_grants(self, agent_id: str) -> None:
        for grant in self._grants.pop(agent_id, {}).values():
            if self._labels.get(grant.label) == grant:
                del self._labels[grant.label]
        self._prune_slots()

    def grant_for_label(self, label: str) -> Grant | None:
        return self._labels.get(label)

    def _notify(self, agent_id: str) -> None:
        event = self._changed.pop(agent_id, None)
        if event is not None:
            event.set()

    async def _wait_for_grant(self, agent_id: str, grant_id: str, timeout: float) -> Grant | None:
        """The grant once the agent announced it on a live preview socket."""
        deadline = time.monotonic() + timeout
        while True:
            grant = self._grants.get(agent_id, {}).get(grant_id)
            socket = self._sockets.get(agent_id)
            if grant is not None and socket is not None and not socket.closing:
                return grant
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            event = self._changed.setdefault(agent_id, asyncio.Event())
            try:
                await asyncio.wait_for(event.wait(), remaining)
            except TimeoutError:
                return None


    async def launch(
        self,
        payload: "MobileTokenPayload",
        agent_id: str,
        grant_id: str,
        path: str | None,
    ) -> str:
        """A one-time launch URL for the owner's device."""
        if not self.enabled:
            raise PreviewError(403, "preview_disabled", "Previews are not available.")
        if path is not None and not valid_launch_path(path):
            raise PreviewError(422, "invalid_path", "The path must start with one '/'.")
        if payload.agent_id != agent_id:
            raise PreviewError(403, "forbidden", "This token is not valid for this agent.")
        if not await self._db.is_agent_owner(agent_id, payload.user_id):
            raise PreviewError(403, "forbidden", "This agent is not yours.")
        if not await self._account_allowed(payload.user_id):
            raise PreviewError(
                403, "preview_disabled", "Previews are not available for this account."
            )
        self._check_tunnel(agent_id)
        if await self.usage.check(payload.user_id):
            self._counters["budget_refusals"] += 1
            raise PreviewError(429, "budget_exceeded", "Today's preview limit is used up.")
        grant = await self._wait_for_grant(agent_id, grant_id, LAUNCH_GRANT_WAIT_SECONDS)
        if grant is None:
            self._check_tunnel(agent_id)
            socket = self._sockets.get(agent_id)
            if socket is None or socket.closing:
                # After a used-up budget or a block the agent can take a minute to
                # dial again, and until then it cannot announce a new grant.
                raise PreviewError(
                    409,
                    "preview_connecting",
                    "The computer is still connecting its preview. Try again in a moment.",
                )
            raise PreviewError(404, "grant_not_found", "This preview is not open.")
        if await self._launch_limiter.try_acquire(payload.user_id) is not None:
            raise PreviewError(
                429, "rate_limited", "Too many previews opened in a minute. Try again shortly."
            )
        agent = await self._db.get_agent(agent_id)
        code = secrets.token_urlsafe(32)
        self._purge_codes()
        self._codes[_code_key(code)] = LaunchCode(
            user_id=payload.user_id,
            device_id=payload.sub,
            agent_id=agent_id,
            grant_id=grant.grant_id,
            label=grant.label,
            port=grant.port,
            computer_name=str(agent["name"]) if agent else "",
            path=path,
            token_iat=payload.iat,
            expires_at=time.monotonic() + LAUNCH_CODE_SECONDS,
        )
        return f"{self.origin(grant.label)}/__mobaide/launch?code={code}"

    def _check_tunnel(self, agent_id: str) -> None:
        conn = self._routing.get_agent(agent_id)
        if conn is None:
            raise PreviewError(409, "agent_offline", "The computer is offline.")
        if conn.strict_mode:
            raise PreviewError(
                403, "strict_mode", "Previews are off while the computer is in strict mode."
            )

    def _purge_codes(self) -> None:
        now = time.monotonic()
        for key in [k for k, c in self._codes.items() if c.expires_at <= now]:
            del self._codes[key]
        while len(self._codes) >= MAX_LAUNCH_CODES:
            del self._codes[next(iter(self._codes))]

    def peek_code(self, code: str, label: str) -> LaunchCode | None:
        """The live code for this label, without spending it."""
        launch = self._codes.get(_code_key(code))
        if launch is None or launch.label != label:
            return None
        if launch.expires_at <= time.monotonic():
            del self._codes[_code_key(code)]
            return None
        return launch

    def take_code(self, code: str, label: str) -> LaunchCode | None:
        """Spend the code: it works once."""
        launch = self.peek_code(code, label)
        if launch is not None:
            del self._codes[_code_key(code)]
        return launch

    def mint_cookie(self, launch: LaunchCode) -> str:
        return mint_pass(
            self._key,
            PreviewPass(
                launch.user_id,
                launch.device_id,
                launch.agent_id,
                launch.grant_id,
                launch.label,
                launch.token_iat,
            ),
        )

    def read_cookie(self, value: str | None) -> PreviewPass | None:
        return read_pass(self._key, value)


    async def _account_allowed(self, user_id: str) -> bool:
        """Whether the account exists and is not blocked. Also brings its daily
        limit up to date, for the usage check that follows."""
        user = await self._db.get_user_by_id(user_id)
        if user is None:
            return False
        self.usage.set_limit(user_id, self._daily_limit(user))
        email = str(user["email"] or "").strip().lower()
        return user["preview_blocked_at"] is None and email not in self._blocked

    def _daily_limit(self, user: dict[str, Any]) -> int:
        """The daily bytes of the account; 0 means no limit. A new account never
        gets more than an old one."""
        if not self._new_account_days or not self._new_account_daily_bytes:
            return self._user_daily_bytes
        new_since = datetime.now(timezone.utc) - timedelta(days=self._new_account_days)
        if user["email_verified"] and user["created_at"] <= new_since.isoformat():
            return self._user_daily_bytes
        if not self._user_daily_bytes:
            return self._new_account_daily_bytes
        return min(self._new_account_daily_bytes, self._user_daily_bytes)

    async def owner_refusal(self, user_id: str) -> str | None:
        """Why an agent of this account gets no preview socket now, or None."""
        # Loads the counts. Nothing waits after the account check, so a block
        # finds the socket of an agent that dials at the same time.
        await self.usage.check(user_id)
        if not await self._account_allowed(user_id):
            return "account_blocked"
        return "budget_exceeded" if self.usage.over(user_id) else None

    async def _account_ok(self, preview_pass: PreviewPass, *, fresh: bool = False) -> bool:
        """Owner, device and account checks, cached for up to 30 s; with
        ``fresh``, for up to 5 s."""
        key = (
            preview_pass.user_id,
            preview_pass.device_id,
            preview_pass.agent_id,
            preview_pass.token_iat,
        )
        now = time.monotonic()
        cached = self._account_cache.get(key)
        if cached is not None and cached[0] > now:
            stored_at = cached[0] - ACCESS_CACHE_SECONDS
            if not fresh or now - stored_at <= ACCESS_FRESH_SECONDS:
                return cached[1]
        ok = await self._db.is_agent_owner(preview_pass.agent_id, preview_pass.user_id)
        if ok:
            valid_after = await self._db.device_tokens_valid_after(preview_pass.device_id)
            ok = valid_after is None or preview_pass.token_iat > valid_after
        if ok:
            ok = await self._account_allowed(preview_pass.user_id)
        if len(self._account_cache) >= MAX_ACCESS_CACHE:
            self._account_cache = {
                k: v for k, v in self._account_cache.items() if v[0] > now
            }
            while len(self._account_cache) >= MAX_ACCESS_CACHE:
                del self._account_cache[next(iter(self._account_cache))]
        self._account_cache[key] = (now + ACCESS_CACHE_SECONDS, ok)
        return ok

    async def check_access(
        self, preview_pass: PreviewPass, label: str, *, fresh: bool = False
    ) -> Access:
        if preview_pass.label != label:
            raise AccessDenied("closed")
        if not await self._account_ok(preview_pass, fresh=fresh):
            raise AccessDenied("closed")
        # Before the socket: a used-up budget closes it.
        if await self.usage.check(preview_pass.user_id):
            raise AccessDenied("budget")
        conn = self._routing.get_agent(preview_pass.agent_id)
        if conn is None:
            raise AccessDenied("offline")
        if conn.strict_mode:
            raise AccessDenied("closed")
        grant = self._labels.get(label)
        if (
            grant is None
            or grant.agent_id != preview_pass.agent_id
            or grant.grant_id != preview_pass.grant_id
        ):
            raise AccessDenied("closed")
        socket = self._sockets.get(preview_pass.agent_id)
        if socket is None or socket.closing:
            raise AccessDenied("offline")
        return Access(grant, socket)


    async def open_stream(
        self,
        access: Access,
        account: "Account",
        request: dict[str, Any],
        *,
        has_body: bool = False,
    ) -> RelayStream:
        """Open a stream in one of the grant's 32 slots, which the caller gives
        back with ``release_slot``; an upgrade also takes one of the account's
        places (``Account.give_upgrade``). Waits up to 30 s for both and for
        room in the queue to the agent, then raises StreamFailed."""
        size = header_bytes(request["headers"]) + _WAITING_OVERHEAD
        if has_body:
            size += _WAITING_BODY
        if account.waiting + size > MAX_WAITING_BYTES_PER_ACCOUNT:
            raise StreamFailed(FAIL_BUSY)
        account.waiting += size
        try:
            async with asyncio.timeout(STREAM_SLOT_WAIT_SECONDS):
                # The place first: a WebSocket that waits for one must not take
                # a slot from the pages.
                if not request["upgrade"]:
                    return await self._open_in_slot(access, account, request)
                await account.take_upgrade()
                try:
                    return await self._open_in_slot(access, account, request)
                except BaseException:
                    account.give_upgrade()
                    raise
        except TimeoutError:
            raise StreamFailed(FAIL_BUSY) from None
        finally:
            account.waiting -= size

    async def _open_in_slot(
        self, access: Access, account: "Account", request: dict[str, Any]
    ) -> RelayStream:
        await self._acquire_slot(access.grant)
        try:
            return await access.socket.open_stream(access.grant, account, request)
        except BaseException:
            self.release_slot(access.grant)
            raise

    async def _acquire_slot(self, grant: Grant) -> None:
        key = (grant.agent_id, grant.grant_id)
        slots = self._slots.get(key)
        if slots is None:
            slots = self._slots[key] = _Slots(MAX_STREAMS_PER_GRANT)
        slots.in_use += 1
        try:
            await slots.semaphore.acquire()
        except BaseException:
            slots.in_use -= 1
            raise

    def release_slot(self, grant: Grant) -> None:
        slots = self._slots.get((grant.agent_id, grant.grant_id))
        if slots is None:
            return
        slots.in_use -= 1
        slots.semaphore.release()
        if slots.in_use <= 0 and self._labels.get(grant.label) != grant:
            self._slots.pop((grant.agent_id, grant.grant_id), None)

    def _prune_slots(self) -> None:
        live = {(g.agent_id, g.grant_id) for g in self._labels.values()}
        for key in [k for k, s in self._slots.items() if s.in_use <= 0 and k not in live]:
            del self._slots[key]


    def note_stream_opened(self) -> None:
        self._counters["streams_opened"] += 1

    def note_reset(self, code: str) -> None:
        self._counters["stream_resets"] += 1
        if code == FAIL_BUDGET:
            self.note_budget_refusal()

    def note_budget_refusal(self) -> None:
        self._counters["budget_refusals"] += 1

    def note_header_refusal(self) -> None:
        self._counters["header_refusals"] += 1

    def note_socket_stalled(self) -> None:
        self._counters["sockets_stalled"] += 1

    def note_violation(self) -> None:
        self._counters["violations"] += 1

    def note_sent(self, user_id: str, size: int) -> None:
        """A message to an agent of the account, *in* to the computer."""
        self._counters["bytes_in"] += size
        self.usage.add(user_id, size)

    def note_received(self, user_id: str, size: int) -> None:
        """A message from an agent of the account: its bytes go *out* of the
        computer, and as a frame it comes *in* to the relay."""
        self._counters["bytes_out"] += size
        self._counters["frames_in"] += 1
        self.usage.add(user_id, size)

    def sample(self) -> dict[str, int]:
        """The preview fields of the ``monitoring.sample`` line."""
        return {
            "preview_bytes_in": self._counters["bytes_in"],
            "preview_bytes_out": self._counters["bytes_out"],
            "preview_frames_in": self._counters["frames_in"],
            "preview_streams_opened": self._counters["streams_opened"],
            "preview_stream_resets": self._counters["stream_resets"],
            "preview_budget_refusals": self._counters["budget_refusals"],
            "preview_header_refusals": self._counters["header_refusals"],
            "preview_sockets_stalled": self._counters["sockets_stalled"],
            "preview_violations": self._counters["violations"],
            "preview_sockets": len(self._sockets),
            "preview_streams": sum(s.stream_count for s in self._sockets.values()),
            "preview_upgrades": self.memory.upgraded,
            "preview_upgrade_waits": self.memory.upgrade_waits,
            "preview_held_bytes": self.memory.held,
            "preview_held_bytes_peak": self.memory.held_peak,
            "preview_held_bytes_account_peak": self.memory.account_peak,
            "preview_account_waits": self.memory.account_waits,
            "preview_relay_full_resets": self.memory.relay_full_resets,
        }


    def start(self) -> None:
        if self._flush_task is None:
            self._flush_task = asyncio.create_task(self._flush_loop(), name="preview-usage-flush")

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_SECONDS)
            try:
                await self.usage.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("preview.usage_flush_failed error=%s", type(exc).__name__)

    async def aclose(self) -> None:
        if self._flush_task is not None:
            self._flush_task.cancel()
            await asyncio.gather(self._flush_task, return_exceptions=True)
            self._flush_task = None
        self.memory.close()
        for socket in list(self._sockets.values()):
            socket.close(1001, "shutdown")
        self._sockets.clear()
        try:
            await self.usage.flush()
        except Exception as exc:
            logger.error("preview.usage_flush_failed error=%s", type(exc).__name__)


__all__ = [
    "Access",
    "AccessDenied",
    "LaunchCode",
    "PreviewError",
    "PreviewService",
    "StreamFailed",
    "valid_launch_path",
]
