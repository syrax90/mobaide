"""``/api/previews`` routes (direct transport).

The relay dispatcher (``relay/client.py`` ``_dispatch_previews``) answers the same
paths with the same service calls, models and error bodies. Only programs on
this computer reach the local port, so it may always change grants.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from mobaide.agent.auth.dependencies import get_current_user

from .models import CreatePreviewRequest, PreviewGrant, PreviewsResponse
from .service import PreviewError, PreviewService

router = APIRouter(
    prefix="/api/previews",
    tags=["previews"],
    dependencies=[Depends(get_current_user)],
)


def _service(request: Request) -> PreviewService:
    service = getattr(request.app.state, "previews", None)
    if not isinstance(service, PreviewService):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "previews_unavailable", "message": "Previews are not available."},
        )
    return service


@router.get("", response_model=PreviewsResponse)
async def get_previews(request: Request, session_id: str | None = None) -> PreviewsResponse:
    return await _service(request).status(session_id or None)


@router.post(
    "",
    response_model=PreviewGrant,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": PreviewGrant, "description": "A grant for this port was open already."}},
)
async def create_preview(
    body: CreatePreviewRequest, request: Request, response: Response
) -> PreviewGrant:
    try:
        grant, created = await _service(request).create(body.port, body.session_id)
    except PreviewError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc
    if not created:
        response.status_code = status.HTTP_200_OK
    return grant


@router.delete("/{grant_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def delete_preview(grant_id: str, request: Request) -> Response:
    try:
        await _service(request).delete(grant_id)
    except PreviewError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail()) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
