"""The agent's half of the release trial in ``<prefix>/run/release_state.json``.

``mobaide.launcher`` counts the failed starts of a new release and rolls it back
after 3 of them. The agent adds what the launcher cannot see: the release has run
well (``prove_release``), or, on Linux and macOS, the end that comes now was asked
for and is not a crash (``ReleaseStateFile.clear_pending``).

Only an installed agent has a ``ReleaseStateFile``: a source run shares the default
prefix with a real install and must not vouch for that release.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from mobaide.agent._env_writer import retry_while_in_use

logger = logging.getLogger(__name__)

# The same 10 minutes after which a run resets the crash-restart delay
# (mobaide.launcher.STABLE_RUN_SECONDS).
PROVEN_AFTER_SECONDS = 600.0


@dataclass
class ReleaseState:
    """Keep the fields in sync with ``mobaide.launcher.__main__._ReleaseState``,
    which explains them; the launcher is import-isolated."""

    version: str
    proven: bool = False
    failed_starts: int = 0
    pending: bool = False


class ReleaseStateFile:
    """The state file as the running release ``version`` may change it.

    It never touches the state of another version, and a failed write is reported
    and never raised. It does not make the folder: on macOS the self-uninstall
    deletes the files first and stops the agent last, and a late write must not
    bring them back.
    """

    def __init__(self, path: Path, version: str) -> None:
        self._path = path
        self._version = version
        # Reentrant: the stop signal handler can interrupt a write of the same thread.
        self._lock = threading.RLock()

    def clear_pending(self) -> bool:
        """Record that this process ends on request and not by a crash. False
        when the write failed.

        Never logs: the stop signal handler calls it, and the signal can arrive
        while the same thread holds the lock of the log queue.
        """
        with self._lock:
            state = self._read()
            if state is None or state.version != self._version or not state.pending:
                return True
            state.pending = False
            return self._write(state)

    def mark_proven(self) -> bool:
        """End the trial of this release. False when the write failed."""
        with self._lock:
            state = self._read()
            if state is not None and (state.version != self._version or state.proven):
                return True
            written = self._write(ReleaseState(self._version, proven=True))
        # After the lock, which a stop signal handler may wait for.
        if written:
            logger.info("release_state.proven version=%s", self._version)
        else:
            logger.warning("release_state.write_failed path=%s", self._path)
        return written

    def _read(self) -> ReleaseState | None:
        try:
            return ReleaseState(**json.loads(self._path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    def _write(self, state: ReleaseState) -> bool:
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        try:
            tmp.write_text(json.dumps(asdict(state)) + "\n", encoding="utf-8")
            retry_while_in_use(lambda: os.replace(tmp, self._path))
        except OSError:
            return False
        return True


async def prove_release(state_file: ReleaseStateFile) -> None:
    """Mark the release as proven once the server has run long enough; after a
    failed write, try again after the same time."""
    written = False
    while not written:
        await asyncio.sleep(PROVEN_AFTER_SECONDS)
        written = await asyncio.to_thread(state_file.mark_proven)
