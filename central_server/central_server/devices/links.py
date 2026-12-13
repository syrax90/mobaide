"""Device approval links (PROTOCOL.md, "Secure channel device approval").

A new device starts a link and shows its ID in an approval code. An enrolled
device of the same account scans the code and leaves the agent keys here,
sealed with a secret that only the code holds. The relay only carries the
sealed value: it cannot read it, and a value that it made or changed does not
open on the new device.

Links live in memory for 10 minutes. The relay is one process, and a restart
only ends the links that wait: the new device then shows that its code
expired.
"""
from __future__ import annotations

import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from ..auth.dependencies import get_non_admin_api_user
from ..auth.models import UserTokenPayload

logger = logging.getLogger(__name__)

LINK_TTL_SECONDS = 600
MAX_LINKS_PER_USER = 5
MAX_LINKS = 10_000
MAX_SEALED_CHARS = 131_072
_LINK_ID = re.compile(r"\A[0-9a-f]{32}\Z")


@dataclass
class DeviceLink:
    user_id: str
    expires_at: float
    sealed: str | None = None


class TooManyLinks(Exception):
    """The account has the most links that may live at one time."""


class LinkStoreFull(Exception):
    """The relay holds the most links that it keeps in memory."""


class DeviceLinkStore:
    """The links of every account, with their sealed values."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._links: dict[str, DeviceLink] = {}

    def _purge(self, now: float) -> None:
        for link_id in [k for k, v in self._links.items() if v.expires_at <= now]:
            del self._links[link_id]

    def create(self, user_id: str) -> tuple[str, int]:
        now = self._clock()
        self._purge(now)
        # A sealed link counts too: one account must not fill the store by
        # sealing each link that it makes.
        live = sum(1 for link in self._links.values() if link.user_id == user_id)
        if live >= MAX_LINKS_PER_USER:
            raise TooManyLinks
        if len(self._links) >= MAX_LINKS:
            raise LinkStoreFull
        link_id = secrets.token_hex(16)
        expires_at = int(now) + LINK_TTL_SECONDS
        self._links[link_id] = DeviceLink(user_id=user_id, expires_at=expires_at)
        return link_id, expires_at

    def get(self, user_id: str, link_id: str) -> DeviceLink | None:
        """The link, when it exists, has not expired, and is this account's."""
        if not _LINK_ID.match(link_id):
            return None
        link = self._links.get(link_id)
        if link is None:
            return None
        if link.expires_at <= self._clock():
            del self._links[link_id]
            return None
        return link if secrets.compare_digest(link.user_id, user_id) else None

    def seal(self, user_id: str, link_id: str, sealed: str) -> Literal["ok", "not_found", "used"]:
        link = self.get(user_id, link_id)
        if link is None:
            return "not_found"
        if link.sealed is not None:
            return "used"
        link.sealed = sealed
        return "ok"

    def delete(self, user_id: str, link_id: str) -> None:
        if self.get(user_id, link_id) is not None:
            del self._links[link_id]


class DeviceLinkCreated(BaseModel):
    link_id: str
    expires_at: int


class DeviceLinkState(BaseModel):
    status: Literal["waiting", "ready"]
    sealed: str | None = None


class DeviceLinkSealRequest(BaseModel):
    sealed: str = Field(
        min_length=1, max_length=MAX_SEALED_CHARS, pattern=r"^[A-Za-z0-9_-]+$"
    )


router = APIRouter(prefix="/api/device-links", tags=["devices"])


def _store(request: Request) -> DeviceLinkStore:
    store = getattr(request.app.state, "device_links", None)
    if store is None:
        store = request.app.state.device_links = DeviceLinkStore()
    return store


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="link_not_found")


@router.post("", status_code=status.HTTP_201_CREATED, response_model=DeviceLinkCreated)
async def create_link(
    request: Request,
    user: UserTokenPayload = Depends(get_non_admin_api_user),
) -> DeviceLinkCreated:
    """Start a link for a new device of this account."""
    try:
        link_id, expires_at = _store(request).create(user.sub)
    except TooManyLinks:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="too_many_links"
        ) from None
    except LinkStoreFull:
        logger.warning("device_link.store_full")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="try_again_later"
        ) from None
    logger.info("device_link.created user_id=%s", user.sub)
    return DeviceLinkCreated(link_id=link_id, expires_at=expires_at)


@router.get("/{link_id}", response_model=DeviceLinkState, response_model_exclude_none=True)
async def read_link(
    request: Request,
    link_id: str,
    user: UserTokenPayload = Depends(get_non_admin_api_user),
) -> DeviceLinkState:
    """The new device asks whether the approving device left the sealed keys."""
    link = _store(request).get(user.sub, link_id)
    if link is None:
        raise _not_found()
    if link.sealed is None:
        return DeviceLinkState(status="waiting")
    return DeviceLinkState(status="ready", sealed=link.sealed)


@router.put("/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def seal_link(
    request: Request,
    link_id: str,
    body: DeviceLinkSealRequest,
    user: UserTokenPayload = Depends(get_non_admin_api_user),
) -> None:
    """The approving device leaves the sealed agent keys, once."""
    outcome = _store(request).seal(user.sub, link_id, body.sealed)
    if outcome == "not_found":
        raise _not_found()
    if outcome == "used":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="link_used")
    logger.info("device_link.sealed user_id=%s", user.sub)


@router.delete("/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(
    request: Request,
    link_id: str,
    user: UserTokenPayload = Depends(get_non_admin_api_user),
) -> None:
    """The new device is done with the link, or the user cancelled."""
    _store(request).delete(user.sub, link_id)
