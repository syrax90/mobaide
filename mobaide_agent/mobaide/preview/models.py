"""Wire models of ``/api/previews`` and the ``previews.changed`` event."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PREVIEWS_EVENT = "previews.changed"

# Why previews are off on this agent. ``strict_mode``: strict mode without the
# user's consent to previews, or with a relay that refuses a strict agent.
PreviewsOffReason = Literal["strict_mode", "previews_off", "relay_unsupported"]


class PreviewGrant(BaseModel):
    """The user's permission to preview one loopback port. Times are ISO 8601,
    UTC. ``last_used_at`` is null until the first request. ``expires_at`` is
    2 h after the last request (or the grant's start) and at most 24 h after
    the start; both move with traffic, which sends no event."""

    id: str
    port: int
    session_id: str | None
    created_at: str
    last_used_at: str | None
    expires_at: str


class PreviewCandidate(BaseModel):
    """A port that a process of the session listens on: a hint only."""

    port: int
    process_name: str
    session_id: str


class PreviewsResponse(BaseModel):
    """``GET /api/previews``. ``reason`` is null while ``enabled``; ``grants``
    lists every open grant of the agent, ``candidates`` only those of the
    session that the query names."""

    enabled: bool
    reason: PreviewsOffReason | None
    grants: list[PreviewGrant]
    candidates: list[PreviewCandidate]


class PreviewsChangedPayload(BaseModel):
    """The ``previews.changed`` event: sent when a grant opens or closes and
    when ``enabled`` or ``reason`` changes."""

    enabled: bool
    reason: PreviewsOffReason | None
    grants: list[PreviewGrant]


class CreatePreviewRequest(BaseModel):
    """``POST /api/previews``: preview this port. ``session_id`` only labels the
    grant (the session whose dev server it is)."""

    port: int = Field(strict=True)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
