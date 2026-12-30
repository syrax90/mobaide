"""``/api/agent/settings`` routes (direct transport).

The relay dispatcher (``relay/client.py`` ``_dispatch_agent_settings``)
answers the same paths with the same service calls, models and error bodies.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from mobaide.agent.auth.dependencies import get_current_user

from .models import (
    AgentSettingsResponse,
    AntigravityKeyRequest,
    AntigravityKeySaveResponse,
    AntigravityUseForRequest,
    ContinueInterruptedChatsRequest,
    KeepAwakeSettingsRequest,
    PreviewsSettingsRequest,
)
from .service import AgentSettingsError, AgentSettingsService

router = APIRouter(
    prefix="/api/agent/settings",
    tags=["agent-settings"],
    dependencies=[Depends(get_current_user)],
)


def _service(request: Request) -> AgentSettingsService:
    service = getattr(request.app.state, "agent_settings", None)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "settings_unavailable", "message": "Agent settings are not available."},
        )
    return service


@router.get("", response_model=AgentSettingsResponse)
async def get_agent_settings(request: Request) -> AgentSettingsResponse:
    return _service(request).status()


@router.put("/keep_awake", response_model=AgentSettingsResponse)
async def put_keep_awake(
    body: KeepAwakeSettingsRequest, request: Request
) -> AgentSettingsResponse:
    try:
        return await _service(request).set_keep_awake(body.enabled)
    except AgentSettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc


@router.put("/continue_interrupted_chats", response_model=AgentSettingsResponse)
async def put_continue_interrupted_chats(
    body: ContinueInterruptedChatsRequest, request: Request
) -> AgentSettingsResponse:
    try:
        return await _service(request).set_continue_interrupted_chats(body.enabled)
    except AgentSettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc


@router.put("/previews", response_model=AgentSettingsResponse)
async def put_previews(
    body: PreviewsSettingsRequest, request: Request
) -> AgentSettingsResponse:
    try:
        return await _service(request).set_previews_allowed(
            body.allowed, caller="local", accept_unencrypted=body.accept_unencrypted
        )
    except AgentSettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc


@router.put("/antigravity_key", response_model=AntigravityKeySaveResponse)
async def put_antigravity_key(
    body: AntigravityKeyRequest, request: Request
) -> AntigravityKeySaveResponse:
    try:
        return await _service(request).save_antigravity_key(body.api_key.get_secret_value())
    except AgentSettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc


@router.delete("/antigravity_key", response_model=AgentSettingsResponse)
async def delete_antigravity_key(request: Request) -> AgentSettingsResponse:
    try:
        return await _service(request).remove_antigravity_key()
    except AgentSettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc


@router.put("/antigravity_use_for", response_model=AgentSettingsResponse)
async def put_antigravity_use_for(
    body: AntigravityUseForRequest, request: Request
) -> AgentSettingsResponse:
    try:
        return await _service(request).set_antigravity_use_for(list(body.use_for))
    except AgentSettingsError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc
