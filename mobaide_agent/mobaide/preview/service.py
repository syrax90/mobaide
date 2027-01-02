"""Preview grants: the user's explicit permission to preview one loopback port.

Grants live in memory, so an agent restart closes them. A grant exists only
while previews are on: strict mode without the user's consent, the switch
turned off, or a relay without previews closes every grant. So does a device
that leaves the device list, and the user who starts to refuse browsers. See
PROTOCOL.md, "Dev-server preview".
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .candidates import MIN_PORT, listening_ports, loopback_address
from .models import (
    PREVIEWS_EVENT,
    PreviewCandidate,
    PreviewGrant,
    PreviewsChangedPayload,
    PreviewsOffReason,
    PreviewsResponse,
)

logger = logging.getLogger(__name__)

MAX_PORT = 65535
MAX_GRANTS = 8
GRANT_IDLE_SECONDS = 2 * 3600
GRANT_MAX_SECONDS = 24 * 3600
SWEEP_SECONDS = 2.0
LISTENER_TIMEOUT = 1.0
CANDIDATE_CACHE_SECONDS = 2.0
# Current Node.js often listens on ::1 only. A grant keeps the address that
# answered, and the proxy never connects to any other.
LOOPBACK_ADDRESSES = ("127.0.0.1", "::1")
# Stands for all browsers among the openers of a grant. Not a device key.
BROWSERS = "browsers"

_OFF_ERRORS: dict[str, tuple[int, str]] = {
    "strict_mode": (
        403,
        "Previews are off while this computer accepts only encrypted devices (strict mode).",
    ),
    "previews_off": (403, "Previews are turned off on this computer."),
    "relay_unsupported": (409, "The Mobaide server does not offer previews yet."),
}


class PreviewError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message

    def detail(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def secure_channel_required() -> PreviewError:
    return PreviewError(
        403,
        "secure_channel_required",
        "Change previews from a device that is enrolled with this computer.",
    )


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_label() -> str:
    """128 random bits as 26 lowercase base32 characters: the host label of
    the preview origin. Only the relay gets it; it is not a credential."""
    return base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=").lower()


@dataclass
class Grant:
    id: str
    label: str
    port: int
    address: str
    session_id: str | None
    created_at: float
    created_mono: float
    last_used_at: float | None
    last_used_mono: float
    # Who could open this grant until now: see ``PreviewService._openers``.
    openers: frozenset[str]

    def expires_mono(self) -> float:
        return min(self.last_used_mono + GRANT_IDLE_SECONDS, self.created_mono + GRANT_MAX_SECONDS)

    def public(self) -> PreviewGrant:
        last = self.last_used_at if self.last_used_at is not None else self.created_at
        return PreviewGrant(
            id=self.id,
            port=self.port,
            session_id=self.session_id,
            created_at=_iso(self.created_at),
            last_used_at=_iso(self.last_used_at) if self.last_used_at is not None else None,
            expires_at=_iso(min(last + GRANT_IDLE_SECONDS, self.created_at + GRANT_MAX_SECONDS)),
        )


class PreviewService:
    def __init__(
        self,
        *,
        agent_port: int,
        allowed: Callable[[bool], bool] = lambda strict: not strict,
        strict_mode: Callable[[], bool] = lambda: False,
        enrolled_devices: Callable[[], Collection[str]] = frozenset,
        browsers_refused: Callable[[], bool] = lambda: False,
        session_pid: Callable[[str], Awaitable[int | None]] | None = None,
        publish: Callable[[str, dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._agent_port = agent_port
        self._allowed = allowed
        self._strict_mode = strict_mode
        self._enrolled_devices = enrolled_devices
        self._browsers_refused = browsers_refused
        self._session_pid = session_pid
        self._publish = publish
        self._clock = clock
        self._wall = wall
        self._relay_supported = False
        self._relay_supports_strict = False
        self._grants: dict[str, Grant] = {}
        self._listeners: list[Callable[[], None]] = []
        self._create_lock = asyncio.Lock()
        self._sweeper: asyncio.Task[None] | None = None
        self._candidates: dict[str, tuple[float, list[PreviewCandidate]]] = {}
        self._announced_reason: PreviewsOffReason | None = self.reason()

    @property
    def strict(self) -> bool:
        """The mode now. One that cannot be read counts as strict."""
        try:
            return bool(self._strict_mode())
        except Exception:
            logger.exception("preview.mode_read_failed — treating as strict")
            return True

    @property
    def allowed(self) -> bool:
        """The stored choice that applies in the mode of now."""
        return self._allowed(self.strict)

    def reason(self) -> PreviewsOffReason | None:
        """Why previews are off now, or None while they are on."""
        strict = self.strict
        if not self._allowed(strict):
            return "strict_mode" if strict else "previews_off"
        if not self._relay_supported:
            return "relay_unsupported"
        if strict and not self._relay_supports_strict:
            # This relay refuses the preview socket of a strict agent.
            return "strict_mode"
        return None

    def require_change_path(self, *, secure: bool) -> None:
        """With an enrolled device, grants and the switch change only on the
        secure request channel or the local API: the relay cannot open a port
        by itself. A plaintext relay request carries no device identity, so
        the rule is for the whole agent."""
        if secure:
            return
        devices = self._device_keys()
        if devices is None or devices:
            raise secure_channel_required()

    def _device_keys(self) -> frozenset[str] | None:
        """The keys of the enrolled devices. None: the list cannot be read."""
        try:
            return frozenset(self._enrolled_devices())
        except Exception:
            logger.exception("preview.device_list_read_failed")
            return None

    def _openers(self) -> frozenset[str] | None:
        """Who can open a grant now: the enrolled devices, and ``BROWSERS``
        while the computer accepts browsers. None: the list cannot be read."""
        devices = self._device_keys()
        if devices is None or self._browsers_refused():
            return devices
        return devices | {BROWSERS}

    def _access_lost(self) -> str | None:
        """Why someone who could open a grant may not use this computer now, or
        None. A device list that cannot be read counts as one without them."""
        openers = self._openers()
        if openers is None:
            return "device_removed"
        lost = frozenset().union(*(g.openers for g in self._grants.values())) - openers
        if lost:
            return "browsers_refused" if lost == {BROWSERS} else "device_removed"
        # Who came later can open the older grants too.
        for grant in self._grants.values():
            grant.openers = openers
        return None

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` after each change of the grants or of ``reason()``."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def has_grants(self) -> bool:
        return bool(self._grants)

    def grant(self, grant_id: object) -> Grant | None:
        return self._grants.get(grant_id) if isinstance(grant_id, str) else None

    def relay_grants(self) -> list[dict[str, Any]]:
        """The ``grants`` list of the preview socket."""
        return [
            {"grant_id": grant.id, "label": grant.label, "port": grant.port}
            for grant in self._grants.values()
        ]

    def touch(self, grant_id: str) -> None:
        grant = self._grants.get(grant_id)
        if grant is not None:
            grant.last_used_mono = self._clock()
            grant.last_used_at = self._wall()

    def public_grants(self) -> list[PreviewGrant]:
        return [grant.public() for grant in self._grants.values()]

    def event_payload(self) -> dict[str, Any]:
        reason = self._announced_reason
        return PreviewsChangedPayload(
            enabled=reason is None, reason=reason, grants=self.public_grants()
        ).model_dump(mode="json")

    def snapshot(self) -> dict[str, Any]:
        """The event payload for a client that just connected to the events
        stream, with the mode read now."""
        self.settle()
        return self.event_payload()

    def set_relay_supported(self, supported: bool, *, strict: bool = False) -> None:
        """From each ``auth_ok`` of the tunnel: does the relay offer previews,
        and does it offer them for a strict agent too."""
        self._relay_supported = supported
        self._relay_supports_strict = strict
        self.settle()

    def settle(self) -> PreviewsOffReason | None:
        """Close every grant while previews are off or after a device or the
        browsers lost access, announce a change, and return ``reason()``. Called
        on each change of the mode or of the stored choice, by the sweeper, and
        before answers."""
        reason = self.reason()
        # Every grant, not only those the device opened: the relay makes the
        # launch links, so the agent never learns which device uses a grant.
        closed = (reason or self._access_lost()) if self._grants else None
        if closed:
            self._grants.clear()
            logger.info("preview.grants_closed reason=%s", closed)
        if closed or reason != self._announced_reason:
            self._announced_reason = reason
            self._changed()
        return reason

    def _raise_if_off(self) -> None:
        reason = self.settle()
        if reason is not None:
            status, message = _OFF_ERRORS[reason]
            raise PreviewError(status, reason, message)

    async def status(self, session_id: str | None) -> PreviewsResponse:
        reason = self.settle()
        candidates = (
            await self._candidates_for(session_id) if reason is None and session_id else []
        )
        return PreviewsResponse(
            enabled=reason is None,
            reason=reason,
            grants=self.public_grants(),
            candidates=candidates,
        )

    async def create(self, port: int, session_id: str | None) -> tuple[PreviewGrant, bool]:
        """Open a grant for ``port``. Returns the grant and whether it is new: an
        open grant for the same port is returned as it is, unless the dev server
        is now at the other loopback address. Then a new grant replaces it."""
        self._raise_if_off()
        if not MIN_PORT <= port <= MAX_PORT:
            raise PreviewError(
                422, "port_out_of_range", f"Choose a port from {MIN_PORT} to {MAX_PORT}."
            )
        if port == self._agent_port:
            raise PreviewError(409, "port_is_agent", "This port is the Mobaide agent itself.")
        async with self._create_lock:
            # Before the checks: a device that loses access while they run must
            # not keep the grant that it asked for.
            openers = self._openers() or frozenset()
            current = next((g for g in self._grants.values() if g.port == port), None)
            # Another program can hold the port on the other address: on Windows,
            # WSL forwards the ports of its own dev servers to 127.0.0.1.
            first = await self._session_address(session_id, port)
            if first is None and current is not None:
                first = current.address
            address = await self._find_listener(port, first)
            # The mode can change, and the grant can close, while the checks run.
            self._raise_if_off()
            if current is not None and current.id not in self._grants:
                current = None
            if current is not None and address in (None, current.address):
                return current.public(), False
            if current is None and len(self._grants) >= MAX_GRANTS:
                raise PreviewError(
                    409,
                    "too_many_grants",
                    f"At most {MAX_GRANTS} previews can be open on one computer. Close one first.",
                )
            if address is None:
                raise PreviewError(
                    409, "no_listener", f"Nothing listens on port {port} on this computer."
                )
            mono, wall = self._clock(), self._wall()
            grant = Grant(
                id=secrets.token_urlsafe(16),
                label=_new_label(),
                port=port,
                address=address,
                session_id=session_id,
                created_at=wall,
                created_mono=mono,
                last_used_at=None,
                last_used_mono=mono,
                openers=openers,
            )
            if current is not None:
                del self._grants[current.id]
                logger.info("preview.grant_replaced grant_id=%s", current.id)
            self._grants[grant.id] = grant
        logger.info("preview.grant_opened grant_id=%s port=%d", grant.id, port)
        self._start_sweeper()
        self._changed()
        return grant.public(), True

    async def delete(self, grant_id: str) -> None:
        if self._grants.pop(grant_id, None) is None:
            raise PreviewError(404, "grant_not_found", "This preview is already closed.")
        logger.info("preview.grant_closed grant_id=%s", grant_id)
        self._changed()

    def sweep(self) -> None:
        """Close grants past their expiry, or all of them while previews are off."""
        if self.settle() is not None:
            return
        now = self._clock()
        expired = [grant.id for grant in self._grants.values() if now >= grant.expires_mono()]
        for grant_id in expired:
            del self._grants[grant_id]
            logger.info("preview.grant_expired grant_id=%s", grant_id)
        if expired:
            self._changed()

    async def shutdown(self) -> None:
        sweeper, self._sweeper = self._sweeper, None
        if sweeper is not None:
            sweeper.cancel()
            await asyncio.wait({sweeper})
        self._grants.clear()

    def _start_sweeper(self) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep_loop(), name="preview-grant-sweeper")

    async def _sweep_loop(self) -> None:
        while self._grants:
            await asyncio.sleep(SWEEP_SECONDS)
            self.sweep()

    async def _find_listener(self, port: int, first: str | None) -> str | None:
        """The loopback address that answers on ``port``; ``first`` is tried first."""
        for address in sorted(LOOPBACK_ADDRESSES, key=lambda address: address != first):
            try:
                _, writer = await asyncio.wait_for(
                    asyncio.open_connection(address, port), LISTENER_TIMEOUT
                )
            except (OSError, asyncio.TimeoutError):
                continue
            writer.close()
            with contextlib.suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), LISTENER_TIMEOUT)
            return address
        return None

    async def _session_address(self, session_id: str | None, port: int) -> str | None:
        if session_id is None or self._session_pid is None:
            return None
        try:
            pid = await self._session_pid(session_id)
            return await asyncio.to_thread(loopback_address, pid, port) if pid else None
        except Exception:
            logger.warning("preview.listener_scan_failed", exc_info=True)
            return None

    async def _candidates_for(self, session_id: str) -> list[PreviewCandidate]:
        now = self._clock()
        cached = self._candidates.get(session_id)
        if cached is not None and now - cached[0] < CANDIDATE_CACHE_SECONDS:
            return cached[1]
        found: list[PreviewCandidate] = []
        try:
            pid = await self._session_pid(session_id) if self._session_pid is not None else None
            if pid:
                ports = await asyncio.to_thread(
                    listening_ports, pid, agent_port=self._agent_port
                )
                found = [
                    PreviewCandidate(port=port, process_name=name, session_id=session_id)
                    for port, name in ports
                ]
        except Exception:
            logger.warning("preview.candidates_failed", exc_info=True)
        self._candidates = {
            key: entry
            for key, entry in self._candidates.items()
            if now - entry[0] < CANDIDATE_CACHE_SECONDS
        }
        self._candidates[session_id] = (now, found)
        return found

    def _changed(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:
                logger.exception("preview.listener_failed")
        if self._publish is not None:
            try:
                self._publish(PREVIEWS_EVENT, self.event_payload())
            except Exception:
                logger.exception("preview.publish_failed")
