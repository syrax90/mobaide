"""HTTP endpoints for the in-app git management screen.

Seven endpoints, all nested under ``/api/projects/{name}/git`` and protected
by the same JWT auth dependency as the workspaces router:

* ``GET /items`` — list local branches and worktrees as a unified array,
  plus the remote-tracking branches with ``?remote=true``.
* ``POST /items:delete`` — batch-delete branches and/or worktrees.
* ``POST /delete-jobs`` / ``GET /delete-jobs/{job_id}`` — the same batch as
  a background job the client polls, for batches that outlast a request.
* ``POST /branches`` — create a branch, optionally checking it out.
* ``POST /checkout`` — check a local or remote-tracking branch out in the
  workspace root.
* ``GET /worktree-bases`` — the branches a new session's worktree can start
  from, with the default and the last-used one.

The colon-suffixed RPC-style ``items:delete`` is used instead of
``DELETE /items`` because some proxies/clients drop request bodies on
DELETE; the server still treats it as a destructive action with full audit
coverage.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from mobaide.core.workspaces_store import safe_path_exists

from ..auth.dependencies import get_current_user
from .changes_service import http_error_for
from .delete_jobs import delete_job_registry
from .models import (
    BusyByResponse,
    GitBranchCreateRequest,
    GitBranchResponse,
    GitCheckoutRequest,
    GitDeleteJobResponse,
    GitDeleteRequest,
    GitDeleteResponse,
    GitItemsResponse,
    WorktreeBasesResponse,
)
from .service import (
    GitItemBusyError,
    checkout_ref,
    create_branch,
    delete_git_items,
    list_git_items,
    list_worktree_bases,
)

router = APIRouter(
    prefix="/api/projects/{name}/git",
    tags=["git"],
    dependencies=[Depends(get_current_user)],
)


def _store(request: Request):
    store = getattr(request.app.state, "workspaces_store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="workspaces store not configured",
        )
    return store


def _worktree_manager(request: Request):
    manager = getattr(request.app.state, "worktree_manager", None)
    if manager is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="worktree manager not configured",
        )
    return manager


def _session_manager(request: Request):
    return getattr(request.app.state, "session_manager", None)


def _autoscan_manager(request: Request):
    return getattr(request.app.state, "autoscan_manager", None)


def _event_bus(request: Request):
    return getattr(request.app.state, "event_bus", None)


def _actor(request: Request) -> str | None:
    return getattr(request.state, "username", None)


def _resolve_workspace(request: Request, name: str) -> tuple[str, str]:
    """Look up ``name`` in the workspaces store and assert it is git-backed.

    Returns ``(workspace_name, workspace_root)``. Raises 404 / 400 otherwise.
    """
    store = _store(request)
    workspace = store.get(name)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workspace '{name}' not found",
        )
    workspace_root = workspace.path
    if not safe_path_exists(Path(workspace_root) / ".git"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Workspace '{name}' is not a git repository",
        )
    return workspace.name, workspace_root


def _raise_mapped(exc: Exception) -> None:
    mapped = http_error_for(exc)
    if mapped is None:
        raise exc
    raise HTTPException(status_code=mapped[0], detail=mapped[1]["detail"])


def _raise_busy(exc: GitItemBusyError) -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=BusyByResponse(busy_by=exc.busy_by).model_dump(),
    )


@router.get("/items", response_model=GitItemsResponse)
async def list_git_items_endpoint(
    name: str,
    request: Request,
    remote: bool = Query(False),
) -> GitItemsResponse:
    """Return the unified list of local branches and worktrees, with the
    remote-tracking branches appended when ``remote`` is set."""
    _, workspace_root = _resolve_workspace(request, name)
    manager = _worktree_manager(request)
    try:
        items = await list_git_items(workspace_root, manager, remote=remote)
    except Exception as exc:
        _raise_mapped(exc)
        raise
    return GitItemsResponse(items=items)


@router.post("/items:delete", response_model=GitDeleteResponse)
async def delete_git_items_endpoint(
    name: str,
    body: GitDeleteRequest,
    request: Request,
) -> GitDeleteResponse:
    """Delete one or more branches/worktrees in a single batch.

    Returns 409 with ``{busy_by: [...]}`` if any worktree in the batch is
    held by a running session or auto-scan work item; the client should
    surface a busy-conflict dialog and refuse to retry until the user
    stops the holder. Per-item git failures (unmerged branch, locked
    worktree, etc.) are returned in the 200 body so the user can act on
    each row independently.
    """
    workspace_name, workspace_root = _resolve_workspace(request, name)
    manager = _worktree_manager(request)
    try:
        return await delete_git_items(
            body,
            workspace_name=workspace_name,
            workspace_root=workspace_root,
            manager=manager,
            session_manager=_session_manager(request),
            autoscan_manager=_autoscan_manager(request),
            event_bus=_event_bus(request),
            actor=_actor(request),
        )
    except GitItemBusyError as exc:
        _raise_busy(exc)
        raise


@router.post(
    "/delete-jobs",
    response_model=GitDeleteJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_delete_job_endpoint(
    name: str,
    body: GitDeleteRequest,
    request: Request,
) -> GitDeleteJobResponse:
    """Start ``body`` as a background delete job and answer its first
    snapshot. The busy guard runs first and refuses the batch whole with
    the same 409 as ``POST /items:delete``; ``409 too_many_jobs`` past the
    agent's running-job cap."""
    workspace_name, workspace_root = _resolve_workspace(request, name)
    manager = _worktree_manager(request)
    try:
        return await delete_job_registry.start(
            body,
            workspace_name=workspace_name,
            workspace_root=workspace_root,
            manager=manager,
            session_manager=_session_manager(request),
            autoscan_manager=_autoscan_manager(request),
            event_bus=_event_bus(request),
            actor=_actor(request),
        )
    except GitItemBusyError as exc:
        _raise_busy(exc)
        raise
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.get("/delete-jobs/{job_id}", response_model=GitDeleteJobResponse)
async def get_delete_job_endpoint(
    name: str,
    job_id: str,
    request: Request,
) -> GitDeleteJobResponse:
    """The job's current snapshot; ``404 job_not_found`` for an unknown id."""
    _resolve_workspace(request, name)
    try:
        return delete_job_registry.get(job_id)
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/branches", response_model=GitBranchResponse)
async def create_branch_endpoint(
    name: str,
    body: GitBranchCreateRequest,
    request: Request,
) -> GitBranchResponse:
    """Create a branch in the workspace's repository.

    ``400 bad_branch_name`` for a name git would refuse, ``409 exists`` /
    ``unknown_start_point`` for the obvious conflicts; with ``checkout``
    the refusals of ``POST /checkout`` apply as well.
    """
    workspace_name, workspace_root = _resolve_workspace(request, name)
    manager = _worktree_manager(request)
    try:
        return await create_branch(
            body,
            workspace_name=workspace_name,
            workspace_root=workspace_root,
            manager=manager,
            session_manager=_session_manager(request),
            autoscan_manager=_autoscan_manager(request),
            event_bus=_event_bus(request),
            actor=_actor(request),
        )
    except GitItemBusyError as exc:
        _raise_busy(exc)
        raise
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/checkout", response_model=GitBranchResponse)
async def checkout_endpoint(
    name: str,
    body: GitCheckoutRequest,
    request: Request,
) -> GitBranchResponse:
    """Check ``ref`` out in the workspace root.

    Returns 409 with ``{busy_by: [...]}`` while a session or auto-scan work
    item runs in the workspace root (a linked worktree's session does not
    count) unless ``force`` is set, and a coded 409 — ``dirty``, ``checked_out_elsewhere``,
    ``operation_in_progress``, ``job_running`` — for the states git or the
    agent refuse to switch in; ``404 ref_not_found`` for a ref that is
    neither a local nor a remote-tracking branch.
    """
    workspace_name, workspace_root = _resolve_workspace(request, name)
    manager = _worktree_manager(request)
    try:
        return await checkout_ref(
            body,
            workspace_name=workspace_name,
            workspace_root=workspace_root,
            manager=manager,
            session_manager=_session_manager(request),
            autoscan_manager=_autoscan_manager(request),
            event_bus=_event_bus(request),
            actor=_actor(request),
        )
    except GitItemBusyError as exc:
        _raise_busy(exc)
        raise
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.get("/worktree-bases", response_model=WorktreeBasesResponse)
async def list_worktree_bases_endpoint(
    name: str,
    request: Request,
    refresh: bool = Query(False),
) -> WorktreeBasesResponse:
    """Return the base branches a new session's worktree can start from;
    ``refresh`` fetches the remotes even when a recent fetch would be reused."""
    workspace_name, workspace_root = _resolve_workspace(request, name)
    manager = _worktree_manager(request)
    try:
        return await list_worktree_bases(
            workspace_root,
            manager,
            last_used=_store(request).get_last_worktree_base(workspace_name),
            refresh=refresh,
        )
    except Exception as exc:
        _raise_mapped(exc)
        raise
