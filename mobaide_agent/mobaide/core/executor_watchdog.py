"""The agent's default thread pool, and a watchdog that reports when it starves.

The event loop's default executor runs every ``run_in_executor(None, ...)`` and
``asyncio.to_thread`` job: keystroke writes and stops on the thread PTY path,
git, health, version and voice cleanup. On the thread PTY path each terminal
session also parks one of its threads in a blocking read. Python sizes the
pool ``min(32, CPUs + 4)``, so idle sessions could hold every thread and stall
everything else.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import FrameType

logger = logging.getLogger(__name__)

# Threads on top of ``max_sessions``: thread-path readers never take more than
# ``max_sessions``, so at least this many stay free for every other job.
DEFAULT_EXECUTOR_HEADROOM = 16

THREAD_NAME_PREFIX = "mobaide-default"

PROBE_INTERVAL_SECONDS = 30.0
STARVED_AFTER_SECONDS = 2.0
STARVED_LOG_INTERVAL_SECONDS = 300.0

# Frames per thread in the starved report, innermost first.
_STACK_FRAMES = 4
# Pool and thread plumbing below the job itself; the report skips it.
_POOL_FRAMES = (os.path.join("concurrent", "futures", "thread.py"), "threading.py")


def install_default_executor(loop: asyncio.AbstractEventLoop, max_sessions: int) -> int:
    """Give ``loop`` a default executor sized for ``max_sessions``; return its size.

    Threads start on demand, so the size costs nothing while the pool is idle.
    """
    size = max(max_sessions, 0) + DEFAULT_EXECUTOR_HEADROOM
    loop.set_default_executor(
        ThreadPoolExecutor(max_workers=size, thread_name_prefix=THREAD_NAME_PREFIX),
    )
    return size


def pool_thread_stacks(prefix: str = THREAD_NAME_PREFIX) -> str:
    """What the pool's threads run: ``<count>x file:line function < ...`` per
    distinct stack, most common first.

    Names and line numbers only: no locals, arguments or data.
    """
    frames = sys._current_frames()
    stacks: collections.Counter[str] = collections.Counter()
    for thread in threading.enumerate():
        if thread.ident is None or not thread.name.startswith(prefix):
            continue
        frame = frames.get(thread.ident)
        if frame is not None:
            stacks[_stack_summary(frame)] += 1
    return "; ".join(f"{count}x {stack}" for stack, count in stacks.most_common())


def _stack_summary(frame: FrameType | None) -> str:
    parts: list[str] = []
    while frame is not None and len(parts) < _STACK_FRAMES:
        code = frame.f_code
        if not code.co_filename.endswith(_POOL_FRAMES):
            parts.append(f"{os.path.basename(code.co_filename)}:{frame.f_lineno} {code.co_name}")
        frame = frame.f_back
    return " < ".join(parts) or "idle"


def _noop() -> None:
    return None


class ExecutorWatchdog:
    """Sends a no-op to the default executor now and then, and logs when it
    waits for a thread.

    At most one probe is in flight. ``executor.starved`` is logged at most once
    per ``log_interval``; ``executor.recovered`` follows once that probe runs.
    """

    def __init__(
        self,
        pool_size: int,
        *,
        interval: float = PROBE_INTERVAL_SECONDS,
        threshold: float = STARVED_AFTER_SECONDS,
        log_interval: float = STARVED_LOG_INTERVAL_SECONDS,
    ) -> None:
        self._pool_size = pool_size
        self._interval = interval
        self._threshold = threshold
        self._log_interval = log_interval
        self._last_report: float | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="executor-watchdog")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        await asyncio.wait({task})

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(self._interval)
            started = loop.time()
            try:
                probe = loop.run_in_executor(None, _noop)
            except RuntimeError:
                # The executor is shut down: the loop is closing.
                return
            # Not ``asyncio.wait_for``: on timeout it would cancel the probe,
            # and the probe's late finish is what says the pool recovered.
            done, _ = await asyncio.wait({probe}, timeout=self._threshold)
            if done:
                continue
            reported = self._report_starved(loop.time() - started)
            await asyncio.wait({probe})
            if reported:
                logger.info("executor.recovered waited_s=%.1f", loop.time() - started)

    def _report_starved(self, waited: float) -> bool:
        now = time.monotonic()
        if self._last_report is not None and now - self._last_report < self._log_interval:
            return False
        self._last_report = now
        logger.warning(
            "executor.starved waited_s=%.1f pool_size=%d threads=%s",
            waited,
            self._pool_size,
            pool_thread_stacks(),
        )
        return True
