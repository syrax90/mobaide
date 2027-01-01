"""The open chats on disk, so that a restart of the agent brings them back.

The coding agent keeps the conversation, and ``session/load`` opens it again.
Saved here is what only this agent knew: the id, folder, launch options,
settings in use, waiting messages, and whether a turn ran. Never saved: the
environment, tokens, hook settings, or the request that created the chat.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson

from mobaide.agent._env_writer import atomic_write, retry_while_in_use
from mobaide.core.antigravity_launcher import AntigravityOptions
from mobaide.core.claude_launcher import ClaudeOptions
from mobaide.core.codex_launcher import CodexOptions
from mobaide.core.copilot_launcher import CopilotOptions
from mobaide.core.cursor_launcher import CursorOptions
from mobaide.core.junie_launcher import JunieOptions
from mobaide.core.opencode_launcher import OpenCodeOptions
from mobaide.core.pi_launcher import PiOptions
from mobaide.voice.locking import FileLock

from . import normalize as nz

logger = logging.getLogger(__name__)

# One file per agent port under the state dir: a second agent that shares the
# state dir (a run from a source checkout) keeps its own chats.
RECORDS_DIR = "chat_sessions"
FORMAT_VERSION = 1
WRITE_INTERVAL = 1.0
# The pause after a write that failed.
WRITE_RETRY_SECONDS = 30.0
# While a turn runs, the file is stamped this often, so the next start knows
# how long the agent was away after a crash.
HEARTBEAT_SECONDS = 60.0
# An agent that restarts takes a moment to let go of the lock.
LOCK_WAIT_SECONDS = 3.0
# This many restarts in a row with no finished turn: the chat may be what
# brings the agent down, so it opens with no agent process.
RESTARTS_MAX = 3
# A chat that stayed open this long after a restart did not cause one.
RESTARTS_FORGET_SECONDS = 600.0
# An interrupted turn goes on by itself only after a restart this short.
CONTINUE_WITHIN_SECONDS = 3600.0
# Images of queued messages above this size (base64, per chat) are not saved;
# one message with images always fits.
QUEUE_IMAGES_B64_MAX = 4_000_000
# The attention reasons that outlive the agent process.
KEPT_ATTENTION = ("turn_finished", "turn_failed")
# How long the adapter of a crashed agent gets to exit by itself.
LEFTOVER_GRACE = 3.0

_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# The launch options that are saved, by agent kind. An option missing here is
# not restored: name each new one, unless it holds a secret. The worktree
# options are left out on purpose (the chat reopens in the folder it ran in),
# and so is the first message (it is saved with the queue).
_OPTIONS: dict[str, tuple[type, tuple[str, ...]]] = {
    "claude": (
        ClaudeOptions,
        (
            "plan_mode", "no_memory", "skip_permissions", "model", "effort", "fast_mode",
            "ultracode", "append_system_prompt", "debug", "focus_mode", "code_mode",
        ),
    ),
    "codex": (
        CodexOptions,
        ("model", "sandbox", "approval", "reasoning_effort", "full_auto", "auto_review"),
    ),
    "antigravity": (
        AntigravityOptions,
        ("model", "skip_permissions", "sandbox", "add_dirs", "auto_scan"),
    ),
    "opencode": (OpenCodeOptions, ("auto_approve", "code_mode")),
    "copilot": (CopilotOptions, ("allow_all", "sandbox", "fusion_tier", "auto_scan")),
    "cursor": (CursorOptions, ("force",)),
    "junie": (JunieOptions, ("plan_mode", "brave")),
    "pi": (PiOptions, ("code_mode",)),
}


def dump_options(kind: str, options: Any) -> dict[str, Any]:
    _, names = _OPTIONS[kind]
    return {name: getattr(options, name) for name in names} if options is not None else {}


def load_options(kind: str, saved: Mapping[str, Any]) -> Any:
    cls, names = _OPTIONS[kind]
    return cls(
        **{
            name: tuple(saved[name]) if isinstance(saved[name], list) else saved[name]
            for name in names
            if name in saved
        }
    )


@dataclass
class ChatRecord:
    """One open chat, as a later agent process needs it."""

    session_id: str
    kind: str
    cwd: str
    # Epoch seconds.
    created_at: float
    options: dict[str, Any] = field(default_factory=dict)
    kind_label: str | None = None
    project_name: str | None = None
    worktree_branch: str | None = None
    worktree_workspace: str | None = None
    chat_path_append: str | None = None
    # The chat gets the card tool (``SessionConfig.rich_answers``).
    rich_answers: bool = False
    attention_quiet_seconds: float | None = None
    title: str | None = None
    title_prefix: str | None = None
    acp_session_id: str | None = None
    # The coding agent has the conversation on its own disk.
    stored: bool = False
    # ``{value, option_id, category, required}`` of each setting in use.
    config: list[dict[str, Any]] = field(default_factory=list)
    # ``{text, images, mode, auto, mentions}`` of each waiting message.
    queue: list[dict[str, Any]] = field(default_factory=list)
    # ``{resets_at, limit_type}`` of a continue that waits for a usage limit.
    limit_wait: dict[str, Any] | None = None
    auto_continues: int = 0
    # A turn of this chat ran, and since when no agent process carries it on.
    running: bool = False
    cut_at: float | None = None
    # The turn waited for the user's answer.
    request_open: bool = False
    # The message of that turn, while the agent has no conversation stored yet.
    first_prompt: str | None = None
    # No turn ran, but work it left behind did.
    background: bool = False
    # The badge the chat still shows (``KEPT_ATTENTION``).
    attention: str | None = None
    # What an earlier restart cut (``turn`` | ``background`` | ``unsure``: a turn
    # that may have finished), until the chat goes on.
    interrupted: str | None = None
    # Restarts in a row with no finished turn.
    restarts: int = 0
    # The adapter process and its start time.
    adapter_pid: int | None = None
    adapter_started: float | None = None
    # The agent had no time to stop since the chat was last open.
    crashed: bool = False

    @property
    def cut(self) -> str | None:
        """What the restart cut (see ``interrupted``), or None."""
        if self.running:
            return "turn"
        return self.interrupted or ("background" if self.background else None)

    def created(self) -> datetime:
        return datetime.fromtimestamp(self.created_at, UTC)

    def to_json(self) -> dict[str, Any]:
        return dict(vars(self))

    @classmethod
    def from_json(cls, raw: Any) -> ChatRecord | None:
        """The record in ``raw``, or None when it is damaged."""
        if not isinstance(raw, dict):
            return None
        try:
            record = cls(**{name: raw[name] for name in cls.__dataclass_fields__ if name in raw})
            record.created()
            load_options(record.kind, record.options)
            return record if record._is_sound() else None
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError, OSError):
            return None

    def _is_sound(self) -> bool:
        texts = (
            self.kind_label, self.project_name, self.worktree_branch, self.worktree_workspace,
            self.chat_path_append, self.title, self.title_prefix, self.first_prompt,
        )
        return (
            _SESSION_ID.match(self.session_id) is not None
            and os.path.isabs(self.cwd)
            and all(text is None or isinstance(text, str) for text in texts)
            and isinstance(self.rich_answers, bool)
            and (self.acp_session_id is None or nz.is_valid_chat_resume_id(self.acp_session_id))
            and all(isinstance(entry["value"], str | bool) for entry in self.config)
            and all(isinstance(entry["text"], str) for entry in self.queue)
            and (self.limit_wait is None or isinstance(self.limit_wait["resets_at"], int | float))
            and self.attention in (None, *KEPT_ATTENTION)
            and isinstance(self.restarts, int)
            and isinstance(self.auto_continues, int)
        )


class ChatRecordStore:
    """Writes the records of the open chats and reads them back once, at the
    start. Used from the event loop; the file is touched in a thread of its own."""

    def __init__(self, state_dir: Path, *, port: int, agent_version: str) -> None:
        self._dir = state_dir / RECORDS_DIR
        self._path = self._dir / f"{port}.json"
        self._lock = FileLock(self._dir / f"{port}.lock")
        self._owner = {"prefix": os.path.realpath(state_dir), "port": port}
        self._agent_version = agent_version
        self._pool: ThreadPoolExecutor | None = None
        self._collect: Callable[[], list[ChatRecord]] = list
        # Read from the file, but not open again (or skipped) yet.
        self._waiting: dict[str, ChatRecord] = {}
        self._active = False
        self._failing = False
        self._frozen = False
        self._dirty = False
        self._written = b"[]"
        self._stamped = 0.0
        self._write_lock = asyncio.Lock()
        self._writer: asyncio.Task[None] | None = None
        self._heartbeat: asyncio.TimerHandle | None = None

    @property
    def working(self) -> bool:
        """Whether an open chat would come back after a restart now."""
        return self._active and not self._failing

    async def open(self, collect: Callable[[], list[ChatRecord]]) -> list[ChatRecord]:
        """Take the file for this process and return the chats in it.
        ``collect`` gives the records of the chats that are open now."""
        self._collect = collect
        self._frozen = False
        try:
            body = await self._in_thread(self._read)
        except OSError as exc:
            logger.warning("chat.records_unavailable path=%s: %s", self._path, exc)
            return []
        if body is None:
            # Another live agent uses this state dir and port: its chats are open there.
            logger.warning("chat.records_in_use path=%s", self._path)
            return []
        self._active = True
        records = self._parse(body)
        if body:
            self._written = b""
            self.changed()
        self._waiting = {record.session_id: record for record in records}
        return records

    def settle(self, session_id: str) -> None:
        """This chat of the file is open again, or it was skipped."""
        self._waiting.pop(session_id, None)
        self.changed()

    def changed(self) -> None:
        """An open chat changed: save it soon, at most once per ``WRITE_INTERVAL``."""
        if not self._active or self._frozen:
            return
        self._dirty = True
        if self._writer is None or self._writer.done():
            self._writer = asyncio.get_running_loop().create_task(
                self._write_until_clean(), name="chat-records"
            )

    async def flush(self) -> None:
        """Save now what changed."""
        await self._write()
        if self._dirty:
            # That write failed: try it again later.
            self.changed()

    async def freeze(self) -> None:
        """Save the chats as they are now and ignore what follows: stopping
        them for the end of the agent must not remove them."""
        await self._write(last=True)
        self._frozen = True
        if self._heartbeat is not None:
            self._heartbeat.cancel()

    async def close(self) -> None:
        self._frozen = True
        if self._writer is not None and not self._writer.done():
            self._writer.cancel()
        if self._heartbeat is not None:
            self._heartbeat.cancel()
        self._active = False
        await self._in_thread(self._lock.release)
        self._end_thread()

    async def discard(self) -> None:
        """Restoring is off: forget the chats an earlier run saved."""
        def remove() -> None:
            if not self._dir.is_dir() or not self._lock.try_acquire():
                return
            try:
                self._remove_unfinished()
                retry_while_in_use(lambda: self._path.unlink(missing_ok=True))
            finally:
                self._lock.release()

        try:
            await self._in_thread(remove)
        except OSError as exc:
            logger.warning("chat.records_not_removed path=%s: %s", self._path, exc)
        self._end_thread()

    def _end_thread(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False)

    async def _in_thread(self, call: Callable[[], Any]) -> Any:
        # Not the default pool: running terminal sessions hold its threads.
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chat-records")
        return await asyncio.get_running_loop().run_in_executor(self._pool, call)

    def _read(self) -> bytes | None:
        """The saved bytes (empty without a file), or None when another
        process holds the file."""
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        give_up = time.monotonic() + LOCK_WAIT_SECONDS
        while not self._lock.try_acquire():
            if time.monotonic() >= give_up:
                return None
            time.sleep(0.1)
        self._remove_unfinished()
        try:
            return retry_while_in_use(self._path.read_bytes)
        except FileNotFoundError:
            return b""

    def _remove_unfinished(self) -> None:
        """A write that a crash cut leaves its temp file, with the messages in
        it. Only for the holder of the lock: nobody else writes here."""
        for left in self._dir.glob(f"{self._path.name}.*.tmp"):
            try:
                left.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("chat.records_not_removed path=%s: %s", left, exc)

    def _parse(self, body: bytes) -> list[ChatRecord]:
        if not body:
            return []
        try:
            saved = orjson.loads(body)
        except ValueError:
            saved = None
        if (
            not isinstance(saved, dict)
            or saved.get("version") != FORMAT_VERSION
            or not isinstance(saved.get("chats"), list)
        ):
            logger.warning("chat.records_unreadable path=%s", self._path)
            return []
        if saved.get("owner") != self._owner:
            logger.warning("chat.records_foreign path=%s", self._path)
            return []
        alive_at = saved.get("alive_at")
        crashed = saved.get("stopped") is not True
        records: dict[str, ChatRecord] = {}
        for raw in saved["chats"]:
            record = ChatRecord.from_json(raw)
            if record is None:
                logger.warning("chat.restore_skipped reason=damaged_record")
                continue
            if record.running and record.cut_at is None and isinstance(alive_at, int | float):
                record.cut_at = float(alive_at)
            record.crashed = crashed or record.crashed is True
            records[record.session_id] = record
        return list(records.values())

    async def _write_until_clean(self) -> None:
        while self._dirty and not self._frozen:
            await self._write()
            await asyncio.sleep(WRITE_RETRY_SECONDS if self._failing else WRITE_INTERVAL)

    async def _write(self, *, last: bool = False) -> None:
        async with self._write_lock:
            if not self._active or self._frozen:
                return
            self._dirty = False
            # Before the first await: a chat that stops now must stay in the file.
            self._frozen = last
            try:
                await self._save(last)
            except Exception as exc:
                # Never raised: it would break off the stop of the agent.
                if not self._failing:
                    logger.warning(
                        "chat.records_not_saved path=%s: %s",
                        self._path,
                        exc,
                        exc_info=not isinstance(exc, OSError),
                    )
                self._failing = True
                self._dirty = True
                self._written = b""
            else:
                self._failing = False

    async def _save(self, last: bool) -> None:
        records = dict(self._waiting)
        records.update((record.session_id, record) for record in self._collect())
        chats = orjson.dumps([record.to_json() for record in records.values()])
        running = any(record.running for record in records.values())
        now = time.time()
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            self._heartbeat = None
        if running and not last:
            self._heartbeat = asyncio.get_running_loop().call_later(
                HEARTBEAT_SECONDS, self.changed
            )
        stale = running and (last or now - self._stamped >= HEARTBEAT_SECONDS - 1)
        if chats == self._written and not stale:
            return
        head = orjson.dumps(
            {
                "version": FORMAT_VERSION,
                "owner": self._owner,
                "agent_version": self._agent_version,
                "saved_at": now,
                "alive_at": now,
                # The agent stopped by itself, and its chats with it.
                "stopped": last,
            }
        )
        content = (head[:-1] + b',"chats":' + chats + b"}").decode()
        await self._in_thread(lambda: atomic_write(self._path, content, mode=0o600))
        self._written = chats
        self._stamped = now


def process_started_at(pid: int) -> float | None:
    import psutil

    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return None


def end_leftover_adapter(pid: int, started_at: float) -> None:
    """Blocking. End the adapter of a crashed agent before the chat opens again.

    Most adapters exit once their input closes, but two processes must never
    write one conversation, so one that stays is killed. The start time tells
    it from a later process with the same id."""
    import psutil

    try:
        adapter = psutil.Process(pid)
        if abs(adapter.create_time() - started_at) > 1.0:
            return
        family = [*adapter.children(recursive=True), adapter]
    except psutil.Error:
        return
    _, alive = psutil.wait_procs(family, timeout=LEFTOVER_GRACE)
    if not alive:
        return
    logger.warning("chat.leftover_adapter_killed pid=%s processes=%d", pid, len(alive))
    for process in alive:
        try:
            process.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=LEFTOVER_GRACE)
