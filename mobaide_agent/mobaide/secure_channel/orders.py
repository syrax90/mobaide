"""Device management orders (PROTOCOL.md, "Secure channel device management").

An enrolled device lists, adds and removes the devices of this agent, and
changes the browser setting and the mode, with calls that exist only on the request
channel. The relay cannot make a record of that channel, so it cannot send an
order; the plaintext proxy path and the local HTTP port do not have these
paths at all.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from mobaide.agent.logging.audit import audit_event

from .channel import DEVICE_PLATFORMS, DeviceHello
from .store import (
    DEVICE_ID_PATTERN,
    DeviceListFull,
    DeviceRemovedLater,
    SecureStoreError,
    device_json,
    is_hex_key,
)

if TYPE_CHECKING:
    from .connections import SecureConnection, SecureConnections

logger = logging.getLogger(__name__)

SECURE_API_PREFIX = "/api/secure/"
DEVICES_PATH = "/api/secure/devices"
REMOVE_PATH = "/api/secure/devices/remove"
SETTINGS_PATH = "/api/secure/settings"

# A client keeps a queued order for 30 days. A clock a day ahead still works.
MAX_ORDER_AGE_SECONDS = 30 * 24 * 3600
MAX_ORDER_AHEAD_SECONDS = 24 * 3600

def order_in_window(ordered_at: int, now: int) -> bool:
    """The time rule of an add order and of an approval ticket."""
    return now - MAX_ORDER_AGE_SECONDS <= ordered_at <= now + MAX_ORDER_AHEAD_SECONDS


_INVALID = {"detail": "invalid_device"}
_SETTING_KEYS = ("refuse_browsers", "strict_mode")
_UNAVAILABLE = {"detail": "device_list_unavailable"}


def is_secure_api_path(path: str) -> bool:
    return path == SECURE_API_PREFIX.rstrip("/") or path.startswith(SECURE_API_PREFIX)


def run_order(
    connections: "SecureConnections",
    caller: "SecureConnection",
    method: str,
    path: str,
    body: Any,
) -> tuple[int, Any]:
    """Run one order for the device of ``caller``. Returns (status, body)."""
    try:
        if path == DEVICES_PATH:
            if method == "GET":
                return 200, _device_list(connections, caller)
            if method == "POST":
                return _add(connections, caller, body)
        elif path == REMOVE_PATH:
            if method == "POST":
                return _remove(connections, caller, body)
        elif path == SETTINGS_PATH:
            if method == "PUT":
                return _change_settings(connections, caller, body)
        else:
            return 404, {"detail": "Not Found"}
    except SecureStoreError as exc:
        logger.error("secure.order_failed path=%s: %s", path, exc)
        return 503, _UNAVAILABLE
    return 405, {"detail": "Method Not Allowed"}


def _device_list(connections: "SecureConnections", caller: "SecureConnection") -> dict:
    from .connections import sort_devices

    return {
        "devices": [device_json(r) for r in sort_devices(connections.devices.all())],
        "refuse_browsers": connections.settings.refuse_browsers,
        "strict_mode": connections.settings.strict_mode,
        "this_device": caller.device_key,
    }


def _actor(caller: "SecureConnection") -> str:
    return f"device:{caller.device_key[:16]}"


def _ordered_at(body: dict) -> int | None:
    value = body.get("ordered_at")
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value


def caller_is_browser(connections: "SecureConnections", caller: "SecureConnection") -> bool:
    """The stored record decides. A caller whose record went away meanwhile
    counts as a browser, so the stricter rule applies."""
    record = connections.devices.get(caller.device_key)
    return record is None or record.platform == "web"


def _add(
    connections: "SecureConnections", caller: "SecureConnection", body: Any
) -> tuple[int, Any]:
    if not isinstance(body, dict):
        return 400, _INVALID
    device_key, name = body.get("device_key"), body.get("name")
    platform, device_id = body.get("platform"), body.get("device_id")
    ordered_at = _ordered_at(body)
    if (
        ordered_at is None
        or not is_hex_key(device_key)
        or not isinstance(name, str)
        or not isinstance(platform, str)
        or platform not in DEVICE_PLATFORMS
        or not isinstance(device_id, str)
        or DEVICE_ID_PATTERN.match(device_id) is None
    ):
        return 400, _INVALID
    try:
        DeviceHello(name=name, platform=platform)
    except ValueError:
        return 400, _INVALID
    # The relay operator serves the web client's code. A key that such code
    # added would outlive the browser setting, so a browser approves nothing.
    if caller_is_browser(connections, caller):
        return 403, {"detail": "browsers_cannot_approve"}
    if not order_in_window(ordered_at, int(time.time())):
        return 409, {"detail": "order_out_of_date"}
    if platform == "web" and connections.settings.refuse_browsers:
        return 403, {"detail": "browsers_refused"}
    try:
        record, created = connections.devices.approve(
            device_key=device_key,
            name=name,
            platform=platform,
            device_id=device_id.lower(),
            approved_by=caller.device_key,
            ordered_at=ordered_at,
        )
    except DeviceListFull:
        return 400, {"detail": "device_list_full"}
    except DeviceRemovedLater:
        return 409, {"detail": "device_removed_later"}
    if created:
        logger.info(
            "secure.device_approved device=%s:%s by=%s",
            platform, device_key[:12], caller.device_label,
        )
        audit_event(
            "secure_channel.device_enrolled",
            actor=_actor(caller),
            target=record.name,
            platform=record.platform,
            added_by=record.added_by,
            device=f"device:{device_key[:16]}",
        )
    return (201 if created else 200), {"device": device_json(record)}


def _remove(
    connections: "SecureConnections", caller: "SecureConnection", body: Any
) -> tuple[int, Any]:
    if not isinstance(body, dict):
        return 400, _INVALID
    device_key, device_id = body.get("device_key"), body.get("device_id")
    ordered_at = _ordered_at(body)
    if ordered_at is None or (device_key is None) == (device_id is None):
        return 400, _INVALID
    devices = connections.devices
    if device_key is not None:
        if not is_hex_key(device_key):
            return 400, _INVALID
        record = devices.remove(device_key, ordered_at=ordered_at)
        removed = [record] if record is not None else []
    else:
        if not isinstance(device_id, str) or DEVICE_ID_PATTERN.match(device_id) is None:
            return 400, _INVALID
        removed = devices.remove_by_device_id(device_id, ordered_at=ordered_at)
    for record in removed:
        logger.info(
            "secure.device_removed_by_order device=%s:%s by=%s",
            record.platform, record.device_key[:12], caller.device_label,
        )
        audit_event(
            "secure_channel.device_removed",
            actor=_actor(caller),
            target=record.name,
            platform=record.platform,
            device=f"device:{record.device_key[:16]}",
        )
        connections.close_device(record.device_key)
    return 200, {"removed": len(removed)}


def _change_settings(
    connections: "SecureConnections", caller: "SecureConnection", body: Any
) -> tuple[int, Any]:
    if not isinstance(body, dict):
        return 400, {"detail": "invalid_settings"}
    changes = {key: body[key] for key in _SETTING_KEYS if key in body}
    if not changes or not all(isinstance(value, bool) for value in changes.values()):
        return 400, {"detail": "invalid_settings"}
    settings = connections.settings
    # The relay operator serves the web client's code. A weaker mode would
    # outlive the browser setting, so a browser can only make it stricter.
    if (
        changes.get("strict_mode") is False
        and settings.strict_mode
        and caller_is_browser(connections, caller)
    ):
        return 403, {"detail": "browsers_cannot_weaken"}
    if "refuse_browsers" in changes:
        settings.set_refuse_browsers(changes["refuse_browsers"])
    if "strict_mode" in changes:
        settings.set_strict_mode(changes["strict_mode"])
    for key, value in changes.items():
        audit_event(
            "secure_channel.settings_changed",
            actor=_actor(caller),
            target=key,
            value=value,
        )
    return 200, {
        "refuse_browsers": settings.refuse_browsers,
        "strict_mode": settings.strict_mode,
    }


__all__ = [
    "SECURE_API_PREFIX",
    "caller_is_browser",
    "is_secure_api_path",
    "order_in_window",
    "run_order",
]
