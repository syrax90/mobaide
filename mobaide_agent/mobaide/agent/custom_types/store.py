"""The file that holds the custom agent types of this computer.

One JSON object next to the workspaces store. Writes are atomic and owner-only,
and a lock serialises them. A file that cannot be read counts as empty, and it
is copied to ``<name>.bak`` before the first write replaces it. An entry that
this agent cannot read, and keys that it does not know, are written back
unchanged: an older agent must not erase what a newer one stored.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from mobaide.agent._env_writer import atomic_write, restrict_perms

from .models import (
    MAX_TYPE_COMMAND,
    MAX_TYPE_NAME,
    MAX_TYPES,
    SKIP_EXISTS,
    SKIP_INVALID,
    SKIP_LIMIT,
    SKIP_NAME_TAKEN,
    clean_field,
)

logger = logging.getLogger(__name__)

FILE_NAME = "custom_agent_types.json"
TYPE_ID_PATTERN = re.compile(r"\A[0-9a-f]{12}\Z")
_FILE_VERSION = 1


class CustomTypeNotFound(KeyError):
    """No type with this ID on this computer."""


class CustomTypeConflict(Exception):
    """The name is taken, or the computer has ``MAX_TYPES`` types."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name_key(name: str) -> bytes:
    # ASCII folding only, as the relay's account list (SQLite NOCASE).
    return name.encode("utf-8").lower()


def _valid_row(raw: object) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    row: dict[str, str] = {}
    for key in ("id", "name", "command", "created_at", "updated_at"):
        value = raw.get(key)
        if not isinstance(value, str):
            return None
        row[key] = value
    if TYPE_ID_PATTERN.match(row["id"]) is None:
        return None
    try:
        if clean_field(row["name"]) != row["name"] or clean_field(row["command"]) != row["command"]:
            return None
    except ValueError:
        return None
    if len(row["name"]) > MAX_TYPE_NAME or len(row["command"]) > MAX_TYPE_COMMAND:
        return None
    return row


class CustomAgentTypesStore:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._types: list[dict[str, str]] | None = None
        self._import_done = False
        self._backup_before_write = False
        self._unread: list[object] = []
        self._extra_keys: dict[str, dict[str, object]] = {}

    @property
    def path(self) -> Path:
        return self._path

    def _load_unlocked(self) -> list[dict[str, str]]:
        if self._types is not None:
            return self._types
        types: list[dict[str, str]] = []
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except (OSError, UnicodeDecodeError, ValueError):
            logger.warning("custom_types.read_failed path=%s", self._path)
            self._backup_before_write = True
            raw = None
        if raw is not None and not isinstance(raw, dict):
            logger.warning("custom_types.not_an_object path=%s", self._path)
            self._backup_before_write = True
            raw = None
        if isinstance(raw, dict):
            self._import_done = raw.get("import_done") is True
            items = raw.get("types")
            for item in items if isinstance(items, list) else []:
                row = _valid_row(item)
                if row is None or any(t["id"] == row["id"] for t in types):
                    logger.warning("custom_types.entry_kept_unread path=%s", self._path)
                    self._unread.append(item)
                    continue
                types.append(row)
                extra = {k: v for k, v in item.items() if k not in row}
                if extra:
                    self._extra_keys[row["id"]] = extra
        self._types = types
        return types

    def _write_unlocked(self, types: list[dict[str, str]], import_done: bool) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._backup_before_write:
            try:
                os.replace(self._path, self._path.with_name(self._path.name + ".bak"))
            except FileNotFoundError:
                pass
            self._backup_before_write = False
        stored = [{**self._extra_keys.get(t["id"], {}), **t} for t in types]
        data = {
            "version": _FILE_VERSION,
            "import_done": import_done,
            "types": stored + self._unread,
        }
        atomic_write(self._path, json.dumps(data, indent=2) + "\n", mode=0o600)
        if os.name == "nt":
            restrict_perms(self._path)
        self._types = types
        self._import_done = import_done

    def snapshot(self) -> tuple[list[dict[str, str]], bool]:
        """The types in the order of ``created_at``, then ID, and the import flag."""
        with self._lock:
            types = self._load_unlocked()
            return _sorted(types), self._import_done

    def get(self, type_id: str) -> dict[str, str] | None:
        with self._lock:
            for row in self._load_unlocked():
                if row["id"] == type_id:
                    return dict(row)
        return None

    def create(self, name: str, command: str) -> dict[str, str]:
        with self._lock:
            types = list(self._load_unlocked())
            if len(types) >= MAX_TYPES:
                raise CustomTypeConflict(
                    f"Custom agent type limit reached ({MAX_TYPES} per computer)"
                )
            _check_name_free(types, name, None)
            ids = {t["id"] for t in types}
            type_id = uuid.uuid4().hex[:12]
            while type_id in ids:
                type_id = uuid.uuid4().hex[:12]
            now = _now()
            row = {
                "id": type_id, "name": name, "command": command,
                "created_at": now, "updated_at": now,
            }
            self._write_unlocked(types + [row], self._import_done)
            return dict(row)

    def update(self, type_id: str, *, name: str | None, command: str | None) -> dict[str, str]:
        with self._lock:
            types = list(self._load_unlocked())
            index = next((i for i, t in enumerate(types) if t["id"] == type_id), None)
            if index is None:
                raise CustomTypeNotFound(type_id)
            if name is not None:
                _check_name_free(types, name, type_id)
            row = dict(types[index])
            if name is not None:
                row["name"] = name
            if command is not None:
                row["command"] = command
            row["updated_at"] = _now()
            types[index] = row
            self._write_unlocked(types, self._import_done)
            return dict(row)

    def delete(self, type_id: str) -> None:
        with self._lock:
            types = self._load_unlocked()
            kept = [t for t in types if t["id"] != type_id]
            if len(kept) == len(types):
                raise CustomTypeNotFound(type_id)
            self._extra_keys.pop(type_id, None)
            self._write_unlocked(kept, self._import_done)

    def import_types(self, items: list[dict[str, object]]) -> tuple[list[str], list[dict[str, str]]]:
        """Add the types of the account list, keeping their IDs.

        Returns the imported IDs and the skipped items with their reason. Sets
        the import flag, also for an empty list (the user skipped).
        """
        imported: list[str] = []
        skipped: list[dict[str, str]] = []
        with self._lock:
            types = list(self._load_unlocked())
            now = _now()
            for item in items:
                raw_id = item.get("id")
                shown_id = raw_id if isinstance(raw_id, str) and len(raw_id) <= 64 else ""
                row = _import_row(item, now)
                if row is None:
                    skipped.append({"id": shown_id, "reason": SKIP_INVALID})
                    continue
                if any(t["id"] == row["id"] for t in types):
                    skipped.append({"id": row["id"], "reason": SKIP_EXISTS})
                    continue
                if any(_name_key(t["name"]) == _name_key(row["name"]) for t in types):
                    skipped.append({"id": row["id"], "reason": SKIP_NAME_TAKEN})
                    continue
                if len(types) >= MAX_TYPES:
                    skipped.append({"id": row["id"], "reason": SKIP_LIMIT})
                    continue
                types.append(row)
                imported.append(row["id"])
            self._write_unlocked(types, True)
        return imported, skipped


def _import_row(item: dict[str, object], now: str) -> dict[str, str] | None:
    type_id, name, command = item.get("id"), item.get("name"), item.get("command")
    if not (isinstance(type_id, str) and isinstance(name, str) and isinstance(command, str)):
        return None
    if TYPE_ID_PATTERN.match(type_id) is None:
        return None
    if len(name) > MAX_TYPE_NAME or len(command) > MAX_TYPE_COMMAND:
        return None
    try:
        name, command = clean_field(name), clean_field(command)
    except ValueError:
        return None
    return {
        "id": type_id, "name": name, "command": command,
        "created_at": now, "updated_at": now,
    }


def _check_name_free(types: list[dict[str, str]], name: str, own_id: str | None) -> None:
    key = _name_key(name)
    if any(_name_key(t["name"]) == key and t["id"] != own_id for t in types):
        raise CustomTypeConflict("A custom agent type with this name already exists")


def _sorted(types: list[dict[str, str]]) -> list[dict[str, str]]:
    return [dict(t) for t in sorted(types, key=lambda t: (t["created_at"], t["id"]))]
