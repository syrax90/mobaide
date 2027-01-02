"""Leave the account, but not the computer.

The relay sends ``agent_uninstall`` after the owner removed this agent from
their account. Nobody but an enrolled phone or a person at the computer may
delete the agent, so that message only unlinks it: the relay credentials and
the enrolled devices go, every other file stays, and the agent waits.

It must not pair again on its own. An agent without credentials normally asks
the relay for a pairing code at each start, and the relay could answer its own
code. The marker ``<prefix>/run/unlinked`` keeps it idle, also after a restart,
until a command at the computer that pairs (``show-qr``, ``pair-qr``,
``re-pair``) or the installer removes the marker.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from ..secure_channel.store import forget_devices, secure_channel_dir
from ._env_writer import blank_relay_credentials, env_path_for_prefix, parse_env_file
from .pairing_qr import clear_pending_pairing
from .updater import InstallLayout

UNLINKED_MARKER = Path("run") / "unlinked"
_POLL_SECONDS = 1.0

UNLINKED_TEXT = (
    "This computer was removed from its Mobaide account. The agent keeps its "
    "files and stays idle. To pair it again, run 'mobaide-agent show-qr' on "
    "this computer. To remove it, run 'mobaide-agent uninstall'."
)


def is_unlinked(prefix: Path) -> bool:
    return (prefix / UNLINKED_MARKER).exists()


def allow_pairing(prefix: Path) -> None:
    """A person at the computer wants to pair: a running idle agent starts to
    pair within a second. Idempotent."""
    (prefix / UNLINKED_MARKER).unlink(missing_ok=True)


def erase_link(prefix: Path, agent_id: str) -> bool:
    """Mark ``prefix`` as unlinked, and erase the credentials of ``agent_id``
    and the enrolled devices.

    False, with nothing written, when there is no env file or it holds the
    credentials of another agent. A ``re-pair`` whose restart failed leaves
    none, and this process still has to become idle and pairable.
    """
    env_file = env_path_for_prefix(prefix)
    if not env_file.exists():
        return False
    if parse_env_file(env_file).get("RELAY_AGENT_ID", "").strip() not in ("", agent_id):
        return False
    # The credentials last: after a crash or an error before that, the agent
    # dials the relay once more and gets the same answer.
    marker = prefix / UNLINKED_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    forget_devices(secure_channel_dir(prefix))
    blank_relay_credentials(env_file, clear_agent_id=True)
    clear_pending_pairing(InstallLayout(prefix=prefix))
    return True


async def wait_until_pairing_allowed(prefix: Path) -> None:
    while is_unlinked(prefix):
        await asyncio.sleep(_POLL_SECONDS)
