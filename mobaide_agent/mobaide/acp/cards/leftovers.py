"""The folders that Antigravity leaves on the PC for the card server.

``agy`` writes a copy of the tool descriptions of each MCP server to
``<app data>/mcp/<server name>/`` and never removes it. The card server has a
name of its own in every chat, so each chat would leave a folder for good.

Only real folders whose whole name is that of a card server are removed, never
what a symbolic link points to.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path

from . import lend

logger = logging.getLogger(__name__)

# A folder this old belongs to no chat that still runs: an open chat gets a new
# one at each start of its agent process.
STALE_AFTER = 7 * 24 * 3600.0


def remove_card_folder(app_data_dir: Path, server: str) -> None:
    """Remove the folder of ``server``, whose chat has ended."""
    if lend.is_server_name(server):
        _remove(_mcp_dir(app_data_dir) / server)


def remove_stale_card_folders(app_data_dir: Path) -> None:
    """Remove the folders of chats that ended without :func:`remove_card_folder`
    (the PC lost power, the PC agent was killed)."""
    limit = time.time() - STALE_AFTER
    try:
        with os.scandir(_mcp_dir(app_data_dir)) as entries:
            stale = [
                Path(entry.path)
                for entry in entries
                if lend.is_server_name(entry.name)
                and entry.stat(follow_symlinks=False).st_mtime < limit
            ]
    except OSError:
        return
    for folder in stale:
        _remove(folder)


def _mcp_dir(app_data_dir: Path) -> Path:
    return app_data_dir / "mcp"


def _remove(folder: Path) -> None:
    try:
        # Refuses a symbolic link, and removes the ones inside unread.
        shutil.rmtree(folder)
    except FileNotFoundError:
        pass
    except OSError:
        logger.debug("cards.folder_not_removed path=%s", folder, exc_info=True)
