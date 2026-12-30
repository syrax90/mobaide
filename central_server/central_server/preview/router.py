"""``POST /api/preview/agents/{agent_id}/grants/{grant_id}/launch``.

Not under ``/proxy/``: the clients treat unknown shapes there as agent routes,
and this one is answered by the relay itself.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..auth.dependencies import get_mobile_user
from ..auth.models import MobileTokenPayload
from .service import LAUNCH_CODE_SECONDS, PreviewError, PreviewService

router = APIRouter(prefix="/api/preview", tags=["preview"])


class PreviewLaunchRequest(BaseModel):
    # The path the preview opens at, in origin form; null opens /. The
    # service checks it, so a bad one gets the invalid_path refusal.
    path: str | None = None


class PreviewLaunchResponse(BaseModel):
    # One-time launch link on the grant's preview host.
    url: str
    expires_in: int


@router.post(
    "/agents/{agent_id}/grants/{grant_id}/launch",
    response_model=PreviewLaunchResponse,
)
async def preview_launch(
    agent_id: str,
    grant_id: str,
    body: PreviewLaunchRequest,
    request: Request,
    payload: MobileTokenPayload = Depends(get_mobile_user),
) -> PreviewLaunchResponse:
    """A one-time launch link for the owner's device. The code in it works
    once and for 60 s; the grant must be open on the agent."""
    service: PreviewService = request.app.state.preview_service
    try:
        url = await service.launch(payload, agent_id, grant_id, body.path)
    except PreviewError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from None
    return PreviewLaunchResponse(url=url, expires_in=LAUNCH_CODE_SECONDS)
