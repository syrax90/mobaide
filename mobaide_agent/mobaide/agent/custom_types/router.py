"""REST endpoints for the custom agent types of this computer.

Thin wrappers around :mod:`mobaide.agent.custom_types.service`, which the relay
dispatch reuses.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from ..auth.dependencies import get_current_user
from .models import (
    CreateCustomAgentTypeRequest,
    CustomAgentType,
    CustomAgentTypesResponse,
    ImportCustomAgentTypesRequest,
    ImportCustomAgentTypesResponse,
    UpdateCustomAgentTypeRequest,
)
from .service import (
    NOT_FOUND_DETAIL,
    CustomTypeConflict,
    CustomTypeNotFound,
    create_type,
    delete_type,
    import_types,
    list_payload,
    update_type,
)
from .store import CustomAgentTypesStore

router = APIRouter(
    prefix="/api/custom-agent-types",
    tags=["custom-agent-types"],
    dependencies=[Depends(get_current_user)],
)


def _store(request: Request) -> CustomAgentTypesStore:
    store = getattr(request.app.state, "custom_agent_types", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="custom agent types store not configured",
        )
    return store


def _event_bus(request: Request):
    return getattr(request.app.state, "event_bus", None)


def _actor(request: Request) -> str | None:
    return getattr(request.state, "username", None)


@router.get("", response_model=CustomAgentTypesResponse)
async def list_custom_agent_types(request: Request) -> dict:
    return list_payload(_store(request))


@router.post("", response_model=CustomAgentType, status_code=status.HTTP_201_CREATED)
async def create_custom_agent_type(
    body: CreateCustomAgentTypeRequest, request: Request
) -> dict:
    try:
        return create_type(
            _store(request), body, event_bus=_event_bus(request), actor=_actor(request)
        )
    except CustomTypeConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/import", response_model=ImportCustomAgentTypesResponse)
async def import_custom_agent_types(
    body: ImportCustomAgentTypesRequest, request: Request
) -> dict:
    return import_types(
        _store(request), body, event_bus=_event_bus(request), actor=_actor(request)
    )


@router.patch("/{type_id}", response_model=CustomAgentType)
async def update_custom_agent_type(
    type_id: str, body: UpdateCustomAgentTypeRequest, request: Request
) -> dict:
    try:
        return update_type(
            _store(request), type_id, body,
            event_bus=_event_bus(request), actor=_actor(request),
        )
    except CustomTypeNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL) from exc
    except CustomTypeConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete("/{type_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_custom_agent_type(type_id: str, request: Request) -> Response:
    try:
        delete_type(
            _store(request), type_id, event_bus=_event_bus(request), actor=_actor(request)
        )
    except CustomTypeNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
