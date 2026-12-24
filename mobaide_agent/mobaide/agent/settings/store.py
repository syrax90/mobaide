"""Reads and writes of ``agent_settings.json``, shared by the settings
service, the Antigravity key store (which keeps its switches there) and
``mobaide-agent previews``."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from mobaide.agent._env_writer import atomic_write, retry_while_in_use
from mobaide.secure_channel.store import (
    SecureStoreError,
    file_stamp,
    locked,
    secure_channel_dir,
)

logger = logging.getLogger(__name__)

SETTINGS_FILE_NAME = "agent_settings.json"
PREVIEWS_ALLOWED_KEY = "previews_allowed"
PREVIEWS_ALLOWED_STRICT_KEY = "previews_allowed_strict"


def _read(path: Path) -> dict[str, Any]:
    """A missing or corrupt file means every default; one that cannot be read raises."""
    try:
        raw = json.loads(retry_while_in_use(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        logger.warning("agent_settings.corrupt path=%s: %s", path, exc)
        return {}
    return raw if isinstance(raw, dict) else {}


def load_settings(path: Path) -> dict[str, Any]:
    """The stored settings; a missing, corrupt or unreadable file means every default."""
    try:
        return _read(path)
    except OSError as exc:
        logger.warning("agent_settings.unreadable path=%s: %s", path, exc)
        return {}


def save_setting(path: Path, key: str, value: Any) -> None:
    """Write one key and keep the others, including keys a newer agent wrote.

    The agent and ``mobaide-agent previews`` both write the file. Without the
    lock, one could put back a consent that the other just removed. A file that
    cannot be read is an error here: a write would drop its other keys.
    """
    try:
        with locked(secure_channel_dir(path.parent)):
            settings = _read(path)
            settings[key] = value
            atomic_write(path, json.dumps(settings, indent=2) + "\n")
    except SecureStoreError as exc:
        raise OSError(str(exc)) from exc


class PreviewPermission:
    """The stored "Allow previews" choice of each mode, read again when another
    process changed the file.

    In compatible mode previews are on unless the user turned them off. In
    strict mode they need a consent of their own, because preview pages pass
    the relay without end-to-end encryption: only a stored ``true`` counts.
    """

    def __init__(self, settings_file: Path) -> None:
        self._file = settings_file
        self._stamp: tuple[int, int, int] | None = None
        self._loaded = False
        self._settings: dict[str, Any] = {}

    def allowed(self, strict: bool) -> bool:
        stamp = file_stamp(self._file)
        if not self._loaded or stamp != self._stamp:
            try:
                self._settings = _read(self._file)
                self._stamp, self._loaded = stamp, True
            except OSError:
                # The next call reads it again. Until then a consent does not
                # count, and in compatible mode the last known choice stays.
                logger.debug("agent_settings.unreadable path=%s", self._file, exc_info=True)
                if strict:
                    return False
        if strict:
            return self._settings.get(PREVIEWS_ALLOWED_STRICT_KEY) is True
        return self._settings.get(PREVIEWS_ALLOWED_KEY) is not False

    def store(self, allowed: bool, *, strict: bool) -> None:
        """Change the choice of this mode only."""
        key = PREVIEWS_ALLOWED_STRICT_KEY if strict else PREVIEWS_ALLOWED_KEY
        save_setting(self._file, key, allowed)
