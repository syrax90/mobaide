"""Shared logic for the custom agent types of this computer.

The local HTTP router and the relay dispatch (proxy route and request channel)
call these functions, so both paths answer the same and publish the same
``custom_agent_types.changed`` event.
"""
from __future__ import annotations

from typing import Any

from mobaide.core.models import CUSTOM_KIND_PATTERN

from ..logging import audit_event, get_logger
from .models import (
    CUSTOM_AGENT_TYPES_EVENT,
    CreateCustomAgentTypeRequest,
    ImportCustomAgentTypesRequest,
    UpdateCustomAgentTypeRequest,
)
from .store import CustomAgentTypesStore, CustomTypeConflict, CustomTypeNotFound

logger = get_logger(__name__)

NOT_FOUND_DETAIL = "Custom agent type not found"


def list_payload(store: CustomAgentTypesStore) -> dict[str, Any]:
    types, import_done = store.snapshot()
    return {"types": types, "import_done": import_done}


def _publish(store: CustomAgentTypesStore, event_bus: Any | None) -> None:
    if event_bus is None:
        return
    try:
        event_bus.publish(CUSTOM_AGENT_TYPES_EVENT, list_payload(store))
    except Exception:  # pragma: no cover — defensive
        logger.exception("custom_types.publish_failed")


def create_type(
    store: CustomAgentTypesStore,
    body: CreateCustomAgentTypeRequest,
    *,
    event_bus: Any | None,
    actor: str | None,
) -> dict[str, str]:
    row = store.create(body.name, body.command)
    audit_event("custom_type.created", actor=actor, target=row["id"])
    _publish(store, event_bus)
    return row


def update_type(
    store: CustomAgentTypesStore,
    type_id: str,
    body: UpdateCustomAgentTypeRequest,
    *,
    event_bus: Any | None,
    actor: str | None,
) -> dict[str, str]:
    row = store.update(type_id, name=body.name, command=body.command)
    audit_event("custom_type.updated", actor=actor, target=type_id)
    _publish(store, event_bus)
    return row


def delete_type(
    store: CustomAgentTypesStore,
    type_id: str,
    *,
    event_bus: Any | None,
    actor: str | None,
) -> None:
    store.delete(type_id)
    audit_event("custom_type.deleted", actor=actor, target=type_id)
    _publish(store, event_bus)


def import_types(
    store: CustomAgentTypesStore,
    body: ImportCustomAgentTypesRequest,
    *,
    event_bus: Any | None,
    actor: str | None,
) -> dict[str, Any]:
    imported, skipped = store.import_types(
        [item.model_dump() for item in body.types]
    )
    audit_event(
        "custom_type.imported",
        actor=actor,
        imported=len(imported),
        skipped=len(skipped),
    )
    _publish(store, event_bus)
    return {**list_payload(store), "imported": imported, "skipped": skipped}


def resolve_launch(
    store: CustomAgentTypesStore | None,
    cli: object,
    relay_command: object = None,
    relay_name: object = None,
) -> tuple[str | None, str | None]:
    """The launch command and the label of a ``custom_<id>`` session.

    The list of this computer wins, so the relay cannot change the command of
    a type that the computer has. A command that the relay added serves only
    a type that the computer does not have; the request channel and strict
    mode never let such a field through. Returns ``(None, None)`` for a cli
    that is not a valid custom kind, and leaves that error to
    ``resolve_spawn_args``. Raises ``CustomTypeNotFound`` when no command is
    known.
    """
    if not isinstance(cli, str) or CUSTOM_KIND_PATTERN.fullmatch(cli) is None:
        return None, None
    row = (
        store.get(cli.removeprefix("custom_"))
        if isinstance(store, CustomAgentTypesStore)
        else None
    )
    if row is not None:
        return row["command"], row["name"]
    if isinstance(relay_command, str):
        return relay_command, relay_name if isinstance(relay_name, str) else None
    raise CustomTypeNotFound(cli)



__all__ = [
    "NOT_FOUND_DETAIL",
    "CustomTypeConflict",
    "CustomTypeNotFound",
    "create_type",
    "delete_type",
    "import_types",
    "list_payload",
    "resolve_launch",
    "update_type",
]
