"""The secure channel state that one agent process holds."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from .noise import KeyPair
from .store import (
    DeviceList,
    SecureSettings,
    SecureStoreError,
    load_or_create_agent_key,
    secure_channel_dir,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SecureChannelState:
    agent_key: KeyPair
    devices: DeviceList
    directory: Path
    settings: SecureSettings


def load_secure_channel_state(state_prefix: Path) -> SecureChannelState | None:
    """Load the agent key, making it at the first start, and the device list.

    Also stores the default mode at the first start. Returns ``None`` when
    the files cannot be used. The agent then runs without the secure channel
    and says so in its log; it never makes a new key over one that it cannot
    read.
    """
    directory = secure_channel_dir(state_prefix)
    settings = SecureSettings(directory)
    try:
        settings.store_default_mode()
    except (SecureStoreError, OSError) as exc:
        # The agent is strict all the same; only an older version that a
        # rollback starts would not know it.
        logger.warning("secure_channel.default_mode_not_stored dir=%s: %s", directory, exc)
    try:
        agent_key = load_or_create_agent_key(directory)
        devices = DeviceList(directory)
        devices.all()
    except (SecureStoreError, OSError, ValueError) as exc:
        logger.error(
            "secure_channel.unavailable dir=%s: %s — this agent accepts no "
            "secure connection until the files can be read. To make a new key, "
            "run 'mobaide-agent key replace' on this computer",
            directory, exc,
        )
        return None
    return SecureChannelState(
        agent_key=agent_key,
        devices=devices,
        directory=directory,
        settings=settings,
    )
