"""Ask the running agent process to exit with the restart exit code.

``EXIT_RESTART_REQUESTED`` asks the supervisor for a restart at once. Other
non-zero codes count as a crash (on Windows ``mobaide.launcher`` waits before
the restart), and 0 is a stop on Linux and Windows. A bare ``sys.exit(75)``
does not reach the supervisor from every context the updater runs in:

* during lifespan startup, uvicorn catches the ``SystemExit`` and exits with
  its own ``STARTUP_FAILURE`` code (3) instead;
* in a FastAPI ``BackgroundTask``, the call runs in a worker thread and
  uvicorn logs the ``SystemExit`` and keeps serving.

``request_restart`` records the code and tells the bound uvicorn server to
shut down gracefully; ``mobaide.__main__._run_agent`` exits with the recorded
code once the server returns. A daemon watchdog hard-exits with the same code
if the graceful shutdown hangs, so the supervisor always sees the restart.
It also tells the launcher that this end is no failed start
(``mobaide.agent.release_state``).
Without a bound server (the CLI verbs, tests) it falls back to ``sys.exit``.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any

from .release_state import ReleaseStateFile
from .updater import EXIT_RESTART_REQUESTED

logger = logging.getLogger(__name__)

_WATCHDOG_SECONDS = 60.0

_lock = threading.Lock()
_server: Any | None = None
_release_state: ReleaseStateFile | None = None
_requested_code: int | None = None


def bind_server(
    server: Any | None, release_state: ReleaseStateFile | None = None
) -> None:
    """Register the uvicorn ``Server`` that ``request_restart`` stops, and the
    release state of an installed agent."""
    global _server, _release_state
    with _lock:
        _server = server
        _release_state = release_state


def requested_exit_code() -> int | None:
    """The exit code a ``request_restart`` call asked for, else ``None``."""
    return _requested_code


def restart_requested() -> bool:
    return _requested_code is not None


def request_restart(code: int = EXIT_RESTART_REQUESTED) -> None:
    """Stop the agent so that the process exits with ``code``.

    Safe to call from the event loop or from a worker thread, and more than
    once: only the first call arms the watchdog.
    """
    global _requested_code
    with _lock:
        server = _server
        release_state = _release_state
        first = _requested_code is None
        if first:
            _requested_code = code
    if server is None:
        sys.exit(code)
    if not first:
        return
    logger.info("agent.restart_requested exit_code=%d", code)
    # Now, not at the end of the shutdown: the watchdog can cut that short.
    if release_state is not None and not release_state.clear_pending():
        logger.warning("agent.restart_not_recorded: the launcher may count a failed start")
    server.should_exit = True
    watchdog = threading.Timer(_WATCHDOG_SECONDS, _force_exit, args=(code,))
    watchdog.daemon = True
    watchdog.start()


def _force_exit(code: int) -> None:
    try:
        sys.stderr.write(
            f"mobaide-agent: graceful shutdown did not finish in "
            f"{_WATCHDOG_SECONDS:.0f}s; exiting with {code} for the restart.\n"
        )
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code)

