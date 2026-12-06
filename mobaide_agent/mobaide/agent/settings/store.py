"""Reads and writes of ``agent_settings.json``, shared by the settings
service and the Antigravity key store (which keeps its switches there)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from mobaide.agent._env_writer import atomic_write

logger = logging.getLogger(__name__)


def load_settings(path: Path) -> dict[str, Any]:
    """The stored settings; a missing or corrupt file means every default."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("agent_settings.unreadable path=%s: %s", path, exc)
        return {}
    return raw if isinstance(raw, dict) else {}


def save_setting(path: Path, key: str, value: Any) -> None:
    """Write one key and keep the others, including keys a newer agent wrote."""
    settings = load_settings(path)
    settings[key] = value
    atomic_write(path, json.dumps(settings, indent=2) + "\n")
