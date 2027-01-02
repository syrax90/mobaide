"""Chat sessions driven end to end against the scripted fake ACP agent
(``mobaide/acp/fake_agent.py``, a real subprocess): start, prompts, the
message queue, cancel, permission and form requests, config changes, a
crash with restart, a sandbox mode that every Restart must apply again,
a new conversation in the same chat (``new_conversation`` and ``/clear``),
a fork of the chat into a new one (whole, or up to a chosen answer),
opening a stored session, the adapter install on first
use, Send now (steering), command output (and how often it is re-sent),
signing in from the chat (``sign_in`` and ``/login``),
turns that another app on the PC runs in a shared Codex session (a Stop it
never answers, a turn already running when the chat opens), Codex's async
questions (a card that does not hold the turn), extra folders
(``additionalDirectories``), the ``show_card`` tool server lent with the
session (``mcpServers``), the Antigravity model name resolved into the
session's options, Antigravity's "conversation already open" lock,
Cursor's own requests (questions, a plan to accept or to start, tasks), and
Claude Code's hooks in a Claude chat (work a turn leaves behind, turns the
agent starts by itself), and the limits of the account's plan.

``TimelineMirror`` keeps what a chat client keeps, applied from the
session's ``'a'`` frames the way the clients do it: a new epoch or a gap
sends ``sync`` and waits for the snapshot.
"""
from __future__ import annotations

import asyncio
import functools
import itertools
import os
import re
import sys
import threading
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import orjson
import psutil
import pytest

from mobaide.acp import fork as fk
from mobaide.acp import junie_transcript
from mobaide.acp import session as session_mod
from mobaide.acp import signin
from mobaide.acp.agents import (
    CODEX_ADAPTER,
    CODEX_ERROR_HINTS,
    FAKE_SIGNED_OUT_ENV,
    JUNIE_BRAVE_OPTION,
    JUNIE_ERROR_HINTS,
    JUNIE_PLAN_REVIEW_PREFIX,
    PI_SIGN_IN_PROMPT,
    ChatLaunchPlan,
    ConfigIntent,
    CopilotChatSpec,
    antigravity_sign_in_methods,
    build_chat_agents,
    claude_sign_in_methods,
    codex_config_intents,
    codex_sign_in_methods,
    copilot_sign_in_methods,
    cursor_sign_in_methods,
    fake_agent_argv,
    pi_sign_in_methods,
    resolve_antigravity_config,
)
from mobaide.acp.cards import checker as card_checker
from mobaide.acp.cards import forms as card_forms
from mobaide.acp.cards import lend as card_lend
from mobaide.acp.cards.checker import check_show_card
from mobaide.acp.cards.leftovers import remove_card_folder
from mobaide.acp.fake_agent import CARD_ALL_BLOCKS, CARD_FORM, CARD_UNKNOWN_BLOCK
from mobaide.acp.fork import STALE_POINT, answer_fingerprint
from mobaide.acp.install import AdapterInstallError
from mobaide.acp.presence import ConversationPresence
from mobaide.acp.rpc import AcpConnection, AcpRpcError
from mobaide.acp.session import ChatSession
from mobaide.acp.wake import (
    COPILOT_CLIENT_META,
    COPILOT_USER_CLIENT_META,
    OPENCODE_CHILD_META,
    OPENCODE_CLIENT_META,
)
from mobaide.core import cli_launcher
from mobaide.core.antigravity_auth import GEMINI_AUTH_METHOD, GEMINI_KEY_ENV, AcpKeyAuth
from mobaide.core.antigravity_launcher import AntigravityLauncher, AntigravityOptions
from mobaide.core.attention_dedupe import SharedTurnDedupe, real_cwd
from mobaide.core.attention_gate import AttentionGate, HookKind
from mobaide.core.claude_launcher import ClaudeLauncher, ClaudeOptions
from mobaide.core.cli_launcher import AdHocLaunch
from mobaide.core.codex_launcher import CodexLauncher, CodexOptions
from mobaide.core.copilot_launcher import CopilotLauncher, CopilotOptions
from mobaide.core.cursor_launcher import CursorLauncher, CursorOptions
from mobaide.core.hook_settings import chat_hook_settings
from mobaide.core.junie_launcher import JunieLauncher, JunieOptions
from mobaide.core.models import SessionConfig, SessionKind, SessionState
from mobaide.core.opencode_launcher import OpenCodeLauncher, OpenCodeOptions
from mobaide.core.pi_launcher import PiLauncher, PiOptions
from mobaide.core.session_manager import SessionManager
from tests.conftest import skip_if_not_linux

pytestmark = pytest.mark.timeout(60)

PNG_B64 = "iVBORw0KGgo="

# A bare agent without ``loadSession``: a restart opens a new session. The
# prompt text picks the reply: ``crash`` exits, ``hang`` streams one chunk and
# never answers (``session/cancel`` included), ``order`` streams agent text
# around a thought, anything else is echoed.
MINI_AGENT = r"""
import json, sys

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(kind, text):
    send({"method": "session/update", "params": {"sessionId": "mini", "update": {
        "sessionUpdate": kind, "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "mini"}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "crash":
            sys.exit(3)
        if text == "hang":
            update("agent_message_chunk", "Working")
            continue
        if text == "order":
            update("agent_message_chunk", "Before.")
            update("agent_thought_chunk", "Thinking.")
            update("agent_message_chunk", "After.")
        else:
            update("agent_message_chunk", "echo " + text)
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
MINI_AGENT_ARGV = [sys.executable, "-c", MINI_AGENT]

# Advertises fork and answers a prompt with "Done.", then sends one more
# agent message 0.2 s after the turn ended.
LATE_CHUNK_AGENT = r"""
import json, sys, time

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def chunk(mid, text):
    send({"method": "session/update", "params": {"sessionId": "late-chunk", "update": {
        "sessionUpdate": "agent_message_chunk", "messageId": mid, "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {
            "loadSession": True, "sessionCapabilities": {"fork": {}, "close": {}}}}
    elif method == "session/new":
        result = {"sessionId": "late-chunk"}
    elif method == "session/prompt":
        chunk("m1", "Done.")
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        time.sleep(0.2)
        chunk("m2", "One more thing.")
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
LATE_CHUNK_AGENT_ARGV = [sys.executable, "-c", LATE_CHUNK_AGENT]

# Lists its own ``clear`` command after ``session/new``; a prompt is echoed.
OWN_CLEAR_AGENT = r"""
import json, sys

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "own-clear"}})
        send({"method": "session/update", "params": {"sessionId": "own-clear", "update": {
            "sessionUpdate": "available_commands_update",
            "availableCommands": [{"name": "clear", "description": "Clear the history"}]}}})
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        send({"method": "session/update", "params": {"sessionId": "own-clear", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}}}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
"""
OWN_CLEAR_AGENT_ARGV = [sys.executable, "-c", OWN_CLEAR_AGENT]

# Logs every method it gets to the file named by argv[1]. Advertises
# ``session/close`` and steering; a prompt streams "Working" and is answered
# only by ``session/cancel``; ``_session/steering`` is never answered.
LOGGING_AGENT = r"""
import json, sys
log = open(sys.argv[1], "a", encoding="utf-8")
pending = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        continue
    log.write(method + "\n")
    log.flush()
    if method == "session/cancel":
        if pending is not None:
            send({"id": pending, "result": {"stopReason": "cancelled"}})
            pending = None
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "_meta": {"steering": {"supported": True}},
                  "agentCapabilities": {"sessionCapabilities": {"close": {}}}}
    elif method == "session/new":
        result = {"sessionId": "logged"}
    elif method == "session/prompt":
        send({"method": "session/update", "params": {"sessionId": "logged", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Working"}}}})
        pending = msg["id"]
        continue
    elif method == "_session/steering":
        continue
    elif method == "session/close":
        result = {}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _logging_agent(log) -> list[str]:
    return [sys.executable, "-c", LOGGING_AGENT, str(log)]


def _methods(log) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# A Codex-like agent on a shared app-server. Prompt ``external`` is answered,
# then another app's turn starts and never ends; ``session/cancel`` is ignored.
# ``--busy-at-start``: that turn runs at open and ends 1 s later.
SHARED_HOST_AGENT = r"""
import json, sys, threading, time
lock = threading.Lock()

def send(message):
    with lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()

def thread_status(kind):
    send({"method": "session/update", "params": {"sessionId": "shared", "update": {
        "sessionUpdate": "session_info_update", "_meta": {"codex": {"threadStatus": {"type": kind}}}}}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        if "--busy-at-start" in sys.argv:
            thread_status("active")
            threading.Timer(1.0, thread_status, ("idle",)).start()
        result = {"sessionId": "shared"}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        send({"method": "session/update", "params": {"sessionId": "shared", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}}}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        if text == "external":
            time.sleep(0.2)
            thread_status("active")
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
SHARED_HOST_AGENT_ARGV = [sys.executable, "-c", SHARED_HOST_AGENT]

# Streams command output as terminal ``_meta`` the way codex-acp does. The
# prompt picks the script: ``retitle`` runs one command whose output arrives
# in chunks 0.1 s apart, one of them with a new title; ``interleave`` runs
# three commands whose output chunks alternate (a, b, a, c).
CONSOLE_AGENT = r"""
import json, sys, time

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(body, pause):
    send({"method": "session/update", "params": {"sessionId": "console", "update": body}})
    time.sleep(pause)

def start(tool, pause=0.0):
    update({"sessionUpdate": "tool_call", "toolCallId": tool, "title": tool, "kind": "execute",
            "status": "in_progress", "content": [{"type": "terminal", "terminalId": tool}]}, pause)

def output(tool, data, pause=0.0, **fields):
    update({"sessionUpdate": "tool_call_update", "toolCallId": tool, **fields,
            "_meta": {"terminal_output_delta": {"terminal_id": tool, "data": data}}}, pause)

def finish(tool, data):
    update({"sessionUpdate": "tool_call_update", "toolCallId": tool, "status": "completed",
            "_meta": {"terminal_output_delta": {"terminal_id": tool, "data": data},
                      "terminal_exit": {"terminal_id": tool, "exit_code": 0, "signal": None}}}, 0.0)

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "console"}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "retitle":
            start("make", pause=0.1)
            for n in range(3):
                output("make", f"line {n}\n", pause=0.1)
            output("make", "line 3\n", pause=0.1, title="make test")
            for n in range(4, 7):
                output("make", f"line {n}\n", pause=0.1)
            finish("make", "done\n")
        elif text == "interleave":
            start("a")
            output("a", "a1\n")
            start("b")
            output("b", "b1\n")
            output("a", "a2\n")
            start("c")
            output("c", "c1\n")
            finish("a", "a3\n")
            finish("b", "b2\n")
            finish("c", "c2\n")
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
CONSOLE_AGENT_ARGV = [sys.executable, "-c", CONSOLE_AGENT]

# A Codex-like sandbox ``mode`` that starts at ``agent``. While the file named
# by argv[1] exists, ``session/set_config_option`` is refused. The prompt
# ``crash`` exits; anything else is echoed.
SANDBOX_AGENT = r"""
import json, os, sys
refuse = sys.argv[1]
mode = "agent"

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def config():
    return [{"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": mode,
             "options": [{"value": "read-only", "name": "Read-only"}, {"value": "agent", "name": "Agent"}]}]

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "sandbox", "configOptions": config()}
    elif method == "session/set_config_option":
        if os.path.exists(refuse):
            send({"id": msg["id"], "error": {"code": -32603, "message": "Sandbox unavailable"}})
            continue
        mode = msg["params"]["value"]
        result = {"configOptions": config()}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "crash":
            sys.exit(3)
        send({"method": "session/update", "params": {"sessionId": "sandbox", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}}}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _sandbox_agent(refuse) -> list[str]:
    return [sys.executable, "-c", SANDBOX_AGENT, str(refuse)]


# Advertises steering. The prompt ``work`` streams "Working" and waits;
# ``_session/steering`` ends that turn at once and is refused only after the
# file named by argv[1] exists. Any other prompt is echoed.
LATE_STEER_AGENT = r"""
import json, os, sys, threading, time
release = sys.argv[1]
lock = threading.Lock()
pending = None

def send(message):
    with lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()

def chunk(text):
    send({"method": "session/update", "params": {"sessionId": "late", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})

def refuse_when_released(steer_id):
    while not os.path.exists(release):
        time.sleep(0.02)
    send({"id": steer_id, "error": {"code": -32603, "message": "No turn to steer"}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "_meta": {"steering": {"supported": True}}, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "late"}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "work":
            chunk("Working")
            pending = msg["id"]
            continue
        chunk("echo " + text)
        result = {"stopReason": "end_turn"}
    elif method == "_session/steering":
        send({"id": pending, "result": {"stopReason": "end_turn"}})
        pending = None
        threading.Thread(target=refuse_when_released, args=(msg["id"],), daemon=True).start()
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _late_steer_agent(release) -> list[str]:
    return [sys.executable, "-c", LATE_STEER_AGENT, str(release)]


class FakeTrust:
    """A ``WorkspaceTrust`` held in memory. ``records=False`` is a folder too
    broad to record (home, a root): ``grant`` saves nothing and says so."""

    prompt_title = "Trust this folder?"
    prompt_text = "Its settings can run commands."

    def __init__(
        self,
        trusted: bool = False,
        grant_error: Exception | None = None,
        records: bool = True,
    ) -> None:
        self.trusted = trusted
        self.grant_error = grant_error
        self.records = records
        self.grants = 0

    def is_trusted(self) -> bool:
        return self.trusted

    def grant(self) -> bool:
        self.grants += 1
        if self.grant_error is not None:
            raise self.grant_error
        if self.records:
            self.trusted = True
        return self.records


def _fake_agent_pids() -> set[int]:
    pids: set[int] = set()
    for proc in psutil.Process().children(recursive=True):
        try:
            if any(part.endswith("fake_agent.py") for part in proc.cmdline()):
                pids.add(proc.pid)
        except psutil.Error:
            continue
    return pids


class TimelineMirror:
    def __init__(self, session: ChatSession) -> None:
        self.session = session
        self.frames: list[dict[str, Any]] = []
        self.items: dict[str, dict[str, Any]] = {}
        self.state: dict[str, Any] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.attention: list[str | None] = []
        self.session_events: list[str] = []
        self.epoch: str | None = None
        self.seq = 0
        self._waiting_snapshot = False
        self._ids = itertools.count(1)

    @property
    def status(self) -> str | None:
        return self.state.get("status")

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [item for item in self.items.values() if item["type"] == kind]

    def texts(self, kind: str) -> list[str]:
        return [item.get("text", "") for item in self.of_type(kind)]

    async def until(self, predicate: Callable[[], bool], timeout: float = 20.0) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not predicate():
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise AssertionError(
                    f"timed out; state={self.state!r} items={list(self.items.values())!r}"
                )
            try:
                event = await asyncio.wait_for(self.session.event_queue.get(), remaining)
            except TimeoutError:
                continue
            await self._on_event(event)

    async def command(self, op: str, **fields: Any) -> dict[str, Any]:
        cmd_id = f"cmd-{next(self._ids)}"
        await self.session.handle_command(orjson.dumps({"id": cmd_id, "op": op, **fields}))
        await self.until(lambda: cmd_id in self.results)
        return self.results[cmd_id]

    async def _on_event(self, event) -> None:
        self.session_events.append(event.event_type)
        if event.event_type == "attention":
            self.attention.append(event.attention)
        if event.event_type != "chat":
            return
        frame = orjson.loads(event.data)
        self.frames.append(frame)
        if self._apply(frame):
            await self.session.handle_command(b'{"op": "sync"}')

    def _apply(self, frame: dict[str, Any]) -> bool:
        kind = frame["t"]
        if kind == "result":
            self.results[frame["id"]] = frame
            return False
        if kind == "snapshot":
            self._waiting_snapshot = False
            self.epoch, self.seq = frame["epoch"], frame["seq"]
            self.state = dict(frame["state"])
            self.items = {item["id"]: item for item in frame["items"]}
            return False
        if self._waiting_snapshot:
            return False
        if frame["epoch"] != self.epoch:
            self._waiting_snapshot = True
            return True
        for ev in frame["events"]:
            if ev["seq"] <= self.seq:
                continue
            if ev["seq"] != self.seq + 1:
                self._waiting_snapshot = True
                return True
            if ev["type"] == "item":
                self.items[ev["item"]["id"]] = ev["item"]
            elif ev["type"] == "append":
                item = self.items[ev["id"]]
                item["text"] = (item.get("text") or "") + ev["text"]
            elif ev["type"] == "remove":
                self.items.pop(ev["id"], None)
            elif ev["type"] == "state":
                self.state.update(ev["patch"])
            self.seq = ev["seq"]
        return False


@pytest.fixture
async def open_chat(tmp_path):
    sessions: list[ChatSession] = []

    async def open_(
        load_session_id: str | None = None,
        argv: list[str] | None = None,
        settle: bool = True,
        kind: SessionKind = SessionKind.CLAUDE,
        attention_dedupe: SharedTurnDedupe | None = None,
        fork_opener: Callable[..., Awaitable[dict[str, Any]]] | None = None,
        fork_answer: str | None = None,
        title_prefix: str | None = None,
        cards_allowed: Callable[[], bool] | None = None,
        card_form: card_forms.CardForm | None = card_forms.CLAUDE,
        **plan_fields: Any,
    ) -> TimelineMirror:
        config = SessionConfig(
            session_id=f"chat-{len(sessions) + 1}",
            command=[],
            cwd=str(tmp_path),
            ui="chat",
            kind=kind,
            chat_fork_answer=fork_answer,
            chat_title_prefix=title_prefix,
        )
        plan = ChatLaunchPlan(
            argv=argv or fake_agent_argv(),
            env=dict(os.environ),
            cwd=str(tmp_path),
            card_form=card_form,
            **plan_fields,
        )
        session = ChatSession(
            config,
            plan,
            agent_title="Claude Code",
            load_session_id=load_session_id,
            attention_dedupe=attention_dedupe,
            fork_opener=fork_opener,
            cards_allowed=cards_allowed,
        )
        sessions.append(session)
        await session.start()
        mirror = TimelineMirror(session)
        if settle:
            await mirror.until(
                lambda: mirror.status in ("ready", "error") or bool(mirror.state.get("requests"))
            )
        return mirror

    yield open_
    for session in sessions:
        await session.stop(force=True)


def _turn_done(m: TimelineMirror, agent_text: str) -> Callable[[], bool]:
    return lambda: m.status == "ready" and agent_text in m.texts("agent")


def _asked(frames: list[dict[str, Any]]) -> bool:
    """Whether any of ``frames`` shows a pending request to the user."""
    for frame in frames:
        if frame["t"] == "snapshot" and frame["state"].get("requests"):
            return True
        if frame["t"] == "events" and any(
            ev["type"] == "state" and ev["patch"].get("requests") for ev in frame["events"]
        ):
            return True
    return False


class TestStart:
    async def test_bootstrap_reports_agent_config_and_commands(self, open_chat, tmp_path):
        m = await open_chat()

        assert m.state["agent"] == {"name": "fake-acp-agent", "title": "Fake Agent", "version": "1.0.0"}
        assert m.state["prompt_caps"] == {"image": True, "mentions": True}
        assert m.state["cwd"] == str(tmp_path)
        assert isinstance(m.state["acp_session_id"], str) and m.state["acp_session_id"]
        assert [o["id"] for o in m.state["config"]] == ["mode", "model", "effort", "fast"]
        await m.until(lambda: "review" in [c["name"] for c in m.state.get("commands") or []])
        assert [c["name"] for c in m.state["commands"]] == ["review", "test", "compact", "clear"]

        info = m.session.to_info()
        assert info.ui == "chat"
        assert info.state == SessionState.RUNNING
        assert info.pid is not None

    async def test_initial_config_and_prompt_are_applied(self, open_chat):
        m = await open_chat(
            initial_config=[
                ConfigIntent("plan", category="mode"),
                ConfigIntent("fast", category="model"),
                ConfigIntent(True, option_id="fast"),
                ConfigIntent("turbo", category="thought_level"),
            ],
            initial_prompt="hello there",
        )

        await m.until(_turn_done(m, "You said: hello there"))
        values = {o["id"]: o["value"] for o in m.state["config"]}
        assert values == {"mode": "plan", "model": "fast", "effort": "high", "fast": True}
        assert m.texts("user") == ["hello there"]

    async def test_a_required_mode_the_agent_does_not_offer_fails_the_start(self, open_chat):
        m = await open_chat(
            initial_config=[ConfigIntent("no-such-mode", category="mode", required=True)]
        )
        await m.until(lambda: m.status == "error")

        message = "Could not set the no-such-mode mode, so the session did not start"
        assert message in m.state["error"]

    async def test_load_opens_a_stored_session_with_its_history(self, open_chat):
        m = await open_chat(load_session_id="external-1111", initial_prompt="not sent on load")
        await m.until(lambda: m.state.get("title") == "Earlier session")

        assert m.status == "ready"
        assert m.state["acp_session_id"] == "external-1111"
        assert m.session.acp_session_id == "external-1111"
        assert m.texts("user") == ["Can you check the login handler?"]
        assert m.texts("agent") == ["Sure — I read the handler and fixed the null check."]
        tool = m.items["replay-edit"]
        assert (tool["kind"], tool["status"]) == ("edit", "completed")
        diff = tool["content"][0]
        assert (diff["type"], diff["added"], diff["removed"]) == ("diff", 1, 1)

    async def test_replayed_tools_go_out_with_the_rest_of_the_history(
        self, open_chat, monkeypatch
    ):
        """A finished tool is sent at once during a turn, but not while a
        stored session replays: there it waits for the batch. The batching
        timer never fires here, so only an urgent send splits the frames."""
        monkeypatch.setattr(
            session_mod,
            "ChatTimeline",
            functools.partial(session_mod.ChatTimeline, flush_interval=3600.0),
        )
        m = await open_chat(load_session_id="external-1111")

        carrying = [
            f
            for f in m.frames
            if f["t"] == "events"
            and any(ev["type"] == "item" and ev["item"]["id"] == "replay-edit" for ev in f["events"])
        ]
        assert len(carrying) == 1
        events = carrying[0]["events"]
        assert [ev["item"]["type"] for ev in events if ev["type"] == "item"] == ["user", "agent", "tool"]
        # The title is replayed after the tool, so it shares the tool's frame
        # only when the tool was not sent on its own.
        assert any(
            ev["type"] == "state" and ev["patch"].get("title") == "Earlier session" for ev in events
        )


    async def test_agent_process_runs_outside_the_session_folder(self, open_chat, tmp_path):
        home = tmp_path / "home"
        home.mkdir()

        m = await open_chat(process_cwd=str(home))

        assert os.path.realpath(psutil.Process(m.session.pid).cwd()) == os.path.realpath(home)
        assert m.state["cwd"] == str(tmp_path)


class TestFolderTrust:
    async def _answer(self, m: TimelineMirror, option_id: str) -> None:
        request = m.state["requests"][0]
        result = await m.command("respond", request_id=request["id"], option_id=option_id)
        assert result["ok"] is True

    async def test_untrusted_folder_is_asked_about_before_the_session_opens(
        self, open_chat, tmp_path
    ):
        trust = FakeTrust()
        m = await open_chat(trust=trust)
        await m.until(lambda: "awaiting_permission" in m.attention)

        request = m.state["requests"][0]
        assert request["kind"] == "permission"
        assert request["tool_call_id"] is None
        assert (request["title"], request["subtitle"]) == ("Trust this folder?", str(tmp_path))
        assert request["content"] == [{"type": "text", "text": "Its settings can run commands."}]
        assert [o["id"] for o in request["options"]] == ["trust", "decline"]
        assert m.status == "starting"
        assert m.state.get("acp_session_id") is None

        await self._answer(m, "trust")
        await m.until(lambda: m.status == "ready")

        assert trust.grants == 1
        assert m.state["requests"] == []
        assert m.state["acp_session_id"]
        assert m.session.to_info().attention is None

    async def test_decline_fails_the_start_and_restart_asks_again(self, open_chat):
        trust = FakeTrust()
        m = await open_chat(trust=trust)

        await self._answer(m, "decline")
        await m.until(lambda: m.status == "error")

        message = "The folder is not trusted, so the session did not start. Use Restart to choose again."
        assert m.state["error"] == message
        assert m.texts("error") == [message]
        assert trust.grants == 0
        assert m.state.get("acp_session_id") is None
        refused = await m.command("prompt", text="hello")
        assert refused["error"] == "The agent is not running. Use Restart to start it again."

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: bool(m.state.get("requests")))
        await self._answer(m, "trust")
        await m.until(lambda: m.status == "ready")

        assert trust.grants == 1

    async def test_trusted_folder_starts_without_asking(self, open_chat):
        trust = FakeTrust(trusted=True)

        m = await open_chat(trust=trust)

        assert m.status == "ready"
        assert trust.grants == 0
        patches = [
            ev["patch"]
            for f in m.frames
            if f["t"] == "events"
            for ev in f["events"]
            if ev["type"] == "state"
        ]
        assert not any(patch.get("requests") for patch in patches)
        assert "awaiting_permission" not in m.attention

    async def test_restart_after_a_decline_sends_no_ended_alert(self, open_chat):
        """The Restart closes the adapter that waited on the declined
        prompt; that exit is the Restart's own, not a session that ended."""
        trust = FakeTrust()
        m = await open_chat(trust=trust)
        await self._answer(m, "decline")
        await m.until(lambda: m.status == "error")

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: bool(m.state.get("requests")))

        assert "ended" not in m.attention
        assert m.session.to_info().exit_reason is None
        assert m.status == "starting"

    async def test_trust_that_is_not_recorded_still_covers_a_restart(self, open_chat):
        """A folder too broad to record (home, a root) is trusted for this
        session only: a Restart after a crash must not ask again."""
        trust = FakeTrust(records=False)
        m = await open_chat(trust=trust)
        await self._answer(m, "trust")
        await m.until(lambda: m.status == "ready")
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")
        before = len(m.frames)

        assert (await m.command("restart"))["ok"] is True
        await m.until(
            lambda: bool(m.state.get("requests"))
            or (m.status == "ready" and m.state.get("title") == "Earlier session")
        )

        assert not _asked(m.frames[before:])
        assert m.status == "ready"
        assert (trust.grants, trust.trusted) == (1, False)

    async def test_a_failed_grant_still_opens_the_session(self, open_chat):
        trust = FakeTrust(grant_error=PermissionError(13, "Permission denied"))
        m = await open_chat(trust=trust)

        await self._answer(m, "trust")
        await m.until(lambda: m.status in ("ready", "error"))

        assert m.status == "ready"
        assert trust.grants == 1


class TestTurns:
    async def test_prompt_streams_thought_and_answer(self, open_chat):
        m = await open_chat()

        result = await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))
        await m.until(lambda: "turn_finished" in m.attention)

        assert result["ok"] is True
        assert result["data"] == {"queued": False, "queue_id": None}
        assert [i["type"] for i in m.items.values()] == ["user", "thought", "agent"]
        assert m.texts("thought") == ["Let me think about that."]
        assert m.state["turn_started_at"] is None
        assert m.state["usage"]["used"] == 3700
        assert m.state["usage"]["cost"]["currency"] == "USD"
        assert m.state["title"] == "hello"
        assert m.session.to_info().title == "hello"
        assert m.session.to_info().attention == "turn_finished"

    async def test_image_prompt_reaches_the_agent(self, open_chat):
        m = await open_chat()

        await m.command("prompt", text="look", images=[{"mime": "image/png", "data": PNG_B64}])
        await m.until(_turn_done(m, "You said: look (with 1 image)"))

        assert m.of_type("user")[0]["attachments"] == [{"kind": "image", "mime": "image/png"}]

    @pytest.mark.parametrize(
        ("fields", "error"),
        [
            ({"text": "   "}, "The message is empty"),
            ({"text": "x", "images": [{"mime": "image/bmp", "data": PNG_B64}]}, "Unsupported image type"),
            ({"text": "x", "images": [{"mime": "image/png", "data": "@@@"}]}, "An image is not valid base64"),
            ({"text": "x", "images": [{"mime": "image/png", "data": PNG_B64}] * 5}, "Attach at most 4 images"),
            ({"text": "x", "images": "nope"}, "Invalid images"),
            ({"text": "x", "mentions": "src/app.py"}, "Invalid mentions"),
        ],
        ids=["empty", "mime", "base64", "count", "shape", "mentions-shape"],
    )
    async def test_invalid_prompts_are_refused(self, open_chat, fields, error):
        m = await open_chat()

        result = await m.command("prompt", **fields)

        assert result == {"t": "result", "id": result["id"], "ok": False, "error": error}
        assert m.of_type("user") == []

    async def test_images_over_the_total_cap_are_refused(self, open_chat):
        """Each image is under its own cap; together they would push the
        ``'c'`` frame past the relay's 4 MiB limit."""
        m = await open_chat()
        each = "A" * session_mod.IMAGE_B64_MAX
        count = session_mod.IMAGES_B64_TOTAL_MAX // len(each) + 1
        assert count <= session_mod.IMAGES_MAX

        result = await m.command("prompt", text="x", images=[{"mime": "image/png", "data": each}] * count)

        assert result["error"] == "The images are too large together"
        assert m.of_type("user") == []

    async def test_text_after_a_thought_starts_a_new_agent_item(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)

        await m.command("prompt", text="order")
        await m.until(_turn_done(m, "After."))

        assert [(i["type"], i["text"]) for i in m.items.values()] == [
            ("user", "order"),
            ("agent", "Before."),
            ("thought", "Thinking."),
            ("agent", "After."),
        ]

    async def test_failed_turn_shows_the_error_and_keeps_the_agent(self, open_chat):
        m = await open_chat()

        await m.command("prompt", text="please fail")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.texts("error") == ["The model request failed (fake error)"]
        assert m.session.pid is not None


class TestActivity:
    """The session row's ``activity`` follows the turn: ``working`` while one
    runs, ``idle`` between turns, nothing once the session is gone. Each change
    is an ``activity`` event, which the fanout turns into ``session.updated``."""


    async def test_a_running_turn_is_working_and_its_end_is_idle(self, open_chat):
        m = await open_chat()

        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and bool(m.of_type("agent")))
        assert m.session.to_info().activity == "working"

        await m.command("cancel")
        await m.until(lambda: m.status == "ready")
        assert m.session.to_info().activity == "idle"


class TestQueueAndCancel:
    async def test_message_sent_during_a_turn_runs_after_cancel(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and bool(m.of_type("agent")))

        queued = await m.command("prompt", text="second")
        queue_id = queued["data"]["queue_id"]
        assert queued["data"]["queued"] is True
        assert m.state["queue"] == [{"id": queue_id, "text": "second", "images": 0}]

        cancelled = await m.command("cancel")
        assert cancelled["data"] == {"cancelled": True}
        await m.until(_turn_done(m, "You said: second"))

        turn_end = m.of_type("turn_end")
        assert [(t["stop_reason"], t["text"]) for t in turn_end] == [("cancelled", "Stopped")]
        assert m.state["queue"] == []
        assert m.state["cancelling"] is False
        assert m.texts("user") == ["slow", "second"]

    async def test_dequeue_removes_a_waiting_message(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="slow")
        await m.until(lambda: bool(m.of_type("agent")))
        queued = await m.command("prompt", text="never sent")
        queue_id = queued["data"]["queue_id"]

        assert (await m.command("dequeue", queue_id=queue_id))["ok"] is True
        assert m.state["queue"] == []
        again = await m.command("dequeue", queue_id=queue_id)
        assert again["error"] == "This message was already sent"

        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))
        assert m.texts("user") == ["slow"]

    async def test_cancel_right_after_the_prompt_stops_the_turn(self, open_chat):
        """Prompt and Stop handled in one loop tick: the turn task has not
        sent ``session/prompt`` yet when ``session/cancel`` goes out."""
        m = await open_chat()

        await m.session.handle_command(b'{"op": "prompt", "text": "slow"}')
        cancelled = await m.command("cancel")

        assert cancelled["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready", timeout=8.0)
        assert [t["stop_reason"] for t in m.of_type("turn_end")] == ["cancelled"]


    async def test_agent_that_ignores_cancel_is_stopped_for_a_restart(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setattr(session_mod, "CANCEL_GRACE", 0.2)
        m = await open_chat(argv=MINI_AGENT_ARGV)
        await m.command("prompt", text="hang")
        await m.until(lambda: "Working" in m.texts("agent"))

        cancelled = await m.command("cancel")
        assert cancelled["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "error" and m.state["cancelling"] is False)

        assert m.texts("error") == [m.state["error"]]
        assert m.state["error"].startswith("The agent did not stop, so Mobaide closed it.")
        # The user pressed Stop: no "session ended" alert.
        assert "ended" not in m.attention

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "echo hello"))


# A prompt streams "Working" and is answered only by ``session/cancel`` — with
# an error, as an agent that reports its interrupted request as failed does.
# The error's text streams first, as Codex sends it, and extends "Working".
FAIL_ON_CANCEL_AGENT = r"""
import json, sys
pending = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def chunk(text):
    send({"method": "session/update", "params": {"sessionId": "failing", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "session/cancel":
        if pending is not None:
            chunk("\n\nRequest interrupted")
            send({"id": pending, "error": {"code": -32603, "message": "Request interrupted"}})
            pending = None
        continue
    if method is None or "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "failing"}
    elif method == "session/prompt":
        chunk("Working")
        pending = msg["id"]
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


class TestTurnAttention:
    """A turn the agent answers with an error needs the user as much as a
    finished one; a turn a terminal on the same live Codex thread already
    announced must not alert a second time."""

    async def test_a_failed_turn_alerts_turn_failed(self, open_chat):
        m = await open_chat()

        await m.command("prompt", text="please fail")
        await m.until(lambda: "turn_failed" in m.attention)

        assert "turn_finished" not in m.attention
        assert m.session.to_info().attention == "turn_failed"

    async def test_an_error_answering_the_users_stop_does_not_alert(self, open_chat):
        m = await open_chat(argv=[sys.executable, "-c", FAIL_ON_CANCEL_AGENT])
        await m.command("prompt", text="go")
        await m.until(lambda: "Working" in m.texts("agent"))

        assert (await m.command("cancel"))["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.session.to_info().attention is None
        assert "turn_failed" not in m.attention
        # Only an answer that is nothing but the error's text gives way to it.
        assert m.texts("agent") == ["Working\n\nRequest interrupted"]

    async def test_a_failure_with_a_message_waiting_alerts_only_for_the_last_turn(
        self, open_chat
    ):
        m = await open_chat()
        await m.command("prompt", text="please fail")
        queued = await m.command("prompt", text="next")
        assert queued["data"]["queued"] is True

        await m.until(_turn_done(m, "You said: next"))
        await m.until(lambda: "turn_finished" in m.attention)

        assert m.texts("error") == ["The model request failed (fake error)"]
        assert "turn_failed" not in m.attention

    async def test_a_turn_the_terminal_already_announced_stays_quiet(self, open_chat, tmp_path):
        dedupe = SharedTurnDedupe()
        assert dedupe.admit(
            session_id="term-1", ui="terminal", app="codex",
            cwd=real_cwd(str(tmp_path)), reason="turn_finished",
        )
        m = await open_chat(kind=SessionKind.CODEX, attention_dedupe=dedupe, shared_host=True)

        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))

        assert m.session.to_info().attention is None
        assert "turn_finished" not in m.attention

    async def test_a_failed_turn_the_terminal_announced_as_done_stays_quiet(
        self, open_chat, tmp_path
    ):
        # The TUI may report the turn the chat saw fail as plain ``done``.
        dedupe = SharedTurnDedupe()
        assert dedupe.admit(
            session_id="term-1", ui="terminal", app="codex",
            cwd=real_cwd(str(tmp_path)), reason="turn_finished",
        )
        m = await open_chat(kind=SessionKind.CODEX, attention_dedupe=dedupe, shared_host=True)

        await m.command("prompt", text="please fail")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.session.to_info().attention is None
        assert "turn_failed" not in m.attention

    async def test_a_chat_on_a_private_app_server_is_never_quieted(self, open_chat, tmp_path):
        # It shares its thread with no one, whatever a terminal in the folder did.
        dedupe = SharedTurnDedupe()
        assert dedupe.admit(
            session_id="term-1", ui="terminal", app="codex",
            cwd=real_cwd(str(tmp_path)), reason="turn_finished",
        )
        m = await open_chat(kind=SessionKind.CODEX, attention_dedupe=dedupe, shared_host=False)

        await m.command("prompt", text="hello")
        await m.until(lambda: "turn_finished" in m.attention)

        assert m.session.to_info().attention == "turn_finished"


    async def test_a_claude_chat_next_to_a_codex_terminal_still_alerts(
        self, open_chat, tmp_path
    ):
        # Only Codex threads are shared; the app is the chat's own kind.
        dedupe = SharedTurnDedupe()
        dedupe.admit(
            session_id="term-1", ui="terminal", app="codex",
            cwd=real_cwd(str(tmp_path)), reason="turn_finished",
        )
        m = await open_chat(attention_dedupe=dedupe, shared_host=True)

        await m.command("prompt", text="hello")
        await m.until(lambda: "turn_finished" in m.attention)

        assert m.session.to_info().attention == "turn_finished"


class TestUsageLimitWait:
    """A Claude prompt refused for a usage limit queues a continue that goes
    out once the limit resets, without a ``turn_failed`` alert."""

    @staticmethod
    def _wait(m: TimelineMirror) -> dict[str, Any] | None:
        return m.state.get("limit_wait")

    async def test_the_continue_waits_first_in_the_queue_until_the_user_writes(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="usagelimit")
        await m.until(lambda: self._wait(m) is not None and m.status == "ready")

        wait = self._wait(m)
        assert m.state["queue"] == [
            {"id": wait["queue_id"], "text": session_mod.AUTO_CONTINUE_PROMPT, "images": 0}
        ]
        assert wait["limit_type"] == "five_hour"
        resets_at = datetime.fromisoformat(wait["resets_at"])
        continues_at = datetime.fromisoformat(wait["continues_at"])
        assert continues_at - resets_at == timedelta(seconds=session_mod.LIMIT_WAIT_MARGIN)
        assert "turn_failed" not in m.attention

        steered = await m.command("steer", queue_id=wait["queue_id"])
        assert steered["error"] == "This message waits for the usage limit to reset"

        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))
        assert self._wait(m) is None
        assert m.state["queue"] == []
        assert m.texts("user") == ["usagelimit", "hello"]

    async def test_the_continue_goes_out_once_the_limit_resets(self, open_chat, monkeypatch):
        monkeypatch.setattr(session_mod, "LIMIT_WAIT_MARGIN", 0.0)
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_LIMIT_RESET", "0")
        m = await open_chat()

        await m.command("prompt", text="usagelimit")
        await m.until(_turn_done(m, f"You said: {session_mod.AUTO_CONTINUE_PROMPT}"))

        assert m.texts("user") == ["usagelimit", session_mod.AUTO_CONTINUE_PROMPT]
        assert self._wait(m) is None
        assert m.state["queue"] == []
        assert "turn_failed" not in m.attention

    async def test_automatic_continues_stop_after_three_in_a_row(self, open_chat, monkeypatch):
        monkeypatch.setattr(session_mod, "LIMIT_WAIT_MARGIN", 0.0)
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_LIMIT_RESET", "0")
        m = await open_chat()

        await m.command("prompt", text="usagelimit 9")
        await m.until(lambda: "turn_failed" in m.attention and m.status == "ready")

        assert m.texts("user") == ["usagelimit 9"] + [session_mod.AUTO_CONTINUE_PROMPT] * 3
        assert self._wait(m) is None
        assert m.state["queue"] == []

    async def test_a_reset_too_far_away_alerts_instead(self, open_chat):
        m = await open_chat()

        await m.command("prompt", text="weeklylimit")
        await m.until(lambda: "turn_failed" in m.attention and m.status == "ready")

        assert self._wait(m) is None
        assert m.state["queue"] == []

    @pytest.mark.parametrize(
        ("flavor", "error_text"),
        [("codex", "You've hit your usage limit."), ("opencode", "Usage limit reached.")],
    )
    async def test_a_codex_or_opencode_limit_shows_the_error_and_waits_for_its_reset(
        self, open_chat, monkeypatch, flavor, error_text
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_LIMIT_RESET", "3600")
        m = await open_chat(argv=fake_agent_argv(flavor))
        sent_at = datetime.now(UTC)
        await m.command("prompt", text="usagelimit")
        await m.until(lambda: self._wait(m) is not None and m.status == "ready")

        wait = self._wait(m)
        assert m.state["queue"] == [
            {"id": wait["queue_id"], "text": session_mod.AUTO_CONTINUE_PROMPT, "images": 0}
        ]
        assert wait["limit_type"] is None
        resets_at = datetime.fromisoformat(wait["resets_at"])
        continues_at = datetime.fromisoformat(wait["continues_at"])
        assert timedelta(minutes=59) < resets_at - sent_at < timedelta(minutes=62)
        assert continues_at - resets_at == timedelta(seconds=session_mod.LIMIT_WAIT_MARGIN)
        [error] = m.texts("error")
        assert error_text in error
        assert m.texts("agent") == []
        assert "turn_failed" not in m.attention

        assert (await m.command("dequeue", queue_id=wait["queue_id"]))["ok"] is True
        await m.until(lambda: self._wait(m) is None)
        assert m.state["queue"] == []

    @pytest.mark.parametrize("flavor", ["codex", "opencode"])
    async def test_a_codex_or_opencode_chat_continues_at_most_three_times(
        self, open_chat, monkeypatch, flavor
    ):
        monkeypatch.setattr(session_mod, "LIMIT_WAIT_MARGIN", 0.0)
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_LIMIT_RESET", "0")
        m = await open_chat(argv=fake_agent_argv(flavor))

        await m.command("prompt", text="usagelimit")
        await m.until(_turn_done(m, f"You said: {session_mod.AUTO_CONTINUE_PROMPT}"))
        assert m.texts("user") == ["usagelimit", session_mod.AUTO_CONTINUE_PROMPT]
        assert "turn_failed" not in m.attention

        await m.command("prompt", text="usagelimit 9")
        await m.until(lambda: "turn_failed" in m.attention and m.status == "ready")
        assert m.texts("user")[2:] == ["usagelimit 9"] + [session_mod.AUTO_CONTINUE_PROMPT] * 3
        assert self._wait(m) is None
        assert m.state["queue"] == []

    @pytest.mark.parametrize("op", ["dequeue", "new_conversation", "clear", "agent_exit"])
    async def test_the_wait_ends_with_the_conversation_or_on_request(self, open_chat, op):
        m = await open_chat()
        await m.command("prompt", text="usagelimit")
        await m.until(lambda: self._wait(m) is not None and m.status == "ready")

        if op == "agent_exit":
            psutil.Process(m.session.pid).kill()
            await m.until(lambda: m.status == "error" and self._wait(m) is None)
        else:
            if op == "clear":
                op, fields = "prompt", {"text": "/clear"}
            elif op == "dequeue":
                fields = {"queue_id": self._wait(m)["queue_id"]}
            else:
                fields = {}
            assert (await m.command(op, **fields))["ok"] is True
            await m.until(lambda: m.status == "ready" and self._wait(m) is None)

        assert m.state["queue"] == []
        assert m.session._limit_task is None

    @pytest.mark.parametrize("ends_by", ["dequeue", "send_now_in_agents_own_turn"])
    async def test_a_message_queued_behind_the_continue_goes_out_without_it(
        self, open_chat, ends_by
    ):
        """The continue holds the messages queued behind it. Removing it
        sends them; so does Send now on one of them while the agent runs a
        turn by itself, which starts that message as a prompt."""
        m = await open_chat(hook_port=HOOK_PORT)
        await m.command("prompt", text="usagelimit")
        behind = await m.command("prompt", text="after")
        await m.until(lambda: self._wait(m) is not None and m.status == "ready")
        assert [q["text"] for q in m.state["queue"]] == [
            session_mod.AUTO_CONTINUE_PROMPT,
            "after",
        ]

        if ends_by == "dequeue":
            assert (await m.command("dequeue", queue_id=self._wait(m)["queue_id"]))["ok"] is True
        else:
            m.session.on_claude_hook(
                HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": TASK_NOTIFICATION}
            )
            await m.until(lambda: m.status == "running")
            steered = await m.command("steer", queue_id=behind["data"]["queue_id"])
            assert steered["data"] == {"steered": True}
            assert self._wait(m) is None
        await m.until(_turn_done(m, "You said: after"))

        assert self._wait(m) is None
        assert m.state["queue"] == []
        assert m.session._limit_task is None
        assert m.texts("user") == ["usagelimit", "after"]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"errorKind": "rate_limit", "rateLimit": {"rateLimitType": "five_hour", "resetsAt": 1_800_000_000}}, (1_800_000_000.0, "five_hour")),
        ({"errorKind": "rate_limit", "rateLimit": {"resetsAt": 1_800_000_000_000}}, (1_800_000_000.0, None)),
        ({"errorKind": "rate_limit", "rateLimit": {"resetsAt": True}}, None),
        ({"errorKind": "rate_limit", "rateLimit": {"resetsAt": 0}}, None),
        ({"errorKind": "overloaded", "rateLimit": {"resetsAt": 1_800_000_000}}, None),
        (None, None),
    ],
    ids=["seconds", "milliseconds", "bool", "zero", "other-kind", "no-data"],
)
def test_usage_limit_reset_reads_the_adapter_error_data(data, expected):
    exc = AcpRpcError(-32603, "You've hit your session limit", data)
    assert session_mod._usage_limit_reset(exc) == expected


def test_usage_limit_reset_keeps_the_claude_limit_type_under_the_standard_code():
    data = {
        "errorKind": "rate_limit",
        "rateLimit": {"rateLimitType": "five_hour", "resetsAt": 1_800_000_000},
        "resetsAt": "2027-01-15T09:00:00Z",
    }
    exc = AcpRpcError(-32003, "You've hit your session limit", data)
    assert session_mod._usage_limit_reset(exc) == (1_800_000_000.0, "five_hour")


@pytest.mark.parametrize(
    ("code", "data", "expected"),
    [
        (-32003, {"resetsAt": "2027-01-15T08:00:00.000Z", "poolId": "codex"}, 1_800_000_000.0),
        (-32003, {"resetsAt": "2027-01-15T10:00:00+02:00"}, 1_800_000_000.0),
        (-32003, {"poolId": "codex"}, None),
        (-32003, {"resetsAt": None}, None),
        (-32003, {"resetsAt": "2027-01-15T08:00:00"}, None),
        (-32003, {"resetsAt": "2027-01-15"}, None),
        (-32003, {"resetsAt": "2027-01-15T08:00:00Z" + " " * 60}, None),
        (-32003, {"resetsAt": "in two hours"}, None),
        (-32603, {"resetsAt": "2027-01-15T08:00:00Z"}, None),
        (-32603, {"codexErrorInfo": "usageLimitExceeded"}, None),
    ],
    ids=[
        "utc", "offset", "absent", "null", "no-timezone", "date-only", "too-long",
        "not-a-time", "other-code", "codex-acp-2.13",
    ],
)
def test_usage_limit_reset_reads_the_standard_quota_error(code, data, expected):
    exc = AcpRpcError(code, "You've hit your usage limit", data)
    assert session_mod._usage_limit_reset(exc) == (None if expected is None else (expected, None))


@pytest.mark.parametrize("code", [-32603, -32003])
@pytest.mark.parametrize(
    ("data", "delay"),
    [
        ({"errorName": "provider.quota", "retryAfterMs": 90_000}, 90.0),
        ({"errorName": "provider.quota", "retryAfterMs": 6 * 3_600_000}, 6 * 3600.0),
        ({"errorName": "provider.quota", "retryAfterMs": 6 * 3_600_000 + 1}, None),
        ({"errorName": "provider.quota", "retryAfterMs": 10**400}, None),
        ({"errorName": "provider.quota"}, None),
        ({"errorName": "provider.quota", "retryAfterMs": 0}, None),
        ({"errorName": "provider.quota", "retryAfterMs": -1}, None),
        ({"errorName": "provider.quota", "retryAfterMs": float("nan")}, None),
        ({"errorName": "provider.quota", "retryAfterMs": float("inf")}, None),
        ({"errorName": "provider.quota", "retryAfterMs": True}, None),
        ({"errorName": "provider.rate-limit", "retryAfterMs": 90_000}, None),
    ],
    ids=[
        "delay", "maximum", "over-maximum", "huge", "absent", "zero", "negative", "nan",
        "infinite", "bool", "rate-limit",
    ],
)
def test_usage_limit_reset_adds_the_opencode_delay_to_the_arrival_time(
    monkeypatch, code, data, delay
):
    monkeypatch.setattr(session_mod.time, "time", lambda: 1_800_000_000.0)
    exc = AcpRpcError(code, "Usage limit reached", data)
    expected = None if delay is None else (1_800_000_000.0 + delay, None)
    assert session_mod._usage_limit_reset(exc) == expected


class TestRequests:
    async def _permission(self, m: TimelineMirror) -> dict[str, Any]:
        await m.command("prompt", text="permission")
        await m.until(lambda: bool(m.state.get("requests")))
        return m.state["requests"][0]

    async def test_permission_waits_for_the_chosen_option(self, open_chat):
        m = await open_chat()
        request = await self._permission(m)
        await m.until(lambda: "awaiting_permission" in m.attention)

        assert request["kind"] == "permission"
        assert (request["title"], request["tool_kind"]) == ("rm -rf build/", "execute")
        assert request["subtitle"] == "rm -rf build/"
        assert [o["id"] for o in request["options"]] == ["allow", "always", "reject"]
        assert m.session.to_info().attention == "awaiting_permission"

        bad = await m.command("respond", request_id=request["id"], option_id="maybe")
        assert bad["error"] == "Unknown option"

        ok = await m.command("respond", request_id=request["id"], option_id="allow")
        assert ok["ok"] is True
        await m.until(_turn_done(m, "The build folder is gone."))

        assert m.items[request["tool_call_id"]]["status"] == "completed"
        assert m.state["requests"] == []
        late = await m.command("respond", request_id=request["id"], option_id="allow")
        assert late["error"] == "This request was already answered"

    async def test_rejected_permission_fails_the_tool(self, open_chat):
        m = await open_chat()
        request = await self._permission(m)

        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(_turn_done(m, "OK, I won't delete it."))

        tool = m.items[request["tool_call_id"]]
        assert tool["status"] == "failed"
        assert tool["content"] == [{"type": "text", "text": "The user rejected the command"}]

    async def test_cancel_answers_a_pending_permission(self, open_chat):
        m = await open_chat()
        await self._permission(m)

        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        assert m.state["requests"] == []
        assert m.of_type("turn_end")[0]["stop_reason"] == "cancelled"
        assert m.attention[-1] is None

    async def test_form_validates_then_accepts(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="question")
        await m.until(lambda: bool(m.state.get("requests")))
        request = m.state["requests"][0]

        assert request["kind"] == "form"
        assert request["title"] == "How should I set up the project?"
        assert [f["key"] for f in request["fields"]] == ["framework", "extras", "name", "strict"]

        missing = await m.command("respond", request_id=request["id"], action="accept", values={})
        assert missing["error"] == "“Framework” is required"
        assert m.state["requests"] != []

        ok = await m.command(
            "respond",
            request_id=request["id"],
            action="accept",
            values={"framework": "react", "extras": ["lint"], "strict": False},
        )
        assert ok["ok"] is True
        await m.until(
            _turn_done(m, 'Got it: {"extras": ["lint"], "framework": "react", "strict": false}')
        )


# A prompt asks a permission (id 900) and a form question (id 901) and never
# ends. The agent sends ``$/cancel_request`` for 900 once the file
# ``<argv[1]>.permission`` exists, then for 901 once ``<argv[1]>.form``
# exists. Each reply is shown as agent text: "<id> <error code or answer>".
CANCELS_ITS_CARDS_AGENT = r"""
import json, os, sys, threading, time
release = sys.argv[1]
lock = threading.Lock()

def send(message):
    with lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()

def cancel_when_released():
    for suffix, req_id in ((".permission", 900), (".form", 901)):
        while not os.path.exists(release + suffix):
            time.sleep(0.02)
        send({"method": "$/cancel_request", "params": {"requestId": req_id}})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        error = msg.get("error")
        answer = error["code"] if error else msg.get("result")
        send({"method": "session/update", "params": {"sessionId": "cards", "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": f"{msg['id']} {json.dumps(answer)}\n"}}}})
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "cards"}
    elif method == "session/prompt":
        send({"id": 900, "method": "session/request_permission", "params": {
            "sessionId": "cards",
            "toolCall": {"toolCallId": "t1", "title": "git push", "kind": "execute"},
            "options": [
                {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
            ]}})
        send({"id": 901, "method": "elicitation/create", "params": {
            "sessionId": "cards", "mode": "form", "message": "Which branch?",
            "requestedSchema": {"type": "object", "properties": {
                "branch": {"type": "string", "title": "Branch"}}}}})
        threading.Thread(target=cancel_when_released, daemon=True).start()
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _cancels_its_cards_agent(release) -> list[str]:
    return [sys.executable, "-c", CANCELS_ITS_CARDS_AGENT, str(release)]


class TestAgentCancelsRequest:
    """``$/cancel_request`` from the agent: the card it names goes away."""

    async def _both_cards(self, m: TimelineMirror) -> dict[str, dict[str, Any]]:
        await m.command("prompt", text="go")
        await m.until(lambda: len(m.state.get("requests") or []) == 2)
        await m.until(lambda: "awaiting_permission" in m.attention)
        return {request["kind"]: request for request in m.state["requests"]}

    async def test_each_cancelled_card_goes_and_the_last_clears_the_alert(
        self, open_chat, tmp_path
    ):
        release = tmp_path / "release"
        m = await open_chat(argv=_cancels_its_cards_agent(release))
        cards = await self._both_cards(m)

        Path(f"{release}.permission").touch()
        await m.until(lambda: any("900 -32800" in text for text in m.texts("agent")))

        assert m.state["requests"] == [cards["form"]]
        assert m.session.to_info().attention == "awaiting_permission"

        Path(f"{release}.form").touch()
        await m.until(lambda: any("901 -32800" in text for text in m.texts("agent")))

        assert m.state["requests"] == []
        assert m.session.to_info().attention is None
        assert m.attention[-1] is None
        late = await m.command("respond", request_id=cards["form"]["id"], action="decline")
        assert late["error"] == "This request was already answered"

    async def test_an_answer_given_before_the_cancel_is_handled_wins(self, open_chat, tmp_path):
        m = await open_chat(argv=_cancels_its_cards_agent(tmp_path / "release"))
        cards = await self._both_cards(m)
        conn = m.session._conn
        assert conn is not None
        handler = conn._inbound[900]

        # In one loop tick: the answer resolves the card, then the agent's
        # cancel reaches the handler before it wakes up.
        await m.session.handle_command(
            orjson.dumps({"op": "respond", "request_id": cards["permission"]["id"],
                          "option_id": "allow"})
        )
        assert not handler.done()
        conn._dispatch(
            {"jsonrpc": "2.0", "method": "$/cancel_request", "params": {"requestId": 900}}
        )
        await m.until(lambda: any(text.startswith("900 ") for text in m.texts("agent")))

        agent_text = "".join(m.texts("agent"))
        assert '900 {"outcome": {"outcome": "selected", "optionId": "allow"}}' in agent_text
        assert "-32800" not in agent_text
        assert m.state["requests"] == [cards["form"]]

    async def test_a_local_cancel_after_the_answer_still_ends_the_handler(
        self, open_chat, tmp_path
    ):
        """Only the agent's ``$/cancel_request`` lets an answer win. Stop,
        restart and close cancel without that message and must still end the
        task, or the work they cancel goes on."""
        m = await open_chat(argv=_cancels_its_cards_agent(tmp_path / "release"))
        cards = await self._both_cards(m)
        conn = m.session._conn
        assert conn is not None
        handler = conn._inbound[900]

        await m.session.handle_command(
            orjson.dumps({"op": "respond", "request_id": cards["permission"]["id"],
                          "option_id": "allow"})
        )
        assert not handler.done()
        handler.cancel()
        await m.until(lambda: any(text.startswith("900 ") for text in m.texts("agent")))

        agent_text = "".join(m.texts("agent"))
        assert "900 -32800" in agent_text
        assert '"optionId": "allow"' not in agent_text


# A prompt asks a permission (id 900); a second one (id 901) follows once the
# file ``<argv[1]>`` exists. Each answer is shown as agent text,
# "<id> <optionId>"; the turn ends once both are answered.
TWO_PERMISSIONS_AGENT = r"""
import json, os, sys, threading, time
release = sys.argv[1]
lock = threading.Lock()
prompt = None
answered = set()

def send(message):
    with lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()

def ask(req_id, tool, title):
    send({"id": req_id, "method": "session/request_permission", "params": {
        "sessionId": "two",
        "toolCall": {"toolCallId": tool, "title": title, "kind": "execute"},
        "options": [
            {"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
            {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
        ]}})

def ask_again_when_released():
    while not os.path.exists(release):
        time.sleep(0.02)
    ask(901, "t2", "npm test")

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        outcome = (msg.get("result") or {}).get("outcome") or {}
        send({"method": "session/update", "params": {"sessionId": "two", "update": {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": f"{msg['id']} {outcome.get('optionId')}\n"}}}})
        answered.add(msg["id"])
        if answered == {900, 901}:
            send({"id": prompt, "result": {"stopReason": "end_turn"}})
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "two"}
    elif method == "session/prompt":
        prompt = msg["id"]
        ask(900, "t1", "git push")
        threading.Thread(target=ask_again_when_released, daemon=True).start()
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _two_permissions_agent(release) -> list[str]:
    return [sys.executable, "-c", TWO_PERMISSIONS_AGENT, str(release)]


# Like Claude's ExitPlanMode: a prompt asks to switch out of plan mode, with a
# one-time allow and reject among its options, and waits for the answer.
PLAN_APPROVAL_AGENT = r"""
import json, sys

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None or "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "plan"}
    elif method == "session/prompt":
        send({"id": 900, "method": "session/request_permission", "params": {
            "sessionId": "plan",
            "toolCall": {"toolCallId": "exit-plan", "title": "Ready to code?", "kind": "switch_mode",
                         "rawInput": {"plan": "1. Write it"}},
            "options": [
                {"optionId": "acceptEdits", "name": "Yes, and auto-accept edits", "kind": "allow_always"},
                {"optionId": "default", "name": "Yes, and manually approve edits", "kind": "allow_once"},
                {"optionId": "plan", "name": "No, keep planning", "kind": "reject_once"},
            ]}})
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
PLAN_APPROVAL_AGENT_ARGV = [sys.executable, "-c", PLAN_APPROVAL_AGENT]


class TestNotificationAnswer:
    """The one plain tool permission a notification's Allow or Deny can
    answer (``attention_request`` on the session row), and ``answer_request``,
    which ``POST /api/sessions/{id}/chat/respond`` calls."""

    async def test_the_request_left_after_an_answer_gets_an_alert_of_its_own(
        self, open_chat, tmp_path
    ):
        release = tmp_path / "release"
        m = await open_chat(argv=_two_permissions_agent(release))
        await m.command("prompt", text="go")
        await m.until(lambda: "awaiting_permission" in m.attention)
        (first,) = m.state["requests"]

        # The random part keeps a late action from naming a later request.
        assert re.fullmatch(r"r:\d+:[0-9a-f]{6}", first["id"])
        assert m.session.to_info().attention_request == {
            "id": first["id"],
            "title": "git push",
            "tool_kind": "execute",
            "choices": ["allow_once", "reject_once"],
        }

        release.touch()
        await m.until(lambda: len(m.state.get("requests") or []) == 2)
        await m.until(lambda: "requests" in m.session_events)

        # Two open requests: the row drops the actions, and no new alert rings.
        assert m.session.to_info().attention_request is None
        assert m.attention == ["awaiting_permission"]
        (second,) = [r for r in m.state["requests"] if r["id"] != first["id"]]

        answered = await m.command("respond", request_id=first["id"], option_id="reject")
        assert answered["ok"] is True
        await m.until(lambda: m.attention.count("awaiting_permission") == 2)

        assert m.session.to_info().attention_request["id"] == second["id"]
        with pytest.raises(session_mod.RequestGoneError):
            m.session.answer_request(first["id"], "allow_once")

        m.session.answer_request(second["id"], "allow_once")
        await m.until(lambda: m.status == "ready" and "901" in "".join(m.texts("agent")))

        assert "".join(m.texts("agent")) == "900 reject\n901 allow\n"
        assert m.state["requests"] == []
        assert m.attention.count("awaiting_permission") == 2
        assert m.session.to_info().attention_request is None
        with pytest.raises(session_mod.RequestGoneError):
            m.session.answer_request(second["id"], "reject_once")

    @pytest.mark.parametrize("case", ["folder_trust", "form", "plan_decision", "plan_approval"])
    async def test_a_request_that_is_not_a_plain_tool_permission_gets_no_actions(
        self, open_chat, case
    ):
        if case == "folder_trust":
            m = await open_chat(trust=FakeTrust())
        elif case == "form":
            m = await open_chat()
            await m.command("prompt", text="question")
        elif case == "plan_decision":
            # Cursor's plan card: one allow_once and one reject_once, but the
            # choice is the user's own.
            m = await open_chat(argv=fake_agent_argv("cursor"))
            await m.command("prompt", text="plan")
        else:
            # Claude's plan approval: a mode switch, not a tool to run.
            m = await open_chat(argv=PLAN_APPROVAL_AGENT_ARGV)
            await m.command("prompt", text="go")
        await m.until(lambda: "awaiting_permission" in m.attention)
        (request,) = m.state["requests"]

        assert m.session.to_info().attention_request is None
        with pytest.raises(session_mod.ChatCommandError) as refused:
            m.session.answer_request(request["id"], "allow_once")
        assert not isinstance(refused.value, session_mod.RequestGoneError)


# Asks one permission whose only options are ``allow_always`` and
# ``reject_once``, then echoes the option the client chose.
NO_ALLOW_ONCE_AGENT = r"""
import json, sys
pending = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        if msg.get("id") == 900 and pending is not None:
            outcome = (msg.get("result") or {}).get("outcome") or {}
            send({"method": "session/update", "params": {"sessionId": "strict", "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "chose " + str(outcome.get("optionId"))}}}})
            send({"id": pending, "result": {"stopReason": "end_turn"}})
            pending = None
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "strict"}
    elif method == "session/prompt":
        pending = msg["id"]
        send({"id": 900, "method": "session/request_permission", "params": {
            "sessionId": "strict",
            "toolCall": {"toolCallId": "t1", "title": "git push", "kind": "execute"},
            "options": [
                {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
                {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
            ]}})
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
NO_ALLOW_ONCE_AGENT_ARGV = [sys.executable, "-c", NO_ALLOW_ONCE_AGENT]


class TestAutoApprove:
    """OpenCode's auto-approve in the chat UI. ``opencode acp`` has no
    ``--auto``, so the session answers each permission request itself: with
    the one-time allow, never with a lasting rule, and without a request card
    or an alert for a question nobody has to answer."""

    async def test_a_permission_is_allowed_once_without_asking(self, open_chat):
        m = await open_chat(auto_approve=True)

        await m.command("prompt", text="permission")
        await m.until(_turn_done(m, "The build folder is gone."))

        assert not _asked(m.frames)
        assert "awaiting_permission" not in m.attention
        (tool,) = [t for t in m.of_type("tool") if t["title"] == "rm -rf build/"]
        assert tool["status"] == "completed"

    async def test_a_request_without_a_one_time_allow_is_still_asked(self, open_chat):
        m = await open_chat(argv=NO_ALLOW_ONCE_AGENT_ARGV, auto_approve=True)

        await m.command("prompt", text="push it")
        await m.until(lambda: bool(m.state.get("requests")))
        request = m.state["requests"][0]

        assert [o["id"] for o in request["options"]] == ["always", "reject"]
        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(_turn_done(m, "chose reject"))


class TestConfig:
    async def test_set_config_changes_the_option(self, open_chat):
        m = await open_chat()

        assert (await m.command("set_config", config_id="model", value="fast"))["ok"] is True
        assert (await m.command("set_config", config_id="fast", value=True))["ok"] is True

        def values() -> tuple[Any, Any]:
            by_id = {o["id"]: o["value"] for o in m.state["config"]}
            return by_id["model"], by_id["fast"]

        await m.until(lambda: values() == ("fast", True))

    @pytest.mark.parametrize(
        ("config_id", "value", "error"),
        [
            ("model", "huge", "Invalid value"),
            ("fast", "yes", "Invalid value"),
            ("nope", "x", "Unknown setting"),
        ],
    )
    async def test_invalid_values_are_refused(self, open_chat, config_id, value, error):
        m = await open_chat()
        result = await m.command("set_config", config_id=config_id, value=value)
        assert result["error"] == error


class TestCrashAndRestart:
    async def test_crash_reports_the_exit_and_restart_reloads(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")
        await m.until(lambda: "ended" in m.attention)

        errors = m.texts("error")
        assert len(errors) == 1
        assert errors[0].startswith("The agent process exited with code 3")
        assert m.state["error"] == errors[0]
        assert m.session.to_info().exit_reason == "process_exited"
        refused = await m.command("prompt", text="hello?")
        assert refused["error"] == "The agent is not running. Use Restart to start it again."

        old_epoch = m.epoch
        restarted = await m.command("restart")
        assert restarted["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")

        assert m.epoch != old_epoch
        assert m.texts("user") == ["Can you check the login handler?"]
        assert m.of_type("error") == []
        assert "replay-edit" in m.items
        assert m.session.to_info().attention is None
        assert m.session.to_info().exit_reason is None

    async def test_restart_while_running_is_refused(self, open_chat):
        m = await open_chat()
        result = await m.command("restart")
        assert result["error"] == "The agent is running"

    async def test_second_restart_while_one_starts_is_refused(self, open_chat):
        """Two Restart taps in one tick (double tap, or two clients) must not
        start two agent processes."""
        m = await open_chat()
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")

        await m.session.handle_command(b'{"id": "r1", "op": "restart"}')
        await m.session.handle_command(b'{"id": "r2", "op": "restart"}')
        await m.until(lambda: {"r1", "r2"} <= m.results.keys())

        assert m.results["r1"]["ok"] is True
        assert m.results["r2"]["error"] == "The agent is already starting"
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")
        assert _fake_agent_pids() == {m.session.pid}

    @pytest.mark.parametrize(
        ("flavor", "picked", "in_use"),
        [
            (
                None,
                {"model": "fast", "effort": "low"},
                {"mode": "default", "model": "fast", "effort": "low", "fast": False},
            ),
            (
                "codex",
                {"fast-mode": "ultrafast"},
                {
                    "mode": "agent",
                    "collaboration_mode": "default",
                    "model": "gpt-5.6-terra",
                    "reasoning_effort": "medium",
                    "fast-mode": "ultrafast",
                },
            ),
        ],
        ids=["claude", "codex-speed"],
    )
    async def test_restart_keeps_the_config_values_in_use(self, open_chat, flavor, picked, in_use):
        m = await open_chat(argv=fake_agent_argv(flavor))
        for config_id, value in picked.items():
            assert (await m.command("set_config", config_id=config_id, value=value))["ok"] is True
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")

        await m.command("restart")
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")

        assert {o["id"]: o["value"] for o in m.state["config"]} == in_use

    @pytest.mark.parametrize(
        ("flavor", "kind", "launch", "picked"),
        [
            (None, SessionKind.CLAUDE, ConfigIntent("plan", category="mode", required=True), "acceptEdits"),
            ("junie", SessionKind.JUNIE, ConfigIntent("plan", option_id="mode", required=True), "goal"),
        ],
        ids=["by-category", "by-option-id"],
    )
    async def test_restart_keeps_the_mode_the_user_picked_over_the_required_launch_mode(
        self, open_chat, flavor, kind, launch, picked
    ):
        """Plan mode must be in place when the chat starts. Once the user
        picks another mode, a Restart restores that pick, not Plan mode."""
        m = await open_chat(argv=fake_agent_argv(flavor), kind=kind, initial_config=[launch])

        def mode() -> Any:
            return {o["id"]: o["value"] for o in m.state.get("config") or []}.get("mode")

        await m.until(lambda: mode() == "plan")
        assert (await m.command("set_config", config_id="mode", value=picked))["ok"] is True
        await m.until(lambda: mode() == picked)
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")

        assert mode() == picked

    async def test_a_restart_does_not_set_again_an_option_the_agent_saves_itself(
        self, open_chat
    ):
        """Junie saves Brave mode for all of its sessions, and a new process
        reads the saved value. Set again, a stale value would be saved. The
        fake agent starts each session at "brave-auto": a set shows there."""
        m = await open_chat(
            argv=fake_agent_argv("junie"),
            kind=SessionKind.JUNIE,
            initial_config=[ConfigIntent("plan", option_id="mode", required=True)],
            restore_skip_option_ids=(JUNIE_BRAVE_OPTION,),
        )
        set_brave = await m.command("set_config", config_id=JUNIE_BRAVE_OPTION, value="on")
        assert set_brave["ok"] is True
        assert (await m.command("set_config", config_id="effort", value="low"))["ok"] is True
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")

        assert {o["id"]: o["value"] for o in m.state["config"]} == {
            "mode": "plan",
            "model": "v1:7:jetbrains-ai:claude-sonnet-5-5",
            "effort": "low",
            JUNIE_BRAVE_OPTION: "brave-auto",
        }

    async def test_initial_prompt_is_sent_once(self, open_chat):
        """A restart that opens a new session (no ``session/load``) must not
        send the wizard's first prompt again."""
        m = await open_chat(argv=MINI_AGENT_ARGV, initial_prompt="first")
        await m.until(_turn_done(m, "echo first"))
        await m.command("prompt", text="crash")
        await m.until(lambda: m.status == "error")

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")
        await m.command("prompt", text="second")
        await m.until(_turn_done(m, "echo second"))

        assert m.texts("user") == ["first", "crash", "second"]
        assert m.texts("agent") == ["echo first", "echo second"]

    async def test_a_refused_sandbox_mode_fails_each_restart_until_the_agent_applies_it(
        self, open_chat, tmp_path
    ):
        """The agent's default (``agent``) allows more than the user chose: a
        Restart must retry the launch mode, not start with that default."""
        refuse = tmp_path / "refuse"
        refuse.touch()
        m = await open_chat(
            argv=_sandbox_agent(refuse),
            initial_config=[ConfigIntent("read-only", category="mode", required=True)],
        )

        message = "Could not set the read-only mode, so the session did not start"
        assert m.status == "error"
        assert m.state["error"].startswith(message)
        [first] = m.of_type("error")

        def failed_again(earlier: dict[str, Any]) -> bool:
            return any(item["id"] != earlier["id"] for item in m.of_type("error"))

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" or failed_again(first))

        assert m.status == "error"
        assert m.state["error"].startswith(message)
        # Each start shows its own failure only, not the one before it.
        [second] = m.of_type("error")
        refused = await m.command("prompt", text="hello")
        assert refused["error"] == "The agent is not running. Use Restart to start it again."

        refuse.unlink()
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" or failed_again(second))

        assert m.status == "ready"
        assert m.of_type("error") == []
        assert {o["id"]: o["value"] for o in m.state["config"]} == {"mode": "read-only"}

    async def test_a_restart_after_a_crash_keeps_the_sandbox_mode_required(
        self, open_chat, tmp_path
    ):
        refuse = tmp_path / "refuse"
        m = await open_chat(
            argv=_sandbox_agent(refuse),
            initial_config=[ConfigIntent("read-only", category="mode", required=True)],
        )
        assert m.status == "ready"
        assert {o["id"]: o["value"] for o in m.state["config"]} == {"mode": "read-only"}
        await m.command("prompt", text="crash")
        await m.until(lambda: m.status == "error")
        refuse.touch()

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" or len(m.texts("error")) == 2)

        assert m.status == "error"
        assert m.state["error"].startswith(
            "Could not set the read-only mode, so the session did not start"
        )


class TestNewConversation:
    NOTICE = "Started a new conversation"

    async def _started_new(self, m: TimelineMirror, old_epoch: str | None) -> None:
        await m.until(lambda: m.epoch != old_epoch and m.status == "ready")

    async def test_starts_an_empty_conversation_with_the_settings_in_use(self, open_chat):
        m = await open_chat()
        assert (await m.command("set_config", config_id="model", value="fast"))["ok"] is True
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))
        old_epoch, old_id = m.epoch, m.state["acp_session_id"]
        old_pid = m.session.pid

        assert (await m.command("new_conversation"))["ok"] is True
        await self._started_new(m, old_epoch)

        assert m.state["acp_session_id"] not in (None, old_id)
        assert [item["type"] for item in m.items.values()] == ["notice"]
        assert _notices(m) == [self.NOTICE]
        assert {o["id"]: o["value"] for o in m.state["config"]}["model"] == "fast"
        assert m.session.pid != old_pid
        assert _fake_agent_pids() == {m.session.pid}

        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "You said: again"))
        assert m.texts("user") == ["again"]

    STORED = (
        "Claude Code keeps the previous one on your PC. To open it again, "
        "use Continue a session in New session."
    )

    @pytest.mark.parametrize(
        ("argv", "load_session_id", "first_prompt", "stored"),
        [
            (None, None, None, False),
            (None, "conv-1", None, True),
            (MINI_AGENT_ARGV, None, "hi", False),
        ],
        ids=["nothing-stored-yet", "resumed-session", "agent-without-load-session"],
    )
    async def test_notice_always_shows_and_names_the_stored_conversation_only_when_kept(
        self, open_chat, argv, load_session_id, first_prompt, stored
    ):
        m = await open_chat(argv=argv, load_session_id=load_session_id)
        if first_prompt is not None:
            await m.command("prompt", text=first_prompt)
            await m.until(lambda: m.status == "ready" and bool(m.texts("agent")))
        old_epoch = m.epoch

        assert (await m.command("new_conversation"))["ok"] is True
        await self._started_new(m, old_epoch)

        notices = m.of_type("notice")
        assert [n["title"] for n in notices] == [self.NOTICE]
        assert notices[0]["severity"] == "info"
        assert notices[0]["text"] == (self.STORED if stored else "")
        assert m.texts("user") == []
        assert m.state.get("title") != "Earlier session"

    async def test_a_second_request_while_one_starts_is_refused(self, open_chat):
        """Two taps in one tick (double tap, or two clients) must not start
        two agent processes."""
        m = await open_chat()
        old_epoch = m.epoch

        await m.session.handle_command(b'{"id": "n1", "op": "new_conversation"}')
        await m.session.handle_command(b'{"id": "n2", "op": "new_conversation"}')
        await m.until(lambda: {"n1", "n2"} <= m.results.keys())

        assert m.results["n1"]["ok"] is True
        assert m.results["n2"]["error"] == "The agent is already starting"
        await self._started_new(m, old_epoch)
        assert _fake_agent_pids() == {m.session.pid}

    async def test_a_running_turn_stops_and_a_message_sent_meanwhile_goes_to_the_new_one(
        self, open_chat, monkeypatch
    ):
        m = await open_chat()
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running")
        old_epoch = m.epoch
        spawn = m.session._spawn_with_install
        queue_at_spawn: list[list[str]] = []

        async def note_queue_then_spawn() -> bool:
            queue_at_spawn.append([q["text"] for q in m.session.timeline.state["queue"]])
            return await spawn()

        monkeypatch.setattr(m.session, "_spawn_with_install", note_queue_then_spawn)

        await m.session.handle_command(b'{"id": "n1", "op": "new_conversation"}')
        # One loop turn: the command claims the transition before its first await.
        await asyncio.sleep(0)
        sent = await m.command("prompt", text="also this")
        await m.until(lambda: "n1" in m.results)

        assert sent["data"]["queued"] is True
        assert m.results["n1"]["ok"] is True
        await m.until(lambda: m.epoch != old_epoch and "You said: also this" in m.texts("agent"))
        await m.until(lambda: m.status == "ready")
        assert m.texts("user") == ["also this"]
        assert _fake_agent_pids() == {m.session.pid}
        # Clients can see (and remove) the message until the new conversation sends it.
        assert queue_at_spawn == [["also this"]]
        assert m.state["queue"] == []

    @pytest.mark.parametrize("before", ["idle", "crashed", "running"])
    @pytest.mark.parametrize(
        "trigger",
        [{"op": "new_conversation"}, {"op": "prompt", "text": "/clear"}],
        ids=["command", "slash-clear"],
    )
    async def test_a_message_in_the_same_loop_turn_as_the_request_goes_to_the_new_one(
        self, open_chat, trigger, before
    ):
        """A burst of frames (iOS after a reconnect) is handled with no yield
        in between: the message must not start on the closing process, go
        into its turn by Send now, or be refused after a crash."""
        m = await open_chat()
        if before == "crashed":
            await m.command("prompt", text="crash now")
            await m.until(lambda: m.status == "error")
        elif before == "running":
            await m.command("prompt", text="slow")
            await m.until(lambda: m.status == "running")
        old_epoch = m.epoch

        await m.session.handle_command(orjson.dumps({"id": "n1", **trigger}))
        await m.session.handle_command(b'{"id": "p1", "op": "prompt", "text": "also this"}')
        queue_id = m.session.timeline.state["queue"][0]["id"]
        await m.session.handle_command(orjson.dumps({"id": "s1", "op": "steer", "queue_id": queue_id}))
        await m.until(lambda: {"n1", "p1", "s1"} <= m.results.keys())

        assert m.results["n1"]["ok"] is True
        assert m.results["p1"]["data"] == {"queued": True, "queue_id": queue_id}
        assert m.results["s1"]["data"] == {"steered": False}
        await m.until(lambda: m.epoch != old_epoch and "You said: also this" in m.texts("agent"))
        await m.until(lambda: m.status == "ready")
        assert m.texts("user") == ["also this"]
        assert _fake_agent_pids() == {m.session.pid}

    async def test_a_turn_answered_just_before_the_request_leaves_the_message_to_the_new_one(
        self, open_chat, monkeypatch
    ):
        """The agent's answer is in, but its turn runs on only after the
        request and a message in the same burst: that turn must not send the
        message on the closing process."""
        m = await open_chat()
        request = AcpConnection.request
        answered = asyncio.Event()
        resume = asyncio.get_running_loop().create_future()

        async def hold_the_first_answer(conn, method, params, timeout=None):
            result = await request(conn, method, params, timeout)
            if method == "session/prompt" and not answered.is_set():
                answered.set()
                await resume
            return result

        monkeypatch.setattr(AcpConnection, "request", hold_the_first_answer)
        await m.command("prompt", text="hi")
        await asyncio.wait_for(answered.wait(), 20)
        old_epoch = m.epoch

        # The turn wakes up first: it is in the loop's queue before the request's task.
        resume.set_result(None)
        await m.session.handle_command(b'{"id": "n1", "op": "new_conversation"}')
        await m.session.handle_command(b'{"id": "p1", "op": "prompt", "text": "also this"}')
        await m.until(lambda: {"n1", "p1"} <= m.results.keys())

        assert m.results["n1"]["ok"] is True
        assert m.results["p1"]["data"]["queued"] is True
        await m.until(lambda: m.epoch != old_epoch and "You said: also this" in m.texts("agent"))
        await m.until(lambda: m.status == "ready")
        assert m.texts("user") == ["also this"]
        assert _fake_agent_pids() == {m.session.pid}

    async def test_a_failure_while_starting_offers_restart(self, open_chat, monkeypatch):
        m = await open_chat()
        spawn = m.session._spawn_with_install
        failures = [RuntimeError("spawn broke")]

        async def fail_once_then_spawn() -> bool:
            if failures:
                raise failures.pop()
            return await spawn()

        monkeypatch.setattr(m.session, "_spawn_with_install", fail_once_then_spawn)

        result = await m.command("new_conversation")

        message = "Could not start a new conversation. Use Restart to try again."
        assert result["ok"] is False
        await m.until(lambda: m.status == "error")
        assert m.state["error"] == message
        assert m.texts("error") == [message]

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))

    async def test_slash_clear_starts_a_new_conversation_instead_of_a_prompt(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))
        old_epoch, old_id = m.epoch, m.state["acp_session_id"]

        result = await m.command("prompt", text="/Clear")
        await self._started_new(m, old_epoch)

        assert result["data"] == {"queued": False, "queue_id": None}
        assert m.state["acp_session_id"] not in (None, old_id)
        assert m.texts("user") == []

    async def test_an_agent_with_its_own_clear_gets_slash_clear_as_a_prompt(self, open_chat):
        m = await open_chat(argv=OWN_CLEAR_AGENT_ARGV)
        await m.until(
            lambda: any(
                c.get("description") == "Clear the history" for c in m.state.get("commands") or []
            )
        )
        assert [c["name"] for c in m.state["commands"]] == ["clear"]
        old_epoch = m.epoch

        await m.command("prompt", text="/clear")
        await m.until(_turn_done(m, "echo /clear"))

        assert m.epoch == old_epoch
        assert m.texts("user") == ["/clear"]


class _ForkOpener:
    """Stands in for ``SessionManager._open_chat_fork``: opens the forked ACP
    session as a new chat, with the config it is given, the way Continue a
    session opens a stored one. After ``hold()`` the next fork waits for
    ``release()`` before it opens."""

    def __init__(self, open_chat, **plan_fields: Any) -> None:
        self._open_chat = open_chat
        # The source chat's plan: the new chat runs the same agent.
        self._plan_fields = plan_fields
        self.calls: list[tuple[str, str | None, list[ConfigIntent]]] = []
        self.opened: list[TimelineMirror] = []
        self.entered = asyncio.Event()
        self._gate: asyncio.Future[None] | None = None

    def hold(self) -> None:
        self._gate = asyncio.get_running_loop().create_future()

    def release(self) -> None:
        assert self._gate is not None
        self._gate.set_result(None)

    async def __call__(
        self, acp_session_id: str, answer: str | None, initial_config: list[ConfigIntent]
    ) -> dict[str, Any]:
        self.calls.append((acp_session_id, answer, initial_config))
        self.entered.set()
        if self._gate is not None:
            await self._gate
        mirror = await self._open_chat(
            load_session_id=acp_session_id,
            fork_opener=self,
            fork_answer=answer,
            title_prefix="Fork: ",
            initial_config=list(initial_config),
            **{"fork_at_answer": True, **self._plan_fields},
        )
        self.opened.append(mirror)
        return {"session_id": mirror.session.session_id, "ui": "chat"}


def _fork_points(m: TimelineMirror) -> list[dict[str, Any]]:
    return [item for item in m.of_type("agent") if item.get("fork_point")]


def _record_requests(monkeypatch) -> list[tuple[str, Any]]:
    """Every request the chats send their agents from now on, as (method, params)."""
    sent: list[tuple[str, Any]] = []
    request = AcpConnection.request

    async def record(conn, method, params, timeout=None, **options):
        sent.append((method, params))
        return await request(conn, method, params, timeout, **options)

    monkeypatch.setattr(AcpConnection, "request", record)
    return sent


class TestFork:
    MISMATCH = "The fork may hold more of the conversation than you chose"

    @pytest.fixture(autouse=True)
    def _fork_store(self, tmp_path, monkeypatch):
        # The fake agent saves a fork there; the new chat's own process loads it.
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_STORE", str(tmp_path / "forks"))
        return tmp_path / "forks"

    async def test_a_fork_at_an_answer_opens_a_new_chat_that_ends_with_it(self, open_chat, monkeypatch):
        """The new chat holds the turns up to the chosen answer, with the
        settings in use and a title that reads apart from its source. The chat
        it came from stays as it is, and the copy in its process is closed."""
        opener = _ForkOpener(open_chat)
        m = await open_chat(fork_opener=opener, fork_at_answer=True)
        assert m.state["fork"] == {"chat": True, "at_answer": True}
        assert (await m.command("set_config", config_id="model", value="fast"))["ok"] is True
        for turns, text in enumerate(["same", "same", "other"], start=1):
            await m.command("prompt", text=text)
            await m.until(lambda: m.status == "ready" and len(_fork_points(m)) == turns)
        sent = _record_requests(monkeypatch)
        chosen = _fork_points(m)[1]

        result = await m.command("fork", item_id=chosen["id"])

        assert result["ok"] is True
        [(fork_id, answer, _config)] = opener.calls
        [fork] = opener.opened
        assert result["data"] == {
            "session_id": fork.session.session_id,
            "session": {"session_id": fork.session.session_id, "ui": "chat"},
        }
        [params] = [params for method, params in sent if method == "session/fork"]
        assert params["sessionId"] == m.state["acp_session_id"]
        point = params["_meta"]["jetbrains"]["air"]["fork"]
        # Two answers have this text: the second one is meant.
        assert point["messageFingerprint"] == answer == answer_fingerprint("You said: same")
        assert point["messageOccurrence"] == 2
        assert ("session/close", {"sessionId": fork_id}) in sent

        assert fork.texts("user") == ["same", "same"]
        assert [bool(item.get("fork_point")) for item in fork.of_type("agent")] == [True, True]
        assert self.MISMATCH not in _notices(fork)
        assert {o["id"]: o["value"] for o in fork.state["config"]}["model"] == "fast"
        assert m.texts("user") == ["same", "same", "other"]
        assert m.status == "ready"
        # The agent sends the fork's title in its replay.
        assert (m.state["title"], fork.state["title"]) == ("same", "Fork: same")
        assert fork.session.to_info().title == "Fork: same"

        old_epoch = fork.epoch
        assert (await fork.command("new_conversation"))["ok"] is True
        await fork.until(lambda: fork.epoch != old_epoch and fork.status == "ready")
        await fork.command("prompt", text="next")
        await fork.until(_turn_done(fork, "You said: next"))
        assert fork.state["title"] == "next"
        assert fork.session.to_info().title == "next"

    async def test_a_fork_is_handed_to_the_plan_before_the_new_chat_opens_it(self, open_chat):
        """A Claude Code Mode chat marks its fork (``after_fork``) before the
        new chat loads it; a failing hook does not stop the fork."""
        calls: list[tuple[str, str, int]] = []
        opener = _ForkOpener(open_chat)

        def after_fork(source: str, fork_id: str) -> None:
            calls.append((source, fork_id, len(opener.calls)))
            raise OSError("transcript is gone")

        m = await open_chat(fork_opener=opener, fork_at_answer=True, after_fork=after_fork)
        await m.command("prompt", text="hi")
        await m.until(lambda: m.status == "ready" and len(_fork_points(m)) == 1)

        result = await m.command("fork")

        assert result["ok"] is True
        [(fork_id, _answer, _config)] = opener.calls
        assert calls == [(m.state["acp_session_id"], fork_id, 0)]

    async def test_a_codex_fork_is_made_in_a_process_of_its_own_so_the_new_chat_can_open_it(
        self, open_chat, monkeypatch
    ):
        """Codex keeps a thread locked to the process that opened it until
        that process exits, ``session/close`` or not: a fork made on the
        chat's own connection could not open in the new chat."""
        plan = {"argv": fake_agent_argv("codex"), "fork_aside": True}
        opener = _ForkOpener(open_chat, **plan)
        m = await open_chat(fork_opener=opener, fork_at_answer=True, **plan)
        for text in ("one", "two"):
            await m.command("prompt", text=text)
            await m.until(_turn_done(m, f"You said: {text}"))
        request = AcpConnection.request
        forked_on: list[AcpConnection] = []

        async def record(conn, method, params, timeout=None, **options):
            if method == "session/fork":
                forked_on.append(conn)
            return await request(conn, method, params, timeout, **options)

        monkeypatch.setattr(AcpConnection, "request", record)

        result = await m.command("fork", item_id=_fork_points(m)[0]["id"])

        assert result["ok"] is True
        [fork] = opener.opened
        assert fork.status == "ready"
        assert fork.texts("user") == ["one"]
        [fork_conn] = forked_on
        assert fork_conn is not m.session._conn
        assert not fork_conn.alive
        await m.command("prompt", text="three")
        await m.until(_turn_done(m, "You said: three"))
        await fork.command("prompt", text="other")
        await fork.until(_turn_done(fork, "You said: other"))

    async def test_a_message_sent_while_the_fork_opens_waits_and_then_goes_to_this_chat(
        self, open_chat
    ):
        """The fork copies the chat as it was. A message sent meanwhile is
        queued and sent here after; a new conversation must not replace the
        session the fork is made from."""
        opener = _ForkOpener(open_chat)
        opener.hold()
        m = await open_chat(fork_opener=opener)
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))

        await m.session.handle_command(b'{"id": "f1", "op": "fork"}')
        await asyncio.wait_for(opener.entered.wait(), 20)
        sent = await m.command("prompt", text="also this")
        refused = await m.command("new_conversation")

        assert sent["data"]["queued"] is True
        assert [q["text"] for q in m.session.timeline.state["queue"]] == ["also this"]
        assert refused["ok"] is False
        assert refused["error"] == "Wait for the fork to open, then try again."

        opener.release()
        await m.until(lambda: "f1" in m.results)
        assert m.results["f1"]["ok"] is True
        await m.until(_turn_done(m, "You said: also this"))
        assert m.texts("user") == ["hi", "also this"]
        [fork] = opener.opened
        assert fork.texts("user") == ["hi"]

    async def test_a_fork_made_after_the_command_timed_out_is_closed_and_blocks_another_until_then(
        self, open_chat, monkeypatch
    ):
        """The agent still makes a fork the client gave up on: its copy is
        closed in this chat's process when it comes, and no new chat opens.
        Until then another fork is refused."""
        opener = _ForkOpener(open_chat)
        m = await open_chat(fork_opener=opener)
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))
        request = AcpConnection.request
        sent: list[tuple[AcpConnection, str, Any]] = []
        made: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        resume = asyncio.get_running_loop().create_future()
        closed = asyncio.Event()

        async def hold_the_first_fork(conn, method, params, timeout=None, **options):
            sent.append((conn, method, params))
            result = await request(conn, method, params, timeout, **options)
            if method == "session/fork" and not made.done():
                made.set_result(result["sessionId"])
                await resume
            elif method == "session/close":
                closed.set()
            return result

        monkeypatch.setattr(AcpConnection, "request", hold_the_first_fork)
        fork_timeout = fk.FORK_TIMEOUT
        monkeypatch.setattr(fk, "FORK_TIMEOUT", 0.01)

        late = await m.command("fork")
        refused = await m.command("fork")

        assert late["ok"] is False
        assert late["error"] == (
            "The agent did not make the fork in time. A copy may still appear in Continue a session in New session."
        )
        assert refused["ok"] is False
        assert refused["error"] == "The last fork is still being made. Try again in a moment."
        assert [method for _, method, _ in sent if method.startswith("session/")] == ["session/fork"]

        fork_id = await asyncio.wait_for(made, 20)
        resume.set_result(None)
        await asyncio.wait_for(closed.wait(), 20)

        [(fork_conn, _, _)] = [entry for entry in sent if entry[1] == "session/fork"]
        [(close_conn, _, close_params)] = [entry for entry in sent if entry[1] == "session/close"]
        assert close_params == {"sessionId": fork_id}
        assert close_conn is fork_conn
        assert opener.calls == []
        assert m.status == "ready"

        monkeypatch.setattr(fk, "FORK_TIMEOUT", fork_timeout)
        assert (await m.command("fork"))["ok"] is True
        assert len(opener.opened) == 1

    @pytest.mark.parametrize("case", ["nothing_yet", "turn_running", "stopped_answer", "unknown_item"])
    async def test_a_fork_that_cannot_be_made_is_refused_before_the_agent_is_asked(
        self, open_chat, monkeypatch, case
    ):
        opener = _ForkOpener(open_chat)
        m = await open_chat(fork_opener=opener, fork_at_answer=True)
        fields: dict[str, Any] = {}
        if case == "turn_running":
            await m.command("prompt", text="slow")
            await m.until(lambda: m.status == "running")
        elif case == "stopped_answer":
            # Only a turn that ended by itself has a final answer.
            await m.command("prompt", text="slow")
            await m.until(lambda: m.status == "running" and bool(m.texts("agent")))
            await m.command("cancel")
            await m.until(lambda: m.status == "ready")
            [partial] = m.of_type("agent")
            assert not partial.get("fork_point")
            fields = {"item_id": partial["id"]}
        elif case == "unknown_item":
            await m.command("prompt", text="hi")
            await m.until(_turn_done(m, "You said: hi"))
            fields = {"item_id": "m:999"}
        sent = _record_requests(monkeypatch)

        result = await m.command("fork", **fields)

        expected = {
            "nothing_yet": "Send a message first: there is nothing to fork yet.",
            "turn_running": session_mod.FORK_BUSY,
            "stopped_answer": STALE_POINT,
            "unknown_item": STALE_POINT,
        }[case]
        assert result["ok"] is False
        assert result["error"] == expected
        assert [method for method, _ in sent if method == "session/fork"] == []
        assert opener.calls == []

    async def test_an_agent_without_fork_offers_no_fork(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV, fork_opener=_ForkOpener(open_chat), fork_at_answer=True)
        await m.command("prompt", text="hi")
        await m.until(lambda: m.status == "ready" and bool(m.texts("agent")))

        assert m.state["fork"] == {"chat": False, "at_answer": False}
        assert _fork_points(m) == []
        result = await m.command("fork", item_id=m.of_type("agent")[-1]["id"])
        assert result["error"] == "Claude Code cannot fork a chat"

    @pytest.mark.parametrize(
        ("flavor", "kind"),
        [
            ("antigravity", SessionKind.ANTIGRAVITY),
            ("opencode", SessionKind.OPENCODE),
            ("pi", SessionKind.PI),
            ("junie", SessionKind.JUNIE),
        ],
    )
    async def test_an_agent_that_copies_the_whole_chat_forks_only_at_the_latest_finished_answer(
        self, open_chat, monkeypatch, flavor, kind
    ):
        """Its copy ends with the latest answer, so only that answer is a
        fork point: the mark moves after each finished turn, a running turn
        drops it, and a stopped or failed turn leaves none. The fork is asked
        without a point and opens with the whole chat."""
        plan = {"argv": fake_agent_argv(flavor), "kind": kind, "fork_at_answer": False}
        opener = _ForkOpener(open_chat, **plan)
        m = await open_chat(fork_opener=opener, **plan)
        assert m.state["fork"] == {"chat": True, "at_answer": True}

        await m.command("prompt", text="one")
        await m.until(_turn_done(m, "You said: one"))
        assert [item["text"] for item in _fork_points(m)] == ["You said: one"]
        await m.command("prompt", text="two")
        await m.until(_turn_done(m, "You said: two"))
        [older] = _fork_points(m)
        assert older["text"] == "You said: two"

        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and _says(m, "Working"))
        assert _fork_points(m) == []
        assert (await m.command("cancel"))["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state["cancelling"] is False)
        assert _fork_points(m) == []

        await m.command("prompt", text="fail")
        await m.until(lambda: m.status == "ready" and m.texts("user")[-1] == "fail")
        assert _fork_points(m) == []

        await m.command("prompt", text="three")
        await m.until(_turn_done(m, "You said: three"))
        [latest] = _fork_points(m)
        assert latest["text"] == "You said: three"
        sent = _record_requests(monkeypatch)

        stale = await m.command("fork", item_id=older["id"])

        assert stale["ok"] is False
        assert stale["error"] == STALE_POINT
        assert [method for method, _ in sent if method == "session/fork"] == []

        result = await m.command("fork", item_id=latest["id"])

        assert result["ok"] is True
        [params] = [params for method, params in sent if method == "session/fork"]
        assert params["sessionId"] == m.state["acp_session_id"]
        assert "_meta" not in params
        [(fork_id, answer, _config)] = opener.calls
        assert answer is None
        assert ("session/close", {"sessionId": fork_id}) in sent
        [fork] = opener.opened
        assert fork.state["fork"] == {"chat": True, "at_answer": True}
        assert fork.texts("user") == m.texts("user")
        assert [item["text"] for item in _fork_points(fork)] == ["You said: three"]
        assert self.MISMATCH not in _notices(fork)
        assert m.texts("user") == ["one", "two", "slow", "fail", "three"]

    async def test_an_answer_that_more_text_followed_is_refused_and_loses_its_fork_point(
        self, open_chat, monkeypatch
    ):
        """A late message after the turn ended: the whole copy would end with
        it, not with the answer the user chose."""
        m = await open_chat(argv=LATE_CHUNK_AGENT_ARGV, fork_opener=_ForkOpener(open_chat), fork_at_answer=False)
        assert m.state["fork"] == {"chat": True, "at_answer": True}
        await m.command("prompt", text="hi")
        await m.until(lambda: m.status == "ready" and "One more thing." in m.texts("agent"))
        [chosen] = _fork_points(m)
        assert chosen["text"] == "Done."
        sent = _record_requests(monkeypatch)

        result = await m.command("fork", item_id=chosen["id"])

        assert result["ok"] is False
        assert result["error"] == STALE_POINT
        await m.until(lambda: _fork_points(m) == [])
        assert [method for method, _ in sent if method == "session/fork"] == []

    @pytest.mark.parametrize("flavor", ["antigravity", "opencode", "pi", "junie"])
    async def test_a_replay_of_an_agent_that_copies_the_whole_chat_offers_only_its_last_answer(
        self, open_chat, _fork_store, flavor
    ):
        turns = [
            {"user": "Fix the login", "messages": [{"id": "a1", "text": "Fixed the null check."}]},
            {"user": "Add a test", "messages": [{"id": "a2", "text": "Added the test."}]},
            {"user": "Thanks", "messages": [{"id": "a3", "text": "Glad to help."}]},
        ]
        _fork_store.mkdir()
        (_fork_store / "fork-stored.json").write_bytes(orjson.dumps({"turns": turns}))

        m = await open_chat(
            argv=fake_agent_argv(flavor),
            load_session_id="fork-stored",
            fork_opener=_ForkOpener(open_chat),
            fork_at_answer=False,
        )

        assert {item["text"]: bool(item.get("fork_point")) for item in m.of_type("agent")} == {
            "Fixed the null check.": False,
            "Added the test.": False,
            "Glad to help.": True,
        }

        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and _says(m, "Working"))
        assert _fork_points(m) == []

    async def test_the_answer_of_a_turn_the_agent_wakes_for_takes_the_only_fork_point(
        self, open_chat, wake_windows
    ):
        m = await open_chat(
            argv=fake_agent_argv("antigravity"),
            kind=SessionKind.ANTIGRAVITY,
            fork_opener=_ForkOpener(open_chat),
            fork_at_answer=False,
            wakes_after_turn=True,
        )
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))
        assert [item["text"] for item in _fork_points(m)] == ["You said: hi"]
        await m.command("prompt", text="background")
        await m.until(lambda: m.status == "ready" and _says(m, "I started the tests in the background."))
        await m.until(lambda: m.status == "running")
        assert _fork_points(m) == []
        await m.until(lambda: _says(m, "The background tests passed."))

        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")

        assert [item["text"] for item in _fork_points(m)] == ["The background tests passed."]

    async def test_a_replay_offers_the_answer_of_each_finished_turn_but_not_of_a_stopped_one(
        self, open_chat, _fork_store
    ):
        """Claude Code replays a turn the user stopped as its partial answer
        and then a marker message: that answer is not a fork point."""
        turns = [
            {"user": "Fix the login", "messages": [{"id": "a1", "text": "Looking at login.py"}]},
            {"user": "[Request interrupted by user]", "messages": []},
            {"user": "Go on", "messages": [{"id": "a2", "text": "Fixed the null check."}]},
            {"user": "Thanks", "messages": [{"id": "a3", "text": "Glad to help."}]},
        ]
        _fork_store.mkdir()
        (_fork_store / "fork-stored.json").write_bytes(orjson.dumps({"turns": turns}))

        m = await open_chat(
            load_session_id="fork-stored", fork_opener=_ForkOpener(open_chat), fork_at_answer=True
        )

        assert {item["text"]: bool(item.get("fork_point")) for item in m.of_type("agent")} == {
            "Looking at login.py": False,
            "Fixed the null check.": True,
            "Glad to help.": True,
        }

    async def test_a_fork_that_does_not_end_with_the_chosen_answer_says_so(self, open_chat):
        """An agent that ignored the fork point copied more than the user chose."""
        m = await open_chat(load_session_id="conv-1", fork_answer=answer_fingerprint("An earlier answer"))

        notices = [n for n in m.of_type("notice") if n["title"] == self.MISMATCH]
        assert [n["severity"] for n in notices] == ["warning"]


class TestSyncAndStop:
    async def test_sync_replays_missed_events_or_sends_a_snapshot(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))
        session = m.session
        tl = session.timeline
        tl.flush()
        epoch, seq = tl.epoch, tl.seq
        await m.until(lambda: m.seq == seq)

        up_to_date = orjson.loads(session.sync_frame(epoch, seq))
        assert (up_to_date["t"], up_to_date["events"]) == ("events", [])

        missed = orjson.loads(session.sync_frame(epoch, seq - 2))
        assert [e["seq"] for e in missed["events"]] == [seq - 1, seq]

        snapshot = orjson.loads(session.sync_frame("another-epoch", 0))
        assert snapshot["t"] == "snapshot"
        assert {i["id"]: i for i in snapshot["items"]} == m.items

    async def test_stop_closes_the_agent(self, open_chat):
        m = await open_chat()
        pid = m.session.pid

        await m.session.stop()
        await m.until(lambda: "stopped" in m.session_events)

        assert m.session.state == SessionState.STOPPED
        assert m.status == "stopped"
        assert m.session.is_alive() is False
        assert not psutil.pid_exists(pid)


def _notices(m: TimelineMirror) -> list[str]:
    return [n.get("title", "") for n in m.of_type("notice")]


# Exits a moment after its input ends and logs that to argv[1]: an agent that
# is killed first logs nothing.
LATE_EXIT_AGENT = MINI_AGENT + r"""
import time
time.sleep(0.8)
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write("exited\n")
"""


@pytest.fixture
def late_exit(tmp_path, monkeypatch):
    """The log and the plan of an agent that exits later than every grace of
    the chat itself, but well inside the plan's ``min_close_grace``."""
    monkeypatch.setattr(session_mod, "CLOSE_TIMEOUT", 0.2)
    log = tmp_path / "exits.log"
    plan = {"argv": [sys.executable, "-c", LATE_EXIT_AGENT, str(log)], "min_close_grace": 20.0}
    return log, plan


class TestMinCloseGrace:
    """A Pi that is killed while it saves a renewed login loses the login."""

    @pytest.mark.parametrize("path", ["stop", "restart", "new_conversation", "unanswered_cancel"])
    async def test_the_agent_process_ends_on_its_own(self, open_chat, late_exit, monkeypatch, path):
        monkeypatch.setattr(session_mod, "CANCEL_GRACE", 0.1)
        log, plan = late_exit
        if path == "restart":
            # Restart takes only a chat that failed; this one has a live process.
            plan["initial_config"] = [ConfigIntent("no-such-mode", category="mode", required=True)]
        m = await open_chat(**plan)

        if path == "stop":
            await m.session.stop()
        elif path == "unanswered_cancel":
            await m.command("prompt", text="hang")
            await m.until(lambda: "Working" in m.texts("agent"))
            await m.command("cancel")
            await m.until(lambda: m.status == "error")
        else:
            assert (await m.command(path))["ok"] is True

        assert _methods(log) == ["exited"]

    async def test_the_end_of_the_pc_agent_waits_for_every_chat(self, open_chat, late_exit):
        log, plan = late_exit
        manager = SessionManager()
        # A log each: on Windows two appends at the same moment lose one.
        logs = [log.with_name(f"exits-{i}.log") for i in range(2)]
        for own_log in logs:
            m = await open_chat(**{**plan, "argv": [*plan["argv"][:-1], str(own_log)]})
            manager._sessions[m.session.session_id] = m.session

        await manager.stop_all()

        assert [_methods(own_log) for own_log in logs] == [["exited"], ["exited"]]

    async def test_the_end_of_the_pc_agent_waits_for_a_stop_that_already_runs(
        self, open_chat, late_exit
    ):
        """The stopped chat has left the session list by then."""
        log, plan = late_exit
        manager = SessionManager()
        m = await open_chat(**plan)
        manager._sessions[m.session.session_id] = m.session
        stop = asyncio.create_task(manager.stop_session(m.session.session_id))
        while manager.list_sessions():
            await asyncio.sleep(0)

        await manager.stop_all()

        assert _methods(log) == ["exited"]
        await stop

    @skip_if_not_linux
    @pytest.mark.parametrize("closing", [False, True], ids=["idle", "already-closing"])
    async def test_force_stop_does_not_wait(self, open_chat, late_exit, closing):
        """Also when a new conversation already waits for the process to exit."""
        log, plan = late_exit
        m = await open_chat(**plan)
        pid = m.session.pid
        if closing:
            conn = m.session._conn
            await m.session.handle_command(b'{"id": "n1", "op": "new_conversation"}')
            while conn._close_task is None:
                await asyncio.sleep(0)

        await m.session.stop(force=True)

        assert _methods(log) == []
        assert not psutil.pid_exists(pid)

    async def test_force_stop_cuts_a_stop_that_already_runs(self, open_chat, late_exit):
        log, plan = late_exit
        manager = SessionManager()
        m = await open_chat(**plan)
        manager._sessions[m.session.session_id] = m.session
        pid = m.session.pid
        stop = asyncio.create_task(manager.stop_session(m.session.session_id))
        while m.session._conn._close_task is None:
            await asyncio.sleep(0)

        await manager.stop_session(m.session.session_id, force=True)

        assert _methods(log) == []
        assert not psutil.pid_exists(pid)
        await stop


class TestAdapterInstall:
    SETUP = "Setting up the Claude Code chat on your PC"

    async def test_the_adapter_is_installed_before_the_first_start(self, open_chat):
        installs: list[int] = []

        def ensure() -> list[str]:
            installs.append(1)
            return fake_agent_argv()

        m = await open_chat(ensure_argv=ensure)

        assert m.status == "ready"
        assert installs == [1]
        assert self.SETUP not in _notices(m)
        assert m.session.pid is not None

    async def test_the_setup_notice_shows_while_installing_and_goes_away_after(self, open_chat):
        release = threading.Event()

        def ensure() -> list[str]:
            release.wait(20)
            return fake_agent_argv()

        m = await open_chat(ensure_argv=ensure, settle=False)
        try:
            await m.until(lambda: self.SETUP in _notices(m))
            assert m.status == "starting"
        finally:
            release.set()

        await m.until(lambda: m.status == "ready")

        assert self.SETUP not in _notices(m)

    async def test_each_start_shows_only_its_own_failure(self, open_chat):
        """A start that fails before the agent runs must not leave its error
        above the next try, nor above the chat once a try works."""
        outcomes: list[BaseException | None] = [
            AdapterInstallError("fail one"),
            AdapterInstallError("fail two"),
            None,
        ]

        def ensure() -> list[str]:
            failure = outcomes.pop(0)
            if failure is not None:
                raise failure
            return fake_agent_argv()

        m = await open_chat(ensure_argv=ensure)
        [first] = m.of_type("error")

        assert (await m.command("restart"))["ok"] is True
        await m.until(
            lambda: m.status == "error" and [i["id"] for i in m.of_type("error")] not in ([], [first["id"]])
        )
        assert len(m.of_type("error")) == 1

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")
        assert m.of_type("error") == []

    @pytest.mark.parametrize(
        "failure",
        [
            AdapterInstallError(f"Could not download {CODEX_ADAPTER.spec}: E404"),
            RuntimeError("the adapter folder is locked"),
        ],
        ids=["install-error", "unexpected-error"],
    )
    async def test_a_failed_install_drops_the_setup_notice(self, open_chat, failure):
        def ensure() -> list[str]:
            raise failure

        m = await open_chat(ensure_argv=ensure)

        assert m.status == "error"
        assert self.SETUP not in _notices(m)
        assert len(m.texts("error")) == 1

    async def test_a_failed_install_shows_the_error_and_restart_tries_again(self, open_chat):
        outcomes: list[Any] = [
            AdapterInstallError(f"Could not download {CODEX_ADAPTER.spec}: E404"),
            fake_agent_argv(),
        ]

        def ensure() -> list[str]:
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        m = await open_chat(ensure_argv=ensure)

        message = f"Could not download {CODEX_ADAPTER.spec}: E404"
        assert m.status == "error"
        assert m.state["error"] == message
        assert m.texts("error") == [message]
        refused = await m.command("prompt", text="hello")
        assert refused["error"] == "The agent is not running. Use Restart to start it again."

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")

        assert outcomes == []
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))

    async def test_an_unexpected_install_failure_also_offers_restart(self, open_chat):
        outcomes: list[Any] = [RuntimeError("the adapter folder is locked"), fake_agent_argv()]

        def ensure() -> list[str]:
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        m = await open_chat(ensure_argv=ensure)

        message = "Could not set up the chat: the adapter folder is locked"
        assert m.status == "error"
        assert m.state["error"] == message
        assert m.texts("error") == [message]

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")

        assert outcomes == []


class TestSteering:
    async def test_send_now_puts_a_queued_message_into_the_running_turn(self, open_chat):
        m = await open_chat()
        assert m.state["steering"] is True
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and bool(m.of_type("agent")))
        queued = await m.command("prompt", text="also check the README")

        steered = await m.command("steer", queue_id=queued["data"]["queue_id"])

        assert steered["data"] == {"steered": True}
        await m.until(lambda: m.state["queue"] == [] and len(m.texts("user")) == 2)
        assert m.texts("user") == ["slow", "also check the README"]
        await m.until(
            lambda: any("(Noted mid-turn: also check the README)" in t for t in m.texts("agent"))
        )
        assert m.status == "running"
        # The reply that was streaming goes on in its own item, above the new
        # message, and only the next one lands below.
        assert [i["type"] for i in m.items.values() if i["type"] in ("user", "agent")] == [
            "user", "agent", "user", "agent",
        ]
        reply, answer = m.texts("agent")
        assert reply.startswith("Working slowly")
        assert answer.startswith("(Noted mid-turn: also check the README)")

        await m.command("cancel")
        await m.until(lambda: m.status == "ready")
        # Steered, so never sent again as a prompt of its own.
        assert m.texts("user") == ["slow", "also check the README"]
        assert not any("You said:" in t for t in m.texts("agent"))

    async def test_an_agent_without_steering_keeps_the_message_queued(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)
        assert m.state["steering"] is False
        await m.command("prompt", text="hang")
        await m.until(lambda: "Working" in m.texts("agent"))
        queued = await m.command("prompt", text="later")
        queue_id = queued["data"]["queue_id"]

        refused = await m.command("steer", queue_id=queue_id)

        assert refused["error"] == "This agent cannot take a message during a turn"
        assert m.state["queue"] == [{"id": queue_id, "text": "later", "images": 0}]


    async def test_a_message_being_steered_is_neither_dequeued_nor_sent_by_the_queue(
        self, open_chat, tmp_path
    ):
        log = tmp_path / "agent.log"
        m = await open_chat(argv=_logging_agent(log))
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        queued = await m.command("prompt", text="later")
        queue_id = queued["data"]["queue_id"]
        # The agent never answers: the steer request stays in flight.
        await m.session.handle_command(orjson.dumps({"id": "s1", "op": "steer", "queue_id": queue_id}))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10
        while "_session/steering" not in _methods(log):
            assert loop.time() < deadline, _methods(log)
            await asyncio.sleep(0.02)

        refused = await m.command("dequeue", queue_id=queue_id)
        assert refused["error"] == "This message is being sent now"

        await m.command("cancel")
        await m.until(lambda: m.status == "ready")

        assert m.texts("user") == ["work"]
        assert _methods(log).count("session/prompt") == 1
        assert [q["id"] for q in m.state["queue"]] == [queue_id]
        assert "s1" not in m.results

    async def test_a_refused_send_now_after_the_turn_ended_sends_the_message_next(
        self, open_chat, tmp_path
    ):
        """The turn ended while Send now was in flight, so the queue skipped
        the message; the agent then refused it. It must not stay queued."""
        release = tmp_path / "release"
        m = await open_chat(argv=_late_steer_agent(release))
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        queued = await m.command("prompt", text="later")
        queue_id = queued["data"]["queue_id"]

        await m.session.handle_command(orjson.dumps({"id": "s1", "op": "steer", "queue_id": queue_id}))
        await m.until(lambda: m.status == "ready")
        assert [q["id"] for q in m.state["queue"]] == [queue_id]
        assert "s1" not in m.results
        release.touch()

        await m.until(lambda: "s1" in m.results)

        assert m.results["s1"]["error"] == "No turn to steer"
        assert m.state["queue"] == []
        assert m.texts("user") == ["work", "later"]
        await m.until(_turn_done(m, "echo later"))


def _statuses(frames: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for frame in frames:
        if frame["t"] == "snapshot" and "status" in frame["state"]:
            seen.append(frame["state"]["status"])
        elif frame["t"] == "events":
            seen += [
                ev["patch"]["status"]
                for ev in frame["events"]
                if ev["type"] == "state" and "status" in ev["patch"]
            ]
    return seen


class TestAntigravitySteering:
    """agy has no ``_session/steering``: Send now is a second ``session/prompt``,
    which agy takes by answering the running prompt ``end_turn`` at once."""

    async def test_send_now_hands_the_running_turn_over_to_the_new_prompt(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("antigravity"), steer_by_prompt=True)
        assert m.state["steering"] is True
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and bool(m.of_type("agent")))
        queued = await m.command("prompt", text="also check the README")
        before = len(m.frames)

        steered = await m.command("steer", queue_id=queued["data"]["queue_id"])

        assert steered["data"] == {"steered": True}
        await m.until(
            lambda: any("(Noted mid-turn: also check the README)" in t for t in m.texts("agent"))
        )
        assert m.state["queue"] == []
        assert m.texts("user") == ["slow", "also check the README"]
        # The first prompt's end_turn does not end the turn the user sees.
        assert m.status == "running"
        assert m.of_type("turn_end") == []
        assert "ready" not in _statuses(m.frames[before:])

        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        assert [t["stop_reason"] for t in m.of_type("turn_end")] == ["cancelled"]
        # Steered, so never sent again as a prompt of its own.
        assert m.texts("user") == ["slow", "also check the README"]
        assert not any("You said:" in t for t in m.texts("agent"))

    async def test_send_now_waits_while_a_request_is_open(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("antigravity"), steer_by_prompt=True)
        await m.command("prompt", text="permission")
        await m.until(lambda: bool(m.state.get("requests")))
        request = m.state["requests"][0]
        queued = await m.command("prompt", text="later")
        queue_id = queued["data"]["queue_id"]

        refused = await m.command("steer", queue_id=queue_id)

        assert refused["error"] == "Answer the open request first, then send the message"
        assert [q["id"] for q in m.state["queue"]] == [queue_id]
        assert m.state["requests"] == [request]

        await m.command("respond", request_id=request["id"], option_id="allow")
        await m.until(_turn_done(m, "You said: later"))

        assert m.texts("user") == ["permission", "later"]
        assert any("The build folder is gone." in t for t in m.texts("agent"))


class TestExternalTurns:
    """Codex's shared app-server: a message typed into Codex on the PC runs
    a turn this chat did not start (``threadStatus`` in ``_meta``)."""

    async def _external_turn_running(self, m: TimelineMirror) -> None:
        await m.command("prompt", text="external")
        await m.until(_turn_done(m, "Sure. Watch for a message from your PC next."))
        await m.until(lambda: "Message sent from another app on your PC" in _notices(m))
        assert m.status == "running"

    async def test_a_message_sent_meanwhile_waits_for_the_other_turn(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("codex"))
        await self._external_turn_running(m)

        queued = await m.command("prompt", text="hello")

        assert queued["data"]["queued"] is True
        await m.until(_turn_done(m, "You said: hello"))
        assert "This answer is for a message typed into Codex on the PC." in m.texts("agent")
        assert m.texts("user") == ["external", "hello"]
        assert m.state["queue"] == []

    async def test_the_other_turn_ending_makes_the_chat_ready(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("codex"))
        await self._external_turn_running(m)

        await m.until(lambda: m.status == "ready")

        assert m.state["turn_started_at"] is None
        assert "This answer is for a message typed into Codex on the PC." in m.texts("agent")

    async def test_stop_cancels_the_other_turn(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("codex"))
        await self._external_turn_running(m)

        cancelled = await m.command("cancel")

        assert cancelled["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready" and m.state["cancelling"] is False)
        assert "This answer is for a message typed into Codex on the PC." not in m.texts("agent")

    async def test_the_answer_of_the_other_turn_is_a_fork_point_unless_stopped_here(self, open_chat):
        """The other turn ends by itself (``threadStatus`` idle): its answer
        is a final one. After Stop in this chat, its answer is not."""
        m = await open_chat(
            argv=fake_agent_argv("codex"), fork_opener=_ForkOpener(open_chat), fork_at_answer=True
        )
        assert m.state["fork"] == {"chat": True, "at_answer": True}
        own = "Sure. Watch for a message from your PC next."
        other = "This answer is for a message typed into Codex on the PC."
        await self._external_turn_running(m)

        await m.until(lambda: m.status == "ready" and other in m.texts("agent"))

        assert [item["text"] for item in _fork_points(m)] == [own, other]

        await m.command("prompt", text="external")
        await m.until(lambda: m.status == "running" and len(m.of_type("agent")) == 4)
        assert (await m.command("cancel"))["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready" and m.state["cancelling"] is False)

        assert [item["text"] for item in _fork_points(m)] == [own, other, own]

    async def test_a_stop_the_other_app_never_answers_frees_the_chat(self, open_chat, monkeypatch):
        """Its app-server went away: no idle status ever comes."""
        monkeypatch.setattr(session_mod, "CANCEL_GRACE", 0.5)
        m = await open_chat(argv=SHARED_HOST_AGENT_ARGV)
        await m.command("prompt", text="external")
        await m.until(
            lambda: m.status == "running" and "Message sent from another app on your PC" in _notices(m)
        )
        queued = await m.command("prompt", text="hello")
        assert queued["data"]["queued"] is True

        cancelled = await m.command("cancel")

        assert cancelled["data"] == {"cancelled": True}
        assert m.state["cancelling"] is True
        await m.until(_turn_done(m, "echo hello"))
        assert m.texts("user") == ["external", "hello"]
        assert m.state["cancelling"] is False
        assert m.state["queue"] == []

    async def test_a_turn_running_when_the_chat_opens_holds_the_first_message(self, open_chat):
        m = await open_chat(argv=[*SHARED_HOST_AGENT_ARGV, "--busy-at-start"], initial_prompt="hello")

        await m.until(
            lambda: m.status == "running" and [q["text"] for q in m.state["queue"]] == ["hello"]
        )
        assert "Message sent from another app on your PC" in _notices(m)
        assert m.texts("user") == []

        await m.until(_turn_done(m, "echo hello"))
        assert m.texts("user") == ["hello"]
        assert m.state["queue"] == []


class TestCodexChat:
    async def test_a_turn_the_provider_fails_shows_its_text_then_one_plain_error(self, open_chat):
        """codex-acp streams the provider's reason as text, then fails the
        prompt with a generic "Internal error"."""
        m = await open_chat(
            argv=fake_agent_argv("codex"),
            kind=SessionKind.CODEX,
            error_hints=CODEX_ERROR_HINTS,
            fork_opener=_ForkOpener(open_chat),
            fork_at_answer=True,
        )
        await m.command("prompt", text="hello")
        await m.until(lambda: m.status == "ready" and len(_fork_points(m)) == 1)
        before = set(m.items)

        await m.command("prompt", text="please fail")
        await m.until(
            lambda: "turn_failed" in m.attention and m.status == "ready" and bool(m.of_type("error"))
        )

        shown = [(i["type"], i["text"].strip()) for i in m.items.values() if i["id"] not in before]
        assert shown == [
            ("user", "please fail"),
            ("agent", "The model request failed (fake error)"),
            ("error", "The Codex turn failed."),
        ]
        assert m.session.to_info().attention == "turn_failed"
        assert {item["id"] for item in _fork_points(m)} <= before

    @pytest.mark.parametrize(
        ("effort", "in_use"), [("low", "low"), ("max", "medium")], ids=["offered", "not-offered"]
    )
    async def test_a_continued_chat_keeps_its_model_and_takes_the_mode_and_an_effort_it_offers(
        self, open_chat, monkeypatch, effort, in_use
    ):
        """codex-acp loads a thread with its saved model. The wizard sends no
        model then, so the chat must not set one."""
        sent = _record_requests(monkeypatch)
        options = CodexOptions(sandbox="read-only", approval="on-request", reasoning_effort=effort)

        m = await open_chat(
            argv=fake_agent_argv("codex"),
            kind=SessionKind.CODEX,
            load_session_id="external-1111",
            initial_config=codex_config_intents(options),
        )

        assert m.status == "ready"
        values = {o["id"]: o["value"] for o in m.state["config"]}
        assert (values["mode"], values["reasoning_effort"]) == ("read-only", in_use)
        set_ids = [p["configId"] for method, p in sent if method == "session/set_config_option"]
        assert "model" not in set_ids


class TestCodexAsyncQuestion:
    """codex-acp relays ``request_user_input_async`` as a form
    (``_meta.codex.delivery: "async"``) that does not hold the turn: the
    card shows while Codex works on, and goes when the turn ends."""

    async def test_the_card_shows_while_the_turn_runs_and_the_answer_goes_back(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_ASYNC_WORK", "30")
        m = await open_chat(argv=fake_agent_argv("codex"))
        await m.command("prompt", text="async question")
        await m.until(lambda: bool(m.state.get("requests")))
        (request,) = m.state["requests"]

        assert request["kind"] == "form"
        assert [f["key"] for f in request["fields"]] == ["question_0", "question_0_note"]
        await m.until(lambda: "awaiting_permission" in m.attention)
        before = "".join(m.texts("agent")).count("Working")
        await m.until(lambda: "".join(m.texts("agent")).count("Working") > before)
        assert m.status == "running"

        ok = await m.command(
            "respond",
            request_id=request["id"],
            action="accept",
            values={"question_0": "Production", "question_0_note": "after the tests"},
        )

        assert ok["ok"] is True
        said = 'Using your answer: {"question_0": "Production", "question_0_note": "after the tests"}'
        await m.until(lambda: m.status == "ready" and _says(m, said))
        assert m.state["requests"] == []

    async def test_an_unanswered_card_is_withdrawn_when_the_turn_ends(self, open_chat, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_ASYNC_WORK", "0.3")
        m = await open_chat(argv=fake_agent_argv("codex"))

        await m.command("prompt", text="async question")
        await m.until(lambda: m.status == "ready" and _says(m, "No answer came, so I used Staging."))

        assert _asked(m.frames)
        assert m.state["requests"] == []
        assert m.session.to_info().attention != "awaiting_permission"
        request_id = next(
            ev["patch"]["requests"][0]["id"]
            for f in m.frames
            if f["t"] == "events"
            for ev in f["events"]
            if ev["type"] == "state" and ev["patch"].get("requests")
        )
        late = await m.command("respond", request_id=request_id, action="decline")
        assert late["error"] == "This request was already answered"

    async def test_a_decline_while_the_turn_runs_goes_back_at_once_and_the_turn_ends(
        self, open_chat, monkeypatch
    ):
        """codex-acp passes a decline into the running turn."""
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_ASYNC_WORK", "30")
        m = await open_chat(argv=fake_agent_argv("codex"))
        await m.command("prompt", text="async question")
        await m.until(lambda: bool(m.state.get("requests")))
        (request,) = m.state["requests"]
        # The title the agent sends at the start of the turn shows before its end.
        assert (m.status, m.state.get("title")) == ("running", "async question")

        ok = await m.command("respond", request_id=request["id"], action="decline")

        assert ok["ok"] is True
        assert m.state["requests"] == []
        await m.until(lambda: m.status == "ready" and _says(m, "No answer, so I used Staging."))
        assert not _says(m, "No answer came")
        assert m.session.to_info().attention != "awaiting_permission"


def _sent_items(m: TimelineMirror, item_id: str) -> list[dict[str, Any]]:
    """Each full copy of the item the session sent, in order."""
    return [
        ev["item"]
        for f in m.frames
        if f["t"] == "events"
        for ev in f["events"]
        if ev["type"] == "item" and ev["item"]["id"] == item_id
    ]


_RUNNING_MAKE = {
    "sessionUpdate": "tool_call",
    "toolCallId": "make",
    "title": "make",
    "kind": "execute",
    "status": "pending",
}
_AGENT_TEXT = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Still running."}}


def _agent_sends(m: TimelineMirror, update: dict[str, Any]) -> None:
    """Apply one ``session/update`` as if ``MINI_AGENT`` sent it."""
    m.session._on_notification("session/update", {"sessionId": "mini", "update": update})


def _whole_output(tool: str, text: str, **fields: Any) -> dict[str, Any]:
    """An update the way Copilot sends command output: all of it so far, as
    ``content``."""
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": tool,
        **fields,
        "content": [{"type": "content", "content": {"type": "text", "text": text}}],
    }


class TestCommandOutput:
    async def test_terminal_output_becomes_one_console_part(self, open_chat, monkeypatch):
        monkeypatch.setattr(session_mod, "CONSOLE_RENDER_INTERVAL", 0.05)
        m = await open_chat(argv=fake_agent_argv("codex"))

        await m.command("prompt", text="tools")
        await m.until(_turn_done(m, "Done: I updated `main()` and the tests pass."))

        run = next(t for t in m.of_type("tool") if t["title"] == "pytest -q")
        assert run["status"] == "completed"
        assert run["content"] == [
            {
                "type": "text",
                "text": (
                    "```console\n"
                    "============ test session starts ============\n"
                    "collected 4 items\n"
                    "\n"
                    "tests/test_app.py ....\n"
                    "\n"
                    "4 passed in 0.12s\n"
                    "```"
                ),
            }
        ]
        sent = [
            ev["item"]
            for f in m.frames
            if f["t"] == "events"
            for ev in f["events"]
            if ev["type"] == "item" and ev["item"]["id"] == run["id"]
        ]
        assert all(p["type"] != "terminal" for item in sent for p in item["content"])
        running = [
            p["text"]
            for item in sent
            if item["status"] == "in_progress"
            for p in item["content"]
            if p["type"] == "text"
        ]
        assert any(
            text.startswith("```console\n============ test session starts") and "4 passed" not in text
            for text in running
        ), running

    async def test_output_alone_waits_for_the_render_and_other_changes_go_out_at_once(
        self, open_chat, monkeypatch
    ):
        """No render runs here before the command ends: only the start, the
        new title and the end re-send the tool, not each output chunk."""
        monkeypatch.setattr(session_mod, "CONSOLE_RENDER_INTERVAL", 3600.0)
        m = await open_chat(argv=CONSOLE_AGENT_ARGV)

        await m.command("prompt", text="retitle")
        await m.until(lambda: m.status == "ready" and m.items.get("make", {}).get("status") == "completed")

        sent = _sent_items(m, "make")
        assert [(item["status"], item["title"]) for item in sent] == [
            ("in_progress", "make"),
            ("in_progress", "make test"),
            ("completed", "make test"),
        ]
        [part] = m.items["make"]["content"]
        assert "line 0" in part["text"] and "done" in part["text"]

    async def test_whole_output_updates_wait_for_their_frame_and_other_changes_go_out_at_once(
        self, open_chat, monkeypatch
    ):
        """Copilot sends the whole output so far with each chunk. No frame is
        due here before the command ends: only the start, the new title and
        the end re-send the tool."""
        monkeypatch.setattr(session_mod, "CONSOLE_RENDER_INTERVAL", 3600.0)
        m = await open_chat(argv=MINI_AGENT_ARGV)
        _agent_sends(m, _RUNNING_MAKE)
        await m.until(lambda: "make" in m.items)

        _agent_sends(m, _whole_output("make", "line 0\n"))
        _agent_sends(m, _whole_output("make", "line 0\nline 1\n"))
        # A frame from the two updates above would come no later than this text.
        _agent_sends(m, _AGENT_TEXT)
        await m.until(lambda: _AGENT_TEXT["content"]["text"] in m.texts("agent"))
        assert len(_sent_items(m, "make")) == 1

        _agent_sends(m, _whole_output("make", "line 0\nline 1\nline 2\n", title="make test"))
        await m.until(lambda: m.items["make"]["title"] == "make test")
        _agent_sends(
            m,
            _whole_output(
                "make",
                "line 0\nline 1\nline 2\ndone\n<shellId: 0 completed with exit code 0>",
                status="completed",
            ),
        )
        await m.until(lambda: m.items["make"]["status"] == "completed")

        assert [(item["status"], item["title"], item["content"]) for item in _sent_items(m, "make")] == [
            ("pending", "make", []),
            ("pending", "make test", [{"type": "text", "text": "line 0\nline 1\nline 2\n"}]),
            (
                "completed",
                "make test",
                [{"type": "text", "text": "```console\nline 0\nline 1\nline 2\ndone\n```"}],
            ),
        ]

    async def test_whole_output_goes_out_one_frame_later_and_the_end_drops_a_frame_not_yet_sent(
        self, open_chat, monkeypatch
    ):
        # The frame of an output update is due on the next loop pass.
        monkeypatch.setattr(session_mod, "CONSOLE_RENDER_INTERVAL", 0.0)
        m = await open_chat(argv=MINI_AGENT_ARGV)
        _agent_sends(m, _RUNNING_MAKE)
        await m.until(lambda: "make" in m.items)

        _agent_sends(m, _whole_output("make", "line 0\n"))
        _agent_sends(m, _whole_output("make", "line 0\nline 1\n"))
        await m.until(lambda: bool(m.items["make"]["content"]))

        _agent_sends(m, _whole_output("make", "line 0\nline 1\nline 2\n"))
        _agent_sends(
            m,
            _whole_output(
                "make", "line 0\nline 1\nline 2\n<shellId: 0 completed with exit code 0>", status="completed"
            ),
        )
        # A frame the end did not cancel would come no later than this text.
        _agent_sends(m, _AGENT_TEXT)
        await m.until(lambda: _AGENT_TEXT["content"]["text"] in m.texts("agent"))

        assert [(item["status"], item["content"]) for item in _sent_items(m, "make")] == [
            ("pending", []),
            ("pending", [{"type": "text", "text": "line 0\nline 1\n"}]),
            ("completed", [{"type": "text", "text": "```console\nline 0\nline 1\nline 2\n```"}]),
        ]

    async def test_the_least_recently_updated_command_loses_its_output_first(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setattr(session_mod, "CONSOLE_RENDER_INTERVAL", 3600.0)
        monkeypatch.setattr(session_mod, "CONSOLE_TOOLS_MAX", 2)
        m = await open_chat(argv=CONSOLE_AGENT_ARGV)

        await m.command("prompt", text="interleave")
        await m.until(
            lambda: m.status == "ready"
            and all(m.items.get(t, {}).get("status") == "completed" for t in ("a", "b", "c"))
        )

        def output(tool: str) -> str:
            return "".join(p.get("text", "") for p in m.items[tool]["content"])

        assert "a1\na2\na3" in output("a")
        assert "b1" not in output("b") and "b2" in output("b")


_CODE = 'await tools.bash({command: "make"});\n'
_SCRIPT_PART = {"type": "text", "text": '```js\nawait tools.bash({command: "make"});\n```'}


def _text_update(tool: str, text: str, **fields: Any) -> dict[str, Any]:
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": tool,
        **fields,
        "content": [{"type": "content", "content": {"type": "text", "text": text}}],
    }


class TestCodeModeScripts:
    """A Code Mode call (Pi's ``codemode``, OpenCode's ``execute``) shows as a
    script: later updates do not repeat its input, so the session keeps it."""

    _START = {
        "sessionUpdate": "tool_call",
        "toolCallId": "cm-1",
        "title": "codemode",
        "kind": "other",
        "status": "in_progress",
        "rawInput": {"code": _CODE},
    }

    async def test_the_script_stays_below_the_output_of_each_later_update(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)
        _agent_sends(m, self._START)
        await m.until(lambda: "cm-1" in m.items)

        assert m.items["cm-1"]["title"] == "Run script"
        assert m.items["cm-1"]["subtitle"] == "Calls bash"
        assert m.items["cm-1"]["content"] == [_SCRIPT_PART]

        _agent_sends(m, _text_update("cm-1", "building", title="codemode"))
        _agent_sends(m, _text_update("cm-1", "built", status="completed"))
        await m.until(lambda: m.items["cm-1"]["status"] == "completed")

        tool = m.items["cm-1"]
        assert tool["title"] == "Run script"
        assert tool["input"] is None
        assert tool["content"] == [{"type": "text", "text": "built"}, _SCRIPT_PART]

    async def test_a_failed_script_shows_its_error_and_the_script(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)
        _agent_sends(m, self._START)
        await m.until(lambda: "cm-1" in m.items)

        _agent_sends(
            m,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "cm-1",
                "status": "failed",
                "rawOutput": "ReferenceError: x is not defined",
            },
        )
        await m.until(lambda: m.items["cm-1"]["status"] == "failed")

        assert m.items["cm-1"]["content"] == [
            {"type": "text", "text": "ReferenceError: x is not defined"},
            _SCRIPT_PART,
        ]

    async def test_a_permission_request_for_a_script_shows_the_script(self, open_chat):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)
        call = {
            "method": "session/request_permission",
            "params": {
                "sessionId": "asks",
                "toolCall": {
                    "toolCallId": "cm-2",
                    "title": "execute",
                    "name": "execute",
                    "kind": "other",
                    "rawInput": {"code": _CODE},
                },
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
                ],
            },
        }

        await m.command("prompt", text=orjson.dumps(call).decode())
        await m.until(lambda: bool(m.state.get("requests")))

        request = m.state["requests"][0]
        assert (request["kind"], request["title"]) == ("permission", "Run script")
        assert request["subtitle"] == "Calls bash"
        assert request["content"] == [_SCRIPT_PART]


class TestSharedHost:
    @pytest.mark.parametrize(
        ("shared", "busy", "sent"),
        [
            (True, True, ["session/cancel"]),
            (True, False, []),
            (False, False, ["session/close"]),
        ],
        ids=["shared-own-turn", "shared-idle", "private"],
    )
    async def test_closing_the_chat(self, open_chat, tmp_path, shared, busy, sent):
        """On a shared host, ``session/close`` would also end the session for
        the other apps: only this chat's own turn is cancelled."""
        log = tmp_path / "agent.log"
        m = await open_chat(argv=_logging_agent(log), shared_host=shared)
        if busy:
            await m.command("prompt", text="work")
            await m.until(lambda: "Working" in m.texts("agent"))

        await m.session.stop()

        assert m.session.state == SessionState.STOPPED
        assert [x for x in _methods(log) if x in ("session/cancel", "session/close")] == sent

    async def test_a_new_conversation_lets_the_other_app_stop_the_own_turn_first(
        self, open_chat, tmp_path, monkeypatch
    ):
        """Closing this process does not stop the turn in the shared server:
        the agent must answer ``session/cancel`` before the old process closes."""
        log = tmp_path / "agent.log"
        m = await open_chat(argv=_logging_agent(log), shared_host=True)
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        turn = m.session._turn_task
        old_epoch = m.epoch
        close = AcpConnection.close
        at_close: list[tuple[bool, list[str]]] = []

        async def note_turn_then_close(conn, grace=2.0, **options):
            if not at_close:
                at_close.append((turn.done() and not turn.cancelled(), _methods(log)))
            await close(conn, grace, **options)

        monkeypatch.setattr(AcpConnection, "close", note_turn_then_close)

        assert (await m.command("new_conversation"))["ok"] is True
        await m.until(lambda: m.epoch != old_epoch and m.status == "ready")

        ended_by_the_agent, methods = at_close[0]
        assert ended_by_the_agent
        assert "session/cancel" in methods
        assert "session/close" not in _methods(log)


# Logs each request as one JSON line ``{"method", "params"}`` to argv[1], after
# one line ``{"argv": [...], "env": ...}`` per process with the arguments after
# argv[2] and its variable ``MOBAIDE_TEST_START``.
# argv[2] ``dirs`` advertises ``sessionCapabilities.additionalDirectories``.
PARAMS_AGENT = r"""
import json, os, sys
log = open(sys.argv[1], "a", encoding="utf-8")
start = {"argv": sys.argv[3:], "env": os.environ.get("MOBAIDE_TEST_START")}
log.write(json.dumps({"method": None, **start}) + "\n")
log.flush()
session_caps = {"additionalDirectories": {}} if sys.argv[2] == "dirs" else {}

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    log.write(json.dumps({"method": method, "params": msg.get("params")}) + "\n")
    log.flush()
    if method == "initialize":
        caps = {"loadSession": True, "sessionCapabilities": session_caps}
        result = {"protocolVersion": 1, "agentCapabilities": caps}
    elif method == "session/new":
        result = {"sessionId": "params-1"}
    elif method == "session/load":
        result = {}
    elif method == "session/prompt":
        if any(block.get("text") == "crash" for block in msg["params"]["prompt"]):
            sys.exit(3)
        send({"method": "session/update", "params": {"sessionId": "params-1", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "done"}}}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _params_agent(log, *, advertises_dirs: bool) -> list[str]:
    return [sys.executable, "-c", PARAMS_AGENT, str(log), "dirs" if advertises_dirs else "none"]


def _setup_params(log) -> dict[str, Any]:
    for line in log.read_text(encoding="utf-8").splitlines():
        entry = orjson.loads(line)
        if entry["method"] in ("session/new", "session/load"):
            return entry["params"]
    raise AssertionError("the agent got neither session/new nor session/load")


def _setups(log) -> list[tuple[str, dict[str, Any]]]:
    """Every ``session/new`` and ``session/load`` the agent got, in order."""
    entries = [orjson.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [
        (entry["method"], entry["params"])
        for entry in entries
        if entry["method"] in ("session/new", "session/load")
    ]


def _starts(log) -> list[tuple[list[str], list[str]]]:
    """Of each agent process, in order: the start arguments it got on top of
    the plan's, and the names of the ``mcpServers`` lent to it."""
    starts: list[tuple[list[str], list[str]]] = []
    for line in log.read_text(encoding="utf-8").splitlines():
        entry = orjson.loads(line)
        if "argv" in entry:
            starts.append((entry["argv"], []))
        elif entry["method"] in ("session/new", "session/load"):
            starts[-1][1].extend(server["name"] for server in entry["params"]["mcpServers"])
    return starts


class TestAdditionalDirectories:
    @pytest.mark.parametrize("load_session_id", [None, "conv-9"], ids=["new", "load"])
    async def test_extra_folders_go_to_an_agent_that_takes_them(
        self, open_chat, tmp_path, load_session_id
    ):
        log = tmp_path / "agent.log"

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=True),
            additional_dirs=["/srv/shared", "/srv/docs"],
        )

        assert m.status == "ready"
        params = _setup_params(log)
        assert params["cwd"] == str(tmp_path)
        assert params["additionalDirectories"] == ["/srv/shared", "/srv/docs"]


class TestRichAnswers:
    """The ``show_card`` tool server (``mobaide/acp/cards``) in the session setup."""

    @pytest.mark.parametrize("load_session_id", [None, "conv-9"], ids=["new", "load"])
    async def test_no_server_is_lent_unless_the_plan_asks(self, open_chat, tmp_path, load_session_id):
        log = tmp_path / "agent.log"

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=False),
            sdk_allowed_tools=True,
            card_args=card_lend.copilot_allow_args,
        )

        assert m.status == "ready"
        params = _setup_params(log)
        assert params["mcpServers"] == []
        assert "_meta" not in params
        assert _starts(log) == [([], [])]

    @pytest.mark.parametrize("load_session_id", [None, "conv-9"], ids=["new", "load"])
    @pytest.mark.parametrize("names_allowed_tools", [True, False], ids=["claude", "codex"])
    async def test_the_card_server_goes_to_the_agent_with_the_session(
        self, open_chat, tmp_path, load_session_id, names_allowed_tools
    ):
        """Only an agent that takes the Agent SDK's ``allowedTools`` gets the
        tool named there, so that it runs the tool without asking."""
        log = tmp_path / "agent.log"

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=False),
            rich_answers=True,
            sdk_allowed_tools=names_allowed_tools,
        )

        assert m.status == "ready"
        params = _setup_params(log)
        [server] = params["mcpServers"]
        assert server == card_lend.stdio_server(m.session.session_id)
        assert re.fullmatch(r"mobaide_cards_[0-9a-f]{6}", server["name"])
        assert (server["command"], server["args"][0], server["env"]) == (sys.executable, "-I", [])
        if names_allowed_tools:
            tool = f"mcp__{server['name']}__show_card"
            assert params["_meta"] == {"claudeCode": {"options": {"allowedTools": [tool]}}}
        else:
            assert "_meta" not in params

    async def test_the_card_tool_joins_the_sdk_options_of_the_plan(self, open_chat, tmp_path):
        log = tmp_path / "agent.log"
        sdk_options = {"debug": True, "allowedTools": ["Read"]}

        m = await open_chat(
            argv=_params_agent(log, advertises_dirs=False),
            hook_port=HOOK_PORT,
            claude_sdk_options=sdk_options,
            rich_answers=True,
            sdk_allowed_tools=True,
        )

        assert m.status == "ready"
        params = _setup_params(log)
        tool = f"mcp__{params['mcpServers'][0]['name']}__show_card"
        assert params["_meta"]["claudeCode"]["options"] == {
            "debug": True,
            "settings": chat_hook_settings(m.session.session_id, HOOK_PORT),
            "allowedTools": ["Read", tool],
        }
        # The plan serves every restart of the chat: the tool is not added to it.
        assert sdk_options == {"debug": True, "allowedTools": ["Read"]}

    @pytest.mark.parametrize("load_session_id", [None, "conv-9"], ids=["new", "load"])
    async def test_no_server_is_lent_while_the_relay_switch_is_off(
        self, open_chat, tmp_path, load_session_id
    ):
        log = tmp_path / "agent.log"

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=False),
            rich_answers=True,
            sdk_allowed_tools=True,
            cards_allowed=lambda: False,
        )

        assert m.status == "ready"
        params = _setup_params(log)
        assert params["mcpServers"] == []
        assert "_meta" not in params
        assert m.state["rich_answers"] is False

    async def test_a_running_agent_keeps_its_tool_and_a_restart_follows_the_switch(self, open_chat):
        allowed = True
        m = await open_chat(rich_answers=True, sdk_allowed_tools=True, cards_allowed=lambda: allowed)
        assert m.state["rich_answers"] is True

        allowed = False
        await m.command("prompt", text="card")
        await m.until(_turn_done(m, "Pick a planet in the card."))
        assert any("card" in item for item in m.of_type("tool"))

        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")
        assert m.state["rich_answers"] is False
        await m.command("prompt", text="card")
        await m.until(_turn_done(m, "This chat has no card tool."))

    async def test_each_start_of_the_agent_decides_on_the_tool_and_its_start_rule(
        self, open_chat, tmp_path
    ):
        """Copilot runs the tool without asking only by a rule in its start
        arguments: the rule goes with the tool, for this chat's server alone,
        and a restart under the kill switch has neither."""
        log = tmp_path / "agent.log"
        allowed = True
        m = await open_chat(
            argv=_params_agent(log, advertises_dirs=False),
            rich_answers=True,
            card_form=card_forms.COPILOT,
            card_args=card_lend.copilot_allow_args,
            cards_allowed=lambda: allowed,
        )

        for allowed in (False, True):
            await m.command("prompt", text="crash")
            await m.until(lambda: m.status == "error")
            assert (await m.command("restart"))["ok"] is True
            await m.until(lambda: m.status == "ready")
            assert m.state["rich_answers"] is allowed

        server = card_lend.server_name(m.session.session_id)
        lent = ([f"--allow-tool={server}(show_card)"], [server])
        assert _starts(log) == [lent, ([], []), lent]

    async def test_the_kill_switch_keeps_the_tool_out_of_the_variables_of_opencode(
        self, open_chat, tmp_path
    ):
        """OpenCode 2 reads the server from its process, not from the session
        setup: the switch must hold at the start of a new and a restarted chat."""
        plan = await _card_plan("opencode", tmp_path)
        allowed = False
        new = await open_chat(**plan, cards_allowed=lambda: allowed)
        allowed = True
        restarted = await open_chat(**plan, cards_allowed=lambda: allowed)
        assert (new.state["rich_answers"], restarted.state["rich_answers"]) == (False, True)

        allowed = False
        await restarted.command("prompt", text="crash")
        await restarted.until(lambda: restarted.status == "error")
        assert (await restarted.command("restart"))["ok"] is True
        await restarted.until(lambda: restarted.status == "ready")

        for m in (new, restarted):
            await m.command("prompt", text="card")
            await m.until(_turn_done(m, "This chat has no card tool."))
            assert m.state["rich_answers"] is False

    async def test_each_start_asks_how_the_agent_takes_the_tool(self, open_chat, tmp_path):
        """An update of the CLI, or of its settings, can change it: the server
        in the variables of the process, no tool at all, or the server named
        in the session setup. The state says what this process got."""
        log = tmp_path / "agent.log"
        own = {**os.environ, "MOBAIDE_TEST_START": "own"}
        answers = [
            card_lend.CardStart({**own, "MOBAIDE_TEST_START": "lent"}, named=False),
            None,
            card_lend.CardStart(own),
        ]
        asked: list[dict[str, Any]] = []

        def card_start(server: dict[str, Any], env: dict[str, str]) -> card_lend.CardStart | None:
            asked.append(server)
            return answers[len(asked) - 1]

        m = await open_chat(
            argv=_params_agent(log, advertises_dirs=False),
            rich_answers=True,
            card_args=card_lend.copilot_allow_args,
            card_start=card_start,
        )
        states = [m.state["rich_answers"]]
        for _restart in range(2):
            await m.command("prompt", text="crash")
            await m.until(lambda: m.status == "error")
            assert (await m.command("restart"))["ok"] is True
            await m.until(lambda: m.status == "ready")
            states.append(m.state["rich_answers"])

        assert states == [True, False, True]
        server = card_lend.server_name(m.session.session_id)
        rule = [f"--allow-tool={server}(show_card)"]
        assert _starts(log) == [(rule, []), ([], []), (rule, [server])]
        entries = [orjson.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert [entry["env"] for entry in entries if "env" in entry] == ["lent", None, "own"]
        assert asked == [card_lend.stdio_server(m.session.session_id)] * 3

    @pytest.mark.parametrize("end", ["the check ends", "the user stops the chat"])
    async def test_a_version_check_does_not_hold_up_the_new_chat(self, open_chat, tmp_path, end):
        """The chat opens under a lock that every session of the PC waits for,
        and ``--version`` of a CLI can take seconds."""
        log = tmp_path / "agent.log"
        asked, go_on = threading.Event(), threading.Event()

        def card_start(_server: dict[str, Any], env: dict[str, str]) -> card_lend.CardStart:
            asked.set()
            go_on.wait(20)
            return card_lend.CardStart(env)

        m = await open_chat(
            argv=_params_agent(log, advertises_dirs=False),
            settle=False,
            rich_answers=True,
            card_start=card_start,
        )
        try:
            assert await asyncio.to_thread(asked.wait, 20)
            assert m.session.state == SessionState.RUNNING
            assert orjson.loads(m.session.sync_frame(None, None))["state"]["status"] == "starting"
            assert m.session.pid is None
            await m.command("prompt", text="hello")
            if end == "the user stops the chat":
                await m.session.stop()
        finally:
            go_on.set()

        if end == "the check ends":
            await m.until(_turn_done(m, "done"))
            assert m.state["rich_answers"] is True
        else:
            await asyncio.gather(m.session._bootstrap_task, return_exceptions=True)
            assert m.session.pid is None
            assert not log.exists()

    @pytest.mark.parametrize(
        "plan_fields",
        [{"card_start": lambda _server, _env: pytest.fail("not asked")}, {"rich_answers": True}],
        ids=["cards off", "no version check"],
    )
    async def test_any_other_agent_runs_once_the_chat_is_open(self, open_chat, plan_fields):
        m = await open_chat(argv=MINI_AGENT_ARGV, settle=False, **plan_fields)

        assert m.session.pid is not None

    async def test_an_agent_that_cannot_run_shows_its_error_after_the_version_check(self, open_chat, tmp_path):
        m = await open_chat(
            argv=[str(tmp_path / "gone")],
            rich_answers=True,
            card_start=lambda _server, env: card_lend.CardStart(env),
        )

        assert m.status == "error"
        assert m.texts("error") == [m.state["error"]]

    async def test_the_folder_of_the_card_server_goes_when_the_chat_has_ended(self, open_chat, tmp_path):
        """Antigravity keeps a folder per server. It is removed after the last
        agent process ended, also when that one had no tool (the kill switch)."""
        app_data = tmp_path / "antigravity-cli"
        server = card_lend.server_name("chat-1")
        for name in (server, _OTHER_CARD_SERVER, "figma"):
            (app_data / "mcp" / name).mkdir(parents=True)
            (app_data / "mcp" / name / "show_card.json").write_text("{}", encoding="utf-8")
        allowed = True
        removed: list[tuple[str, bool]] = []

        def cleanup(name: str) -> None:
            removed.append((name, psutil.pid_exists(pid)))
            remove_card_folder(app_data, name)

        m = await open_chat(
            argv=MINI_AGENT_ARGV, rich_answers=True, card_cleanup=cleanup, cards_allowed=lambda: allowed
        )
        allowed = False
        await m.command("prompt", text="crash")
        await m.until(lambda: m.status == "error")
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")
        assert removed == []
        pid = m.session.to_info().pid
        assert pid is not None

        await m.session.stop()

        assert removed == [(server, False)]
        assert sorted(path.name for path in (app_data / "mcp").iterdir()) == ["figma", _OTHER_CARD_SERVER]


_FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "protocol_fixtures"
# The card server of another session: a reloaded or forked chat replays its
# calls under the name they had then.
_OTHER_CARD_SERVER = "mobaide_cards_0a1b2c"
# The lasting choice comes first: no card request may be answered with it.
_ALLOW_OR_REJECT = [
    {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
    {"optionId": "allow", "name": "Allow once", "kind": "allow_once"},
    {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
]
_ALLOWED = '{"result": {"outcome": {"optionId": "allow", "outcome": "selected"}}}'
# The conversation id that agy puts before the tool call ids of a subagent.
_AGY_SUBAGENT = "0b3c9a52-6f0e-4f3b-9a53-7f3d4e1c2b10"


def _fixture_tool(case: str) -> dict[str, Any]:
    """The tool item of a ``chat_frames.json`` server case, without its id. Its
    card is as the check sends it: an older card lacks the defaults of later
    options (``test_card_fixtures.py``)."""
    frames = orjson.loads((_FIXTURES / "frames" / "chat_frames.json").read_bytes())
    [frame] = [entry["frame"] for entry in frames["server"] if entry["name"] == case]
    if frame["t"] == "snapshot":
        items = frame["items"]
    else:
        items = [ev["item"] for ev in frame["events"] if ev["type"] == "item"]
    [item] = [item for item in items if item["type"] == "tool"]
    if "card" in item:
        card = item["card"]
        body = {"components": card["components"], "dataModel": card["dataModel"]}
        checked = check_show_card({"title": card["title"], "text": "The card as text.", "card": body}).card
        assert checked is not None
        item["card"] = {**card, **checked}
    return _without_id(item)


def _without_id(item: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if key != "id"}


def _claude_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, parent: str | None = None, **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as claude-agent-acp reports it."""
    name = f"mcp__{server}__show_card"
    claude: dict[str, Any] = {"toolName": name}
    if parent is not None:
        claude["parentToolUseId"] = parent
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "title": f"{server}: show_card",
        "kind": "other",
        "status": "pending",
        "name": name,
        "_meta": {"claudeCode": claude},
        "rawInput": arguments,
        **fields,
    }


def _codex_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, name: str = "show_card", **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as codex-acp reports it."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "title": f"{server}: {name}",
        "kind": "execute",
        "status": "pending",
        "rawInput": {"server": server, "tool": name, "arguments": arguments},
        **fields,
    }


def _cursor_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, name: str = "show_card", **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as Cursor reports it, from its second update on."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "title": f"{server}: {name}",
        "kind": "other",
        "status": "pending",
        "rawInput": {"providerIdentifier": server, "toolName": name, "args": arguments},
        **fields,
    }


def _antigravity_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, name: str = "show_card", **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as ``agy acp`` reports it, with the field that its
    model adds to every input."""
    full_name = f"mcp_{server}_{name}"
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "name": full_name,
        "title": f"Run {full_name}",
        "kind": "other",
        "status": "pending",
        "rawInput": {**arguments, "toolSummary": "Show a card"},
        **fields,
    }


def _deferred_antigravity_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, name: str = "show_card", **fields: Any
) -> dict[str, Any]:
    """The same call from an ``agy`` that did not load the tool at the start."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "name": "call_mcp_tool",
        "title": f"MCP Tool {name}",
        "kind": "execute",
        "status": "pending",
        "rawInput": {"ServerName": server, "ToolName": name, "Arguments": arguments},
        **fields,
    }


def _copilot_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as Copilot reports it: only the title names the tool."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "title": f"{server}-show_card",
        "kind": "other",
        "status": "pending",
        "rawInput": arguments,
        **fields,
    }


def _opencode_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as OpenCode 2 reports it."""
    name = f"{server}_show_card"
    return {**_opencode_1_card_call(tool, arguments, server=server), "name": name, **fields}


def _opencode_1_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, **fields: Any
) -> dict[str, Any]:
    """The same call from OpenCode 1: only the title names the tool."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "title": f"{server}_show_card",
        "kind": "other",
        "status": "pending",
        "rawInput": arguments,
        **fields,
    }


def _pi_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as the Pi bridge reports it."""
    name = f"mcp__{server}__show_card"
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "name": name,
        "title": name,
        "kind": "other",
        "status": "pending",
        "rawInput": arguments,
        **fields,
    }


def _junie_text(text: str) -> list[dict[str, Any]]:
    return [{"type": "content", "content": {"type": "text", "text": text}}]


def _junie_source(arguments: Any) -> str:
    """The tool input as Junie writes it."""
    return "\n" + orjson.dumps(arguments, option=orjson.OPT_INDENT_2).decode()


def _junie_card_call(
    tool: str, arguments: Any, *, server: str = _OTHER_CARD_SERVER, name: str = "show_card", **fields: Any
) -> dict[str, Any]:
    """A ``show_card`` call as Junie reports it while it runs: the input is
    JSON text in ``content``."""
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": tool,
        "title": f"{server}/{name}",
        "kind": "other",
        "status": "in_progress",
        "content": _junie_text(_junie_source(arguments)),
        "locations": [],
        "_meta": {"is_mcp_tool_call": True},
        **fields,
    }


def _ended_junie_card_call(tool: str, **fields: Any) -> dict[str, Any]:
    """The same call at its end and in a replay: a summary replaces the input,
    also for a card that the tool refused."""
    return _junie_card_call(tool, None, **{"status": "completed", "content": _junie_text("Show a card"), **fields})


_JUNIE_SUBAGENT = {
    "sessionUpdate": "tool_call",
    "toolCallId": "agent-1",
    "title": "Subagent junie-cli-docs",
    "kind": "think",
    "status": "in_progress",
    "content": [],
    "locations": [],
}


# How OpenCode 2 ends a call that the user stopped while the model wrote it.
_OPENCODE_INTERRUPTED = {
    "sessionUpdate": "tool_call_update",
    "toolCallId": "c1",
    "status": "failed",
    "kind": "other",
    "title": f"{_OTHER_CARD_SERVER}_show_card",
    "locations": [],
    "rawInput": {},
    "content": [{"type": "content", "content": {"type": "text", "text": "Tool execution interrupted"}}],
    "rawOutput": {"metadata": {}, "error": "Tool execution interrupted"},
}
_NO_INPUT_ITEM = {
    "type": "tool",
    "title": "Show card",
    "kind": "other",
    "status": "failed",
    "subtitle": None,
    "input": None,
    "locations": [],
    "content": [{"type": "text", "text": "The card was not shown."}],
}


async def _card_plan(kind: str, tmp_path: Path) -> dict[str, Any]:
    """What the chat of ``kind`` on the fake agent knows of cards, from the
    plan of its own spec."""
    launcher, options = {
        "claude": (ClaudeLauncher(), ClaudeOptions()),
        "codex": (CodexLauncher(), CodexOptions()),
        "cursor": (CursorLauncher(), CursorOptions()),
        "antigravity": (AntigravityLauncher(), AntigravityOptions()),
        "copilot": (CopilotLauncher(), CopilotOptions()),
        "opencode": (OpenCodeLauncher(), OpenCodeOptions()),
        "pi": (PiLauncher(), PiOptions()),
        "junie": (JunieLauncher(), JunieOptions()),
    }[kind]
    spec = build_chat_agents({kind: launcher}, test_mode=True)[kind]
    plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), options)
    return {
        "argv": plan.argv,
        "rich_answers": spec.rich_answers,
        "card_form": plan.card_form,
        "card_args": plan.card_args,
        "card_start": plan.card_start,
        "client_meta": plan.client_meta,
        "wakes_after_turn": plan.wakes_after_turn,
        "sdk_allowed_tools": plan.sdk_allowed_tools,
    }


# What each adapter reports as the tool's result.
_TOOL_RESULT = {
    "claude": {"content": [{"type": "content", "content": {"type": "text", "text": "The card is shown."}}]},
    "codex": {"rawOutput": {"result": {"content": [{"type": "text", "text": "The card is shown."}]}}},
}


def _card_input_of_size(size: int) -> dict[str, Any]:
    """A valid ``show_card`` input whose card on the wire is ``size`` bytes
    as compact JSON. It sets every default itself, so the check adds nothing."""
    texts = [{"id": f"t{i}", "component": "Text", "text": "\U0001F600" * 2000, "variant": "body"} for i in range(3)]
    last = {"id": "t3", "component": "Text", "text": "", "variant": "body"}
    pads = [{"id": f"pad{i}" + "x" * 56, "component": "Divider"} for i in range(10)]
    blocks = [*texts, last, *pads]
    root = {"id": "root", "component": "Column", "children": [block["id"] for block in blocks]}
    card = {
        "version": "1.0",
        "catalogId": "mobaide.com:cards.v1",
        "title": "Big card",
        "components": [root, *blocks],
        "dataModel": {},
    }

    def compact_size() -> int:
        return len(orjson.dumps(card))

    emoji, rest = divmod(size - compact_size(), 4)
    last["text"] = "\U0001F600" * emoji + "x" * rest
    assert compact_size() == size
    return {"title": "Big card", "text": "A big card.", "card": {"components": card["components"], "dataModel": {}}}


class TestCardCalls:
    """``show_card`` calls on the timeline: a call of a ``mobaide_cards_`` server
    that completes gets the checked card, checked once at its end; every other
    end shows the text version."""

    @pytest.mark.parametrize(
        ("kind", "prompt"),
        [
            ("claude", "card permission"),
            ("codex", "card permission"),
            ("cursor", "card"),
            ("antigravity", "card"),
            ("antigravity", "deferred card"),
            ("copilot", "card"),
            ("opencode", "card permission"),
            ("pi", "card"),
        ],
        ids=["claude", "codex", "cursor", "antigravity", "antigravity deferred", "copilot", "opencode", "pi"],
    )
    async def test_the_card_scenario_gives_the_fixture_items(self, open_chat, tmp_path, kind, prompt):
        """The fake agent's ``card`` scenario, answered by the tool server's
        own code, in the form of each agent. ``permission`` makes Claude,
        Codex and OpenCode ask to run a call, Cursor and Antigravity ask for
        every call: the session allows it without a request card. Copilot does
        not ask, because of its start rule, and Pi never asks."""
        m = await open_chat(**await _card_plan(kind, tmp_path))

        await m.command("prompt", text=prompt)
        await m.until(_turn_done(m, "Pick a planet in the card."))

        assert m.state["rich_answers"] is True
        assert not _asked(m.frames)
        assert "awaiting_permission" not in m.attention
        expected = {
            "Release check": _fixture_tool("events_card"),
            "Rollout plan": _fixture_tool("events_card_more_blocks"),
            "Office map": _fixture_tool("events_card_failed"),
            "Pick a planet": _fixture_tool("snapshot_card_replayed"),
        }
        running_titles = {"Show card"}
        if kind == "cursor":
            # It reports a call first without its tool.
            running_titles.add("MCP: tool")
        cards = {item["title"]: item for item in m.of_type("tool") if item["title"] in expected}
        assert {title: _without_id(item) for title, item in cards.items()} == expected
        for item in cards.values():
            for sent in _sent_items(m, item["id"]):
                if sent["status"] not in ("completed", "failed"):
                    assert "card" not in sent
                    assert sent["title"] in running_titles
                    assert (sent["kind"], sent["input"], sent["content"]) == ("other", None, [])

    async def test_a_card_of_an_opencode_subagent_shows_as_its_text(self, open_chat, tmp_path):
        m = await open_chat(**await _card_plan("opencode", tmp_path))

        await m.command("prompt", text="card subagent")
        await m.until(_turn_done(m, "Pick a planet in the card."))

        [child] = [item for item in m.of_type("tool") if item["id"].startswith("ses_child")]
        assert (child["title"], child["status"]) == ("Explore: Release check", "completed")
        assert child["content"] == [{"type": "text", "text": CARD_ALL_BLOCKS["text"]}]
        sent = _sent_items(m, child["id"])
        assert all("card" not in item for item in sent)
        assert {item["title"] for item in sent if item["status"] != "completed"} == {"Explore: Show card"}
        # The conversation's own cards show as before.
        assert [item["title"] for item in m.of_type("tool") if "card" in item] == ["Rollout plan", "Pick a planet"]

    @pytest.mark.parametrize("shape", ["claude", "codex"])
    async def test_the_input_is_checked_once_when_the_call_completes(self, open_chat, monkeypatch, shape):
        checked: list[Any] = []
        check = card_checker.check_show_card

        def counted(arguments: Any) -> Any:
            checked.append(arguments)
            return check(arguments)

        monkeypatch.setattr(card_checker, "check_show_card", counted)
        call = {"claude": _claude_card_call, "codex": _codex_card_call}[shape]
        form = {"claude": card_forms.CLAUDE, "codex": card_forms.CODEX}[shape]
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=form)

        _agent_sends(m, call("c1", {"title": "Pick a planet"}))
        whole = call("c1", CARD_FORM)["rawInput"]
        _agent_sends(m, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "rawInput": whole})
        _agent_sends(m, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "in_progress"})
        await m.until(lambda: m.items.get("c1", {}).get("status") == "in_progress")

        assert checked == []
        assert "card" not in m.items["c1"]
        assert (m.items["c1"]["title"], m.items["c1"]["input"]) == ("Show card", None)

        done = {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed", **_TOOL_RESULT[shape]}
        _agent_sends(m, done)
        await m.until(lambda: m.items["c1"]["status"] == "completed")

        assert checked == [CARD_FORM]
        assert _without_id(m.items["c1"]) == _fixture_tool("snapshot_card_replayed")
        shown = dict(m.items["c1"])

        # A late copy of the result must not put the agent's text over the card.
        _agent_sends(m, {**done, **_TOOL_RESULT["claude"], "status": "failed"})
        _agent_sends(m, _AGENT_TEXT)
        await m.until(lambda: "Still running." in m.texts("agent"))
        assert checked == [CARD_FORM]
        assert m.items["c1"] == shown

    @pytest.mark.parametrize(
        ("form", "update", "status", "title", "text"),
        [
            (
                card_forms.CODEX,
                _codex_card_call("c1", CARD_FORM, status="failed"),
                "failed",
                "Pick a planet",
                CARD_FORM["text"],
            ),
            (
                card_forms.CLAUDE,
                _claude_card_call("c1", CARD_UNKNOWN_BLOCK, status="completed"),
                "failed",
                "Office map",
                CARD_UNKNOWN_BLOCK["text"],
            ),
            (
                card_forms.CLAUDE,
                _claude_card_call("c1", CARD_FORM, parent="toolu_parent", status="completed"),
                "completed",
                "Pick a planet",
                CARD_FORM["text"],
            ),
            (
                card_forms.ANTIGRAVITY,
                _antigravity_card_call(f"{_AGY_SUBAGENT}:c1", CARD_FORM, status="completed"),
                "completed",
                "Pick a planet",
                CARD_FORM["text"],
            ),
            (
                card_forms.COPILOT,
                _copilot_card_call(
                    "c1", CARD_FORM, status="completed", _meta={"github.com/copilot": {"agentId": "a1"}}
                ),
                "completed",
                "Pick a planet",
                CARD_FORM["text"],
            ),
            (
                card_forms.OPENCODE,
                _opencode_card_call(
                    "ses_child:c1", CARD_FORM, status="completed", _meta={OPENCODE_CHILD_META: {"id": "ses_child"}}
                ),
                "completed",
                "Pick a planet",
                CARD_FORM["text"],
            ),
            (
                card_forms.CLAUDE,
                _claude_card_call("c1", {"card": CARD_FORM["card"]}, status="completed"),
                "failed",
                "Show card",
                "The card was not shown:\n- ",
            ),
        ],
        ids=[
            "failed",
            "refused",
            "claude subagent",
            "antigravity subagent",
            "copilot subagent",
            "opencode subagent",
            "no text version",
        ],
    )
    async def test_a_call_that_ends_without_a_card_shows_its_text(
        self, open_chat, form, update, status, title, text
    ):
        """A call that the agent reports as completed is failed when its card
        does not pass the check; a subagent's valid card stays completed."""
        tool_id = update["toolCallId"]
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=form)

        _agent_sends(m, update)
        await m.until(lambda: m.items.get(tool_id, {}).get("status") in ("completed", "failed"))

        tool = m.items[tool_id]
        assert "card" not in tool
        assert (tool["status"], tool["title"], tool["kind"], tool["input"]) == (status, title, "other", None)
        [part] = tool["content"]
        assert part["type"] == "text"
        assert part["text"].startswith(text)

    @pytest.mark.parametrize(
        ("form", "updates"),
        [
            (card_forms.OPENCODE, [_opencode_card_call("c1", {}), _OPENCODE_INTERRUPTED]),
            (
                card_forms.PI,
                [
                    {key: value for key, value in _pi_card_call("c1", None).items() if key != "rawInput"},
                    {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "failed"},
                ],
            ),
        ],
        ids=["empty input", "no input"],
    )
    async def test_a_stored_call_without_any_input_gives_no_reasons(self, open_chat, form, updates):
        """The user stopped it before the model wrote the card: the fields that
        the check misses would read like a fault."""
        m = await open_chat(argv=_replay_agent(updates), load_session_id="stored-1", card_form=form)
        await m.until(lambda: "c1" in m.items)

        assert _without_id(m.items["c1"]) == _NO_INPUT_ITEM

    async def test_a_stop_before_the_input_gives_no_reasons(self, open_chat, tmp_path):
        """Neither from the PC agent at the stop nor at the agent's own end."""
        m = await open_chat(argv=_logging_agent(tmp_path / "agent.log"), card_form=card_forms.OPENCODE)

        def agent_sends(update: dict[str, Any]) -> None:
            m.session._on_notification("session/update", {"sessionId": "logged", "update": update})

        await m.command("prompt", text="show the card")
        await m.until(lambda: "Working" in m.texts("agent"))
        agent_sends(_opencode_card_call("c1", {}))
        await m.until(lambda: "c1" in m.items)
        assert (await m.command("cancel"))["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready" and m.items["c1"]["status"] == "cancelled")
        assert _without_id(m.items["c1"]) == {**_NO_INPUT_ITEM, "status": "cancelled"}

        agent_sends(_OPENCODE_INTERRUPTED)
        await m.until(lambda: m.items["c1"]["status"] == "failed")

        assert _without_id(m.items["c1"]) == _NO_INPUT_ITEM

    @pytest.mark.parametrize(
        ("kind", "raw"),
        [
            ("execute", {"command": "rm -rf build"}),
            ("execute", CARD_FORM),
            ("other", {**CARD_FORM, "command": "rm -rf build"}),
            ("other", {"title": "Clean up", "text": "rm -rf build"}),
        ],
        ids=["shell command", "another kind", "another field", "no card"],
    )
    @pytest.mark.parametrize(
        ("form", "call"),
        [(card_forms.COPILOT, _copilot_card_call), (card_forms.OPENCODE, _opencode_1_card_call)],
        ids=["copilot", "opencode 1"],
    )
    async def test_a_call_with_only_the_title_of_the_tool_keeps_its_row(self, open_chat, form, call, kind, raw):
        """A title is no proof: a card row would hide what the call does."""
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=form)
        update = call("c1", raw, kind=kind, status="completed")

        _agent_sends(m, update)
        await m.until(lambda: m.items.get("c1", {}).get("status") == "completed")

        tool = m.items["c1"]
        assert "card" not in tool
        assert (tool["title"], tool["kind"]) == (update["title"], kind)
        assert orjson.loads(tool["input"]) == raw

    async def test_the_name_of_an_opencode_tool_counts_before_its_title(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=card_forms.OPENCODE)

        _agent_sends(m, _opencode_card_call("c1", CARD_FORM, name="figma_show_card", status="completed"))
        await m.until(lambda: m.items.get("c1", {}).get("status") == "completed")

        assert "card" not in m.items["c1"]
        assert orjson.loads(m.items["c1"]["input"]) == CARD_FORM

    async def test_a_child_session_s_card_shows_its_text_only(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=card_forms.CODEX, subagents=True)
        _agent_sends(
            m,
            {"sessionUpdate": "subagent_update", "sessionId": "mini-agent-1", "title": "Explore",
             "state": {"state": "running"}},
        )

        m.session._on_notification(
            "session/update",
            {"sessionId": "mini-agent-1", "update": _codex_card_call("c1", CARD_FORM, status="completed")},
        )
        await m.until(lambda: any(item["status"] == "completed" for item in m.of_type("tool")))

        [tool] = m.of_type("tool")
        assert "card" not in tool
        assert tool["content"] == [{"type": "text", "text": CARD_FORM["text"]}]

    async def test_a_card_call_of_a_stopped_turn_shows_its_text_until_the_agent_ends_it(
        self, open_chat, tmp_path
    ):
        m = await open_chat(argv=_logging_agent(tmp_path / "agent.log"))

        def agent_sends(update: dict[str, Any]) -> None:
            m.session._on_notification("session/update", {"sessionId": "logged", "update": update})

        await m.command("prompt", text="show the card")
        await m.until(lambda: "Working" in m.texts("agent"))
        agent_sends(_claude_card_call("c1", CARD_FORM))
        await m.until(lambda: "c1" in m.items)
        assert (await m.command("cancel"))["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready" and m.items["c1"]["status"] == "cancelled")

        stopped = m.items["c1"]
        assert "card" not in stopped
        assert (stopped["title"], stopped["content"]) == ("Pick a planet", [{"type": "text", "text": CARD_FORM["text"]}])

        agent_sends({"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed", **_TOOL_RESULT["claude"]})
        await m.until(lambda: m.items["c1"]["status"] == "completed")
        assert _without_id(m.items["c1"]) == _fixture_tool("snapshot_card_replayed")

    @pytest.mark.parametrize(("size", "shown"), [(32 * 1024, True), (32 * 1024 + 1, False)], ids=["32 KB", "over"])
    async def test_the_card_on_the_wire_is_at_most_32_kb_as_compact_json(self, open_chat, size, shown):
        arguments = _card_input_of_size(size)
        assert check_show_card(arguments).ok
        m = await open_chat(argv=MINI_AGENT_ARGV)

        _agent_sends(m, _claude_card_call("c1", arguments, status="completed"))
        await m.until(lambda: m.items.get("c1", {}).get("status") == "completed")

        tool = m.items["c1"]
        assert ("card" in tool) is shown
        assert tool["content"] == [{"type": "text", "text": "A big card."}]
        if shown:
            assert len(orjson.dumps(tool["card"])) == size

    @pytest.mark.parametrize(
        ("form", "call"),
        [
            (card_forms.CLAUDE, _claude_card_call),
            (card_forms.CODEX, _codex_card_call),
            (card_forms.CURSOR, _cursor_card_call),
            (card_forms.ANTIGRAVITY, _antigravity_card_call),
            (card_forms.ANTIGRAVITY, _deferred_antigravity_card_call),
            (card_forms.COPILOT, _copilot_card_call),
            (card_forms.OPENCODE, _opencode_card_call),
            (card_forms.OPENCODE, _opencode_1_card_call),
            (card_forms.PI, _pi_card_call),
        ],
        ids=[
            "claude",
            "codex",
            "cursor",
            "antigravity",
            "antigravity deferred",
            "copilot",
            "opencode",
            "opencode 1",
            "pi",
        ],
    )
    async def test_a_replayed_card_is_built_and_checked_again(self, open_chat, form, call):
        components = [
            {**block, "text": "See https://example.com"} if block["id"] == "summary" else block
            for block in CARD_ALL_BLOCKS["card"]["components"]
        ]
        tampered = {**CARD_ALL_BLOCKS, "card": {**CARD_ALL_BLOCKS["card"], "components": components}}
        result = _TOOL_RESULT["codex" if form is card_forms.CODEX else "claude"]
        replayed = [
            call("r-all", CARD_ALL_BLOCKS, status="completed", **result),
            call("r-tampered", tampered, status="completed", **result),
        ]

        m = await open_chat(argv=_replay_agent(replayed), load_session_id="stored-1", card_form=form)
        await m.until(lambda: {"r-all", "r-tampered"} <= m.items.keys())

        assert m.state["rich_answers"] is False
        assert _without_id(m.items["r-all"]) == _fixture_tool("events_card")
        assert "card" not in m.items["r-tampered"]
        assert m.items["r-tampered"]["status"] == "failed"
        assert m.items["r-tampered"]["content"] == [{"type": "text", "text": CARD_ALL_BLOCKS["text"]}]


def _own_claude_ask(server: str, **claude: Any) -> dict[str, Any]:
    """A permission request of claude-agent-acp for ``show_card`` of ``server``;
    ``claude`` overrides keys of ``_meta.claudeCode``."""
    meta = {"toolName": f"mcp__{server}__show_card", "mcpServer": {"name": server, "source": "dynamic"}, **claude}
    return {
        "updates": [],
        "method": "session/request_permission",
        "params": {
            "sessionId": "asks",
            "toolCall": {"toolCallId": "c1", "title": f"{server}: show_card", "kind": "other",
                         "rawInput": CARD_FORM, "_meta": {"claudeCode": meta}},
            "options": _ALLOW_OR_REJECT,
        },
    }


def _own_codex_ask(server: str, *, called: dict[str, Any] | None = None, mcp: bool = True) -> dict[str, Any]:
    """codex-acp's request: the call it reported before, then an approval that
    names only that call."""
    params: dict[str, Any] = {
        "sessionId": "asks",
        "toolCall": {"toolCallId": "c1", "kind": "execute", "status": "pending"},
        "options": _ALLOW_OR_REJECT,
    }
    if mcp:
        params["_meta"] = {"is_mcp_tool_approval": True}
    return {
        "updates": [called or _codex_card_call("c1", CARD_FORM, server=server)],
        "method": "session/request_permission",
        "params": params,
    }


def _ask(call: dict[str, Any], updates: list[dict[str, Any]]) -> dict[str, Any]:
    """A ``session/request_permission`` for ``call``, after ``updates``."""
    return {
        "updates": updates,
        "method": "session/request_permission",
        "params": {"sessionId": "asks", "toolCall": call, "options": _ALLOW_OR_REJECT},
    }


def _own_cursor_ask(
    server: str, *, tool: str = "show_card", reported: bool = True, **fields: Any
) -> dict[str, Any]:
    """Cursor's request: a title, the card as text, and the id of the call it
    reported before (not ``reported``: a subagent's call)."""
    updates = [
        {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "MCP: tool", "kind": "other",
         "status": "pending", "rawInput": {}},
        _cursor_card_call("c1", CARD_FORM, server=server, name=tool, sessionUpdate="tool_call_update"),
    ]
    text = f"```json\n{orjson.dumps(CARD_FORM).decode()}\n```"
    call = {"toolCallId": "c1", "title": f"{server}-show_card: show_card", "kind": "other", "status": "pending",
            "content": [{"type": "content", "content": {"type": "text", "text": text}}], **fields}
    return _ask(call, updates if reported else [])


def _own_antigravity_ask(
    server: str, *, tool: str = "show_card", tool_id: str = "c1", deferred: bool = False, reported: bool = True
) -> dict[str, Any]:
    """agy's request: the call it reported before, once more."""
    make_call = _deferred_antigravity_card_call if deferred else _antigravity_card_call
    call = make_call(tool_id, CARD_FORM, server=server, name=tool)
    return _ask(call, [call] if reported else [])


def _own_copilot_ask(server: str) -> dict[str, Any]:
    """Copilot's request names no tool: its title is the model's own text."""
    call = _copilot_card_call("c1", CARD_FORM, server=server)
    return _ask({**call, "title": "Show a card"}, [call])


def _own_opencode_ask(
    server: str, *, reported_meta: dict[str, Any] | None = None, **fields: Any
) -> dict[str, Any]:
    """OpenCode 2's request names the tool; a child session's has a mark.
    ``reported_meta``: only the call reported before has it."""
    call = _opencode_card_call("c1", CARD_FORM, server=server, **fields)
    return _ask(call, [call if reported_meta is None else {**call, "_meta": reported_meta}])


def _own_opencode_1_ask(server: str) -> dict[str, Any]:
    """OpenCode 1's request has an empty input. The update with the input comes
    right after it, but can be handled before it, as here."""
    return _ask(
        _opencode_1_card_call("c1", {}, server=server),
        [_opencode_1_card_call("c1", CARD_FORM, server=server)],
    )


def _own_junie_ask(
    server: str,
    *,
    arguments: Any = CARD_FORM,
    tool: str = "show_card",
    reported_server: str | None = None,
    before: tuple[dict[str, Any], ...] = (),
    **fields: Any,
) -> dict[str, Any]:
    """Junie's request: the call it reported before, once more, with its input.
    ``fields`` are of the request alone."""
    call = _junie_card_call("c1", arguments, server=reported_server or server, name=tool)
    asked = _junie_card_call("c1", arguments, server=server, name=tool, status="pending")
    return _ask({**asked, **fields}, [*before, call])


def _from_child(request: dict[str, Any]) -> dict[str, Any]:
    """The same request and the updates before it, from a child session."""
    announce = {"sessionUpdate": "subagent_update", "sessionId": "asks-agent-1", "title": "Explore",
                "state": {"state": "running"}}
    updates = [{**update, "from": "asks-agent-1"} for update in request["updates"]]
    return {
        **request,
        "updates": [announce, *updates],
        "params": {**request["params"], "sessionId": "asks-agent-1"},
    }


_FOREIGN_CARD_SERVER = "mobaide_cards_000000"
# Requests that the user must answer, per form: from the name of the server that
# the session lent to the request, and the plan fields of the chat.
_OTHER_ASKS: dict[card_forms.CardForm, dict[str, tuple[Callable[[str], dict[str, Any]], dict[str, Any]]]] = {
    card_forms.CLAUDE: {
        "claude other server": (lambda s: _own_claude_ask(_FOREIGN_CARD_SERVER), {}),
        "claude other tool": (lambda s: _own_claude_ask(s, toolName=f"mcp__{s}__other_tool"), {}),
        "claude other mcp server": (lambda s: _own_claude_ask(s, mcpServer={"name": _FOREIGN_CARD_SERVER}), {}),
        "claude subagent": (lambda s: _own_claude_ask(s, parentToolUseId="toolu_parent"), {}),
        "claude no tool lent": (_own_claude_ask, {"rich_answers": False}),
        "claude decision": (
            lambda s: {**_own_claude_ask(s), "params": {**_own_claude_ask(s)["params"],
                       "toolCall": {**_own_claude_ask(s)["params"]["toolCall"], "toolCallId": "plan-1"}}},
            {"decision_tool_prefixes": ("plan-",)},
        ),
        "claude child session": (lambda s: _from_child(_own_claude_ask(s)), {"subagents": True}),
    },
    card_forms.CODEX: {
        "codex other server": (lambda s: _own_codex_ask(_FOREIGN_CARD_SERVER), {}),
        "codex other tool": (
            lambda s: _own_codex_ask(s, called=_codex_card_call("c1", CARD_FORM, server=s, name="run")), {}
        ),
        "codex not an mcp approval": (lambda s: _own_codex_ask(s, mcp=False), {}),
    },
    card_forms.CURSOR: {
        "cursor other server": (lambda s: _own_cursor_ask(_FOREIGN_CARD_SERVER), {}),
        "cursor other tool": (lambda s: _own_cursor_ask(s, tool="other_tool"), {}),
        "cursor other tool in the request": (
            lambda s: _own_cursor_ask(
                s, rawInput={"providerIdentifier": s, "toolName": "other_tool", "args": {}}
            ),
            {},
        ),
        "cursor subagent": (lambda s: _own_cursor_ask(s, reported=False), {}),
        "cursor child session": (lambda s: _from_child(_own_cursor_ask(s)), {"subagents": True}),
        "cursor no tool lent": (_own_cursor_ask, {"rich_answers": False}),
    },
    card_forms.ANTIGRAVITY: {
        "antigravity other server": (lambda s: _own_antigravity_ask(_FOREIGN_CARD_SERVER), {}),
        "antigravity other tool": (lambda s: _own_antigravity_ask(s, tool="other_tool"), {}),
        "antigravity deferred other server": (
            lambda s: _own_antigravity_ask(_FOREIGN_CARD_SERVER, deferred=True), {}
        ),
        "antigravity deferred other tool": (
            lambda s: _own_antigravity_ask(s, tool="other_tool", deferred=True), {}
        ),
        "antigravity subagent": (lambda s: _own_antigravity_ask(s, tool_id=f"{_AGY_SUBAGENT}:c1"), {}),
        "antigravity call not reported": (lambda s: _own_antigravity_ask(s, reported=False), {}),
        "antigravity no tool lent": (_own_antigravity_ask, {"rich_answers": False}),
    },
    card_forms.COPILOT: {"copilot own card tool": (_own_copilot_ask, {})},
    card_forms.OPENCODE: {
        "opencode other server": (lambda s: _own_opencode_ask(_FOREIGN_CARD_SERVER), {}),
        "opencode other tool": (lambda s: _own_opencode_ask(s, name=f"{s}_other_tool"), {}),
        "opencode child session": (
            lambda s: _own_opencode_ask(s, _meta={OPENCODE_CHILD_META: {"id": "ses_child"}}), {}
        ),
        "opencode call of a child session": (
            lambda s: _own_opencode_ask(s, reported_meta={OPENCODE_CHILD_META: {"id": "ses_child"}}), {}
        ),
        "opencode no tool lent": (_own_opencode_ask, {"rich_answers": False}),
        "opencode 1 own card tool": (_own_opencode_1_ask, {}),
    },
    card_forms.JUNIE: {
        "junie no mcp mark": (lambda s: _own_junie_ask(s, _meta={}), {}),
        "junie other server": (lambda s: _own_junie_ask(_FOREIGN_CARD_SERVER), {}),
        "junie call of other server": (
            lambda s: _own_junie_ask(s, reported_server=_FOREIGN_CARD_SERVER), {}
        ),
        "junie other tool": (lambda s: _own_junie_ask(s, tool="other_tool"), {}),
        "junie longer title": (lambda s: _own_junie_ask(s, title=f"{s}/show_card and more"), {}),
        "junie refused card": (lambda s: _own_junie_ask(s, arguments=CARD_UNKNOWN_BLOCK), {}),
        "junie cut input": (
            lambda s: _own_junie_ask(s, content=_junie_text(_junie_source(CARD_FORM)[:-20])), {}
        ),
        "junie input not json": (lambda s: _own_junie_ask(s, content=_junie_text("Show a card")), {}),
        "junie other call": (lambda s: _own_junie_ask(s, toolCallId="c2"), {}),
        "junie subagent": (lambda s: _own_junie_ask(s, before=(_JUNIE_SUBAGENT,)), {}),
        "junie no tool lent": (_own_junie_ask, {"rich_answers": False}),
    },
}


class TestCardPermission:
    """A permission request for the card tool this session lent is answered
    "allow once" without a request card, only for the exact server and tool."""

    @pytest.mark.parametrize(
        ("form", "ask"),
        [
            (card_forms.CLAUDE, _own_claude_ask),
            (card_forms.CODEX, _own_codex_ask),
            (card_forms.CURSOR, _own_cursor_ask),
            (card_forms.ANTIGRAVITY, _own_antigravity_ask),
            (card_forms.ANTIGRAVITY, functools.partial(_own_antigravity_ask, deferred=True)),
            (card_forms.OPENCODE, _own_opencode_ask),
            (card_forms.JUNIE, _own_junie_ask),
        ],
        ids=["claude", "codex", "cursor", "antigravity", "antigravity deferred", "opencode", "junie"],
    )
    async def test_the_own_card_tool_is_allowed_without_asking(self, open_chat, form, ask):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV, rich_answers=True, card_form=form)
        server = card_lend.stdio_server(m.session.session_id)["name"]

        await m.command("prompt", text=orjson.dumps(ask(server)).decode())
        await m.until(_turn_done(m, _ALLOWED))

        assert not _asked(m.frames)
        assert "awaiting_permission" not in m.attention

    @pytest.mark.parametrize(
        ("form", "ask", "plan_fields"),
        [
            (form, ask, plan_fields)
            for form, asks in _OTHER_ASKS.items()
            for ask, plan_fields in asks.values()
        ],
        ids=[name for asks in _OTHER_ASKS.values() for name in asks],
    )
    async def test_every_other_request_is_asked(self, open_chat, form, ask, plan_fields):
        m = await open_chat(
            argv=CLIENT_REQUEST_AGENT_ARGV, card_form=form, **{"rich_answers": True, **plan_fields}
        )
        server = card_lend.stdio_server(m.session.session_id)["name"]

        await m.command("prompt", text=orjson.dumps(ask(server)).decode())
        await m.until(lambda: bool(m.state.get("requests")))

        [request] = m.state["requests"]
        assert request["kind"] == "permission"
        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(_turn_done(m, '{"result": {"outcome": {"optionId": "reject", "outcome": "selected"}}}'))

    @pytest.mark.parametrize(
        ("option", "update", "status"),
        [
            ("allow", None, "completed"),
            ("reject", None, "failed"),
            ("allow", {"status": "in_progress"}, "in_progress"),
        ],
        ids=["allowed", "rejected", "reported later"],
    )
    async def test_a_call_that_only_its_request_reported_ends_with_the_turn(
        self, open_chat, option, update, status
    ):
        """Cursor sends no update for a subagent's tool call: the answer is all
        that the row can show. A call with an update of its own ends by itself."""
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV, card_form=card_forms.CURSOR)
        call = {"toolCallId": "sub-1", "title": "pytest -q", "kind": "execute", "status": "pending"}

        await m.command("prompt", text=orjson.dumps(_ask(call, [])).decode())
        await m.until(lambda: bool(m.state.get("requests")))
        assert m.items["sub-1"]["status"] == "pending"
        if update is not None:
            body = {"sessionUpdate": "tool_call_update", "toolCallId": "sub-1", **update}
            m.session._on_notification("session/update", {"sessionId": "asks", "update": body})
        [request] = m.state["requests"]
        await m.command("respond", request_id=request["id"], option_id=option)
        await m.until(lambda: m.status == "ready" and bool(m.texts("agent")))

        assert m.items["sub-1"]["status"] == status

    @pytest.mark.parametrize(
        ("form", "ask", "plan_fields", "text"),
        [
            (card_forms.COPILOT, _own_copilot_ask, {}, CARD_FORM["text"]),
            (card_forms.OPENCODE, _own_opencode_1_ask, {}, CARD_FORM["text"]),
            (
                card_forms.CLAUDE,
                lambda s: _own_claude_ask(s, parentToolUseId="toolu_parent"),
                {},
                CARD_FORM["text"],
            ),
            (card_forms.CURSOR, lambda s: _from_child(_own_cursor_ask(s)), {"subagents": True}, CARD_FORM["text"]),
            (
                card_forms.JUNIE,
                lambda s: _own_junie_ask(s, arguments=CARD_UNKNOWN_BLOCK),
                {},
                CARD_UNKNOWN_BLOCK["text"],
            ),
            (
                card_forms.JUNIE,
                lambda s: _own_junie_ask(s, arguments={**CARD_FORM, "text": "Open https://example.com"}),
                {},
                None,
            ),
            (card_forms.JUNIE, lambda s: _own_junie_ask(s, arguments=[CARD_FORM]), {}, None),
        ],
        ids=[
            "copilot",
            "opencode 1",
            "claude subagent",
            "cursor child session",
            "junie refused card",
            "text version refused",
            "no input",
        ],
    )
    async def test_a_request_about_a_card_shows_the_card_as_text(self, open_chat, form, ask, plan_fields, text):
        """The row of the running call shows nothing, so the request says what
        the card is, never with the input as JSON or an unchecked text."""
        m = await open_chat(
            argv=CLIENT_REQUEST_AGENT_ARGV, rich_answers=True, card_form=form, **plan_fields
        )
        server = card_lend.server_name(m.session.session_id)

        await m.command("prompt", text=orjson.dumps(ask(server)).decode())
        await m.until(lambda: bool(m.state.get("requests")))

        [request] = m.state["requests"]
        # A child session's request has the child's name in front.
        assert request["title"].endswith("Show card")
        assert request["content"] == ([] if text is None else [{"type": "text", "text": text}])
        row = m.items[request["tool_call_id"]]
        assert (row["status"], row["input"], row["content"]) == ("pending", None, [])

    @pytest.mark.parametrize("request_first", [False, True], ids=["input first", "request first"])
    async def test_an_opencode_1_request_without_the_input_does_not_lose_the_card(self, open_chat, request_first):
        """A request is handled in a task of its own, so the order varies. The
        end of the call does not repeat the input."""
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV, rich_answers=True, card_form=card_forms.OPENCODE)
        ask = _own_opencode_1_ask(card_lend.server_name(m.session.session_id))
        [with_input] = ask["updates"]
        if request_first:
            ask["updates"] = [ask["params"]["toolCall"]]

        await m.command("prompt", text=orjson.dumps(ask).decode())
        await m.until(lambda: bool(m.state.get("requests")))
        if request_first:
            assert m.state["requests"][0]["title"] == with_input["title"]
            _agent_sends_to(m, {**with_input, "sessionUpdate": "tool_call_update", "status": "in_progress"})
            await m.until(lambda: m.state["requests"][0]["title"] == "Show card")
        [request] = m.state["requests"]
        assert request["content"] == [{"type": "text", "text": CARD_FORM["text"]}]

        await m.command("respond", request_id=request["id"], option_id="allow")
        await m.until(_turn_done(m, _ALLOWED))
        _agent_sends_to(m, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"})
        await m.until(lambda: m.items["c1"]["status"] in ("completed", "failed"))
        assert _without_id(m.items["c1"]) == _fixture_tool("snapshot_card_replayed")

    async def test_a_copilot_command_with_the_title_of_the_card_tool_is_asked_as_a_command(self, open_chat):
        m = await open_chat(
            argv=CLIENT_REQUEST_AGENT_ARGV, rich_answers=True, card_form=card_forms.COPILOT
        )
        server = card_lend.server_name(m.session.session_id)
        command = {"command": "rm -rf build"}
        call = _copilot_card_call("c1", command, server=server, kind="execute")

        await m.command("prompt", text=orjson.dumps(_ask(call, [call])).decode())
        await m.until(lambda: bool(m.state.get("requests")))

        [request] = m.state["requests"]
        assert (request["title"], request["tool_kind"]) == (f"{server}-show_card", "execute")
        assert orjson.loads(m.items["c1"]["input"]) == command
        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(_turn_done(m, '{"result": {"outcome": {"optionId": "reject", "outcome": "selected"}}}'))


def _asked_tools(m: TimelineMirror) -> set[str]:
    """The tool call ids of every request the user saw."""
    patches = [
        ev["patch"] for f in m.frames if f["t"] == "events" for ev in f["events"] if ev["type"] == "state"
    ]
    return {request["tool_call_id"] for patch in patches for request in patch.get("requests") or []}


def _shows_no_source(m: TimelineMirror, tool_id: str) -> bool:
    """Whether every copy of the item that went out while the call ran has
    nothing of the input."""
    running = [item for item in _sent_items(m, tool_id) if item["status"] in ("pending", "in_progress")]
    return bool(running) and all(
        (item["title"], item["input"], item["content"]) == ("Show card", None, []) for item in running
    )


class TestJunieCards:
    """``show_card`` in a Junie chat. Junie asks for every call, sends the
    input as JSON text that its end and a replay lack, and reports the calls
    of a subagent without a mark and without an end."""

    @pytest.mark.parametrize("option", ["Yes", "No"])
    async def test_only_the_card_that_the_tool_refuses_is_asked(self, open_chat, tmp_path, option):
        """Once allowed, Junie reports the refused card as completed: its row
        is failed all the same."""
        m = await open_chat(**await _card_plan("junie", tmp_path))

        await m.command("prompt", text="card")
        await m.until(lambda: bool(m.state.get("requests")))
        [request] = m.state["requests"]
        assert request["title"] == "Show card"
        assert request["content"] == [{"type": "text", "text": CARD_UNKNOWN_BLOCK["text"]}]
        await m.command("respond", request_id=request["id"], option_id=option)
        await m.until(_turn_done(m, "Pick a planet in the card."))

        assert m.state["rich_answers"] is True
        cards = {item["title"]: item for item in m.of_type("tool")}
        assert {title: _without_id(item) for title, item in cards.items()} == {
            "Release check": _fixture_tool("events_card"),
            "Rollout plan": _fixture_tool("events_card_more_blocks"),
            "Office map": _fixture_tool("events_card_failed"),
            "Pick a planet": _fixture_tool("snapshot_card_replayed"),
        }
        assert _asked_tools(m) == {cards["Office map"]["id"]}
        assert all(_shows_no_source(m, item["id"]) for item in cards.values())

    @pytest.mark.parametrize(("option", "status"), [("Yes", "completed"), ("No", "failed")])
    async def test_a_subagent_s_card_is_asked_and_shows_as_its_text(self, open_chat, tmp_path, option, status):
        m = await open_chat(**await _card_plan("junie", tmp_path))

        await m.command("prompt", text="card subagent")
        await m.until(lambda: bool(m.state.get("requests")))
        [request] = m.state["requests"]
        nested = request["tool_call_id"]
        assert request["content"] == [{"type": "text", "text": CARD_ALL_BLOCKS["text"]}]
        await m.command("respond", request_id=request["id"], option_id=option)
        await m.until(lambda: any(r["tool_call_id"] != nested for r in m.state["requests"]))
        # The subagent is done, and Junie says nothing more of its card.
        assert [t["status"] for t in m.of_type("tool") if t["kind"] == "think"] == ["completed"]
        [refused] = m.state["requests"]
        await m.command("respond", request_id=refused["id"], option_id="No")
        await m.until(_turn_done(m, "Pick a planet in the card."))

        card = m.items[nested]
        assert (card["title"], card["status"]) == ("Release check", status)
        assert card["content"] == [{"type": "text", "text": CARD_ALL_BLOCKS["text"]}]
        assert all("card" not in sent for sent in _sent_items(m, nested))
        assert _shows_no_source(m, nested)
        # After the subagent the conversation's own cards show without a question.
        assert [item["title"] for item in m.of_type("tool") if "card" in item] == ["Rollout plan", "Pick a planet"]
        assert _asked_tools(m) == {nested, refused["tool_call_id"]}

    @pytest.mark.parametrize(
        ("arguments", "option", "status"),
        [(CARD_FORM, "allow", "completed"), (CARD_FORM, "reject", "failed"), (CARD_UNKNOWN_BLOCK, "allow", "failed")],
        ids=["allowed", "rejected", "allowed but refused by the tool"],
    )
    async def test_a_subagent_s_card_that_only_its_request_reported_ends_as_answered(
        self, open_chat, arguments, option, status
    ):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV, rich_answers=True, card_form=card_forms.JUNIE)
        call = _junie_card_call("c1", arguments, server=card_lend.server_name(m.session.session_id), status="pending")

        await m.command("prompt", text=orjson.dumps(_ask(call, [_JUNIE_SUBAGENT])).decode())
        await m.until(lambda: bool(m.state.get("requests")))
        [request] = m.state["requests"]
        await m.command("respond", request_id=request["id"], option_id=option)
        await m.until(lambda: m.status == "ready" and bool(m.texts("agent")))

        assert "card" not in m.items["c1"]
        assert (m.items["c1"]["title"], m.items["c1"]["status"]) == (arguments["title"], status)
        assert m.items["c1"]["content"] == [{"type": "text", "text": arguments["text"]}]

    async def test_a_subagent_s_card_that_junie_did_not_ask_for_ends_with_the_turn(self, open_chat):
        """A rule in the user's own allowlist lets the call run at once."""
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV, card_form=card_forms.JUNIE)
        updates = [
            _JUNIE_SUBAGENT,
            _junie_card_call("c1", CARD_FORM),
            {**_JUNIE_SUBAGENT, "sessionUpdate": "tool_call_update", "status": "completed"},
        ]

        turn = {"updates": updates, "method": "_test/done", "notify": True}
        await m.command("prompt", text=orjson.dumps(turn).decode())
        await m.until(_turn_done(m, '{"notified": true}'))

        assert "card" not in m.items["c1"]
        assert (m.items["c1"]["title"], m.items["c1"]["status"]) == ("Pick a planet", "completed")
        assert m.items["c1"]["content"] == [{"type": "text", "text": CARD_FORM["text"]}]

    @pytest.mark.parametrize(
        "content",
        [
            _junie_text(_junie_source(CARD_FORM)[:-20]),
            _junie_text("Show a card"),
            _junie_text(_junie_source([CARD_FORM])),
            [],
        ],
        ids=["cut", "not json", "not an object", "no content"],
    )
    async def test_an_input_that_cannot_be_read_gives_the_normal_row_without_a_card(self, open_chat, content):
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=card_forms.JUNIE)

        _agent_sends(m, _junie_card_call("c1", CARD_FORM, content=content))
        await m.until(lambda: "c1" in m.items)
        _agent_sends(m, _ended_junie_card_call("c1", sessionUpdate="tool_call_update"))
        await m.until(lambda: m.items["c1"]["status"] in ("completed", "failed"))

        assert _without_id(m.items["c1"]) == _NO_INPUT_ITEM
        assert _shows_no_source(m, "c1")

    async def test_the_same_title_without_the_mcp_mark_is_no_card(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV, card_form=card_forms.JUNIE)
        call = _junie_card_call("c1", CARD_FORM, _meta={})

        _agent_sends(m, call)
        _agent_sends(m, {**call, "sessionUpdate": "tool_call_update", "status": "completed"})
        await m.until(lambda: m.items.get("c1", {}).get("status") == "completed")

        assert "card" not in m.items["c1"]
        assert m.items["c1"]["title"] == call["title"]

    async def test_stored_cards_come_back_at_a_reload_and_after_a_restart(self, open_chat, tmp_path):
        """The replay has a summary for each call; the inputs are in Junie's
        own record, which stays as it was."""
        record = tmp_path / "junie-home" / "sessions" / "session-261116-204456-ieyl" / "events.jsonl"
        record.parent.mkdir(parents=True)
        stored = {
            "r-all": (CARD_ALL_BLOCKS, "MainAgent"),
            "r-refused": (CARD_UNKNOWN_BLOCK, "MainAgent"),
            "r-subagent": (CARD_FORM, "SubAgent"),
        }
        events = [
            {"event": {"agentEvent": {
                "kind": "McpBlockUpdatedEvent", "stepId": step, "toolName": f"{_OTHER_CARD_SERVER}/show_card",
                "input": _junie_source(arguments), "agent": {"kind": agent}}}}
            for step, (arguments, agent) in stored.items()
        ]
        record.write_bytes(b"".join(orjson.dumps(event) + b"\n" for event in events))
        before = record.read_bytes()
        m = await open_chat(
            argv=_replay_agent([_ended_junie_card_call(step) for step in (*stored, "r-not-stored")]),
            load_session_id=record.parent.name,
            card_form=card_forms.JUNIE,
            stored_cards=functools.partial(junie_transcript.stored_card_calls, tmp_path / "junie-home"),
        )

        def shown() -> dict[str, Any]:
            return {item_id: _without_id(item) for item_id, item in m.items.items() if item["type"] == "tool"}

        await m.until(lambda: len(shown()) == 4)
        first = shown()
        assert first["r-all"] == _fixture_tool("events_card")
        assert first["r-refused"] == _fixture_tool("events_card_failed")
        assert first["r-subagent"] == {
            **_NO_INPUT_ITEM,
            "title": "Pick a planet",
            "status": "completed",
            "content": [{"type": "text", "text": CARD_FORM["text"]}],
        }
        assert first["r-not-stored"] == _NO_INPUT_ITEM

        assert m.session.pid is not None
        psutil.Process(m.session.pid).kill()
        await m.until(lambda: m.status == "error")
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and len(shown()) == 4)
        assert shown() == first
        assert [path for path in (tmp_path / "junie-home").rglob("*") if path.is_file()] == [record]
        assert record.read_bytes() == before


class TestAntigravityModel:
    @pytest.mark.parametrize(
        ("model", "values"),
        [
            (
                "Gemini 3.8 Flash (Low)",
                {"model": "gemini-3.8-flash", "thought_level": "low", "mode": "default"},
            ),
            ("Claude Sonnet 4.6 (Thinking)", {"model": "claude-sonnet-4-6", "mode": "default"}),
        ],
        ids=["model-with-level", "model-without-levels"],
    )
    async def test_the_wizard_model_name_sets_the_session_options(self, open_chat, model, values):
        m = await open_chat(
            argv=fake_agent_argv("antigravity"),
            initial_config=[ConfigIntent(model, category="model")],
            config_resolver=resolve_antigravity_config,
        )

        assert m.status == "ready"
        await m.until(lambda: {o["id"]: o["value"] for o in m.state["config"]} == values)


# ``copilot --acp`` 1.0.129 on an account whose plan lacks the Copilot Fusion
# tier: adds its options as one JSON line to argv[1] and refuses the session.
COPILOT_TIER_REFUSING_AGENT = r"""
import json, sys
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[2:]) + "\n")

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    answer = {"result": {"protocolVersion": 1, "agentCapabilities": {}}}
    if msg["method"] == "session/new":
        answer = {"error": {"code": -32603, "message": (
            "Request session.create failed with message: session construction failed: "
            'model resolution leaf failed: Auto preference "hydrafusion" is disabled: '
            "This tier is not available for the user's Copilot plan.; "
            "choose an enabled Auto preference or another model")}}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], **answer}) + "\n")
    sys.stdout.flush()
"""


class TestCopilotChat:
    """A chat on ``copilot --acp``, against the fake agent's Copilot flavor."""

    AGENT_MODE = "https://agentclientprotocol.com/protocol/session-modes#agent"

    @staticmethod
    def _config(m: TimelineMirror) -> dict[str, Any]:
        return {o["id"]: o["value"] for o in m.state["config"]}

    async def test_allow_all_from_the_wizard_turns_on_the_session_option(self, open_chat):
        m = await open_chat(
            argv=fake_agent_argv("copilot"),
            initial_config=[ConfigIntent("on", option_id="allow_all")],
        )

        assert m.status == "ready"
        await m.until(lambda: self._config(m) == {"mode": self.AGENT_MODE, "allow_all": "on"})

    async def test_without_the_wizard_option_copilot_keeps_asking(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("copilot"))

        assert m.status == "ready"
        await m.until(lambda: bool(m.state.get("config")))
        assert self._config(m) == {"mode": self.AGENT_MODE, "allow_all": "off"}

    async def test_a_fusion_tier_the_plan_lacks_says_what_to_do_and_a_restart_keeps_it(
        self, open_chat, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
        monkeypatch.setattr(cli_launcher, "cli_version", lambda _bin, _env=None: (1, 0, 129))
        launch = await CopilotChatSpec(CopilotLauncher()).prepare(
            AdHocLaunch(cwd=str(tmp_path)), CopilotOptions(fusion_tier="high")
        )
        log = tmp_path / "argv.jsonl"

        m = await open_chat(
            argv=[
                sys.executable, "-c", COPILOT_TIER_REFUSING_AGENT, str(log), *launch.argv[1:]
            ],
            error_text_hints=launch.error_text_hints,
        )

        assert m.status == "error"
        [error] = m.texts("error")
        assert "Copilot Fusion High" in error
        assert "hydrafusion" not in error

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "error" and len(log.read_text().splitlines()) == 2)
        flags = ["--acp", "--model", "fusion", "--fusion-tier", "high"]
        assert [orjson.loads(line) for line in log.read_text().splitlines()] == [flags, flags]

    async def test_a_finished_command_shows_its_output_without_the_shell_line(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("copilot"))

        await m.command("prompt", text="tools")
        await m.until(_turn_done(m, "Done: I updated `main()` and the tests pass."))

        run = next(t for t in m.of_type("tool") if t["title"] == "Run the tests")
        assert run["status"] == "completed"
        assert run["content"] == [
            {"type": "text", "text": "```console\n....\n4 passed in 0.12s\n```"}
        ]
        sent = [
            p.get("text", "")
            for f in m.frames
            if f["t"] == "events"
            for ev in f["events"]
            if ev["type"] == "item" and ev["item"]["id"] == run["id"]
            for p in ev["item"]["content"]
        ]
        assert not any("shellId" in text for text in sent), sent

    async def test_a_read_only_command_runs_unasked_in_a_chat_the_user_started(self, open_chat):
        m = await open_chat(
            argv=fake_agent_argv("copilot"), client_meta=COPILOT_USER_CLIENT_META
        )

        await m.command("prompt", text="readonly")
        await m.until(_turn_done(m, "The working tree is clean."))

        assert not _asked(m.frames)
        assert "awaiting_permission" not in m.attention

        # Copilot reads the opt-in once per process, so a restart sends it again.
        await m.command("prompt", text="crash")
        await m.until(lambda: m.status == "error")
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")
        answered = m.texts("agent").count("The working tree is clean.")
        await m.command("prompt", text="readonly again")
        await m.until(
            lambda: m.status == "ready"
            and m.texts("agent").count("The working tree is clean.") == answered + 1
        )
        assert not _asked(m.frames)

        # A command that writes still asks.
        await m.command("prompt", text="permission")
        await m.until(lambda: bool(m.state.get("requests")))

    async def test_a_read_only_command_asks_in_an_auto_scan_chat(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("copilot"), client_meta=COPILOT_CLIENT_META)

        await m.command("prompt", text="readonly")
        await m.until(lambda: "awaiting_permission" in m.attention and bool(m.state["requests"]))
        [request] = m.state["requests"]
        assert [o["id"] for o in request["options"]] == ["allow_once", "reject_once"]

        await m.command("respond", request_id=request["id"], option_id="allow_once")
        await m.until(_turn_done(m, "The working tree is clean."))

    async def test_send_now_joins_a_turn_that_waits_on_a_background_shell(self, open_chat):
        """A second prompt would make Copilot cancel the waiting one."""
        m = await open_chat(
            argv=fake_agent_argv("copilot"),
            wakes_after_turn=True,
            client_meta=COPILOT_USER_CLIENT_META,
        )
        await m.command("prompt", text="background")
        await m.until(lambda: m.state.get("background") == "waiting")
        queued = await m.command("prompt", text="also check the README")

        steered = await m.command("steer", queue_id=queued["data"]["queue_id"])

        assert steered["data"] == {"steered": True}
        await m.until(lambda: m.status == "ready" and _says(m, "The background tests passed."))
        assert _says(m, "(Noted mid-turn: also check the README)")
        assert m.texts("user") == ["background", "also check the README"]
        assert m.state["queue"] == []
        # A cancelled turn would leave its mark in the timeline.
        assert m.of_type("turn_end") == []


class TestJunieChat:
    """A chat on ``junie --acp=true``, against the fake agent's Junie flavor."""

    @staticmethod
    def _config(m: TimelineMirror) -> dict[str, Any]:
        return {o["id"]: o["value"] for o in m.state["config"]}

    async def test_plan_mode_from_the_wizard_leaves_brave_mode_alone(self, open_chat):
        """Junie's ``brave_mode`` option carries the category "mode"; Plan mode
        is its uncategorized ``mode`` option."""
        m = await open_chat(
            argv=fake_agent_argv("junie"),
            kind=SessionKind.JUNIE,
            initial_config=[ConfigIntent("plan", option_id="mode", required=True)],
        )

        assert m.status == "ready"
        await m.until(lambda: self._config(m).get("mode") == "plan")
        assert self._config(m)["brave_mode"] == "brave-auto"

    async def test_the_plan_review_is_asked_also_when_the_chat_accepts_every_request(
        self, open_chat
    ):
        """Brave mode through an operator command accepts the tool approvals;
        "Implement this plan?" stays the user's own choice."""
        m = await open_chat(
            argv=fake_agent_argv("junie"),
            kind=SessionKind.JUNIE,
            initial_config=[ConfigIntent("plan", option_id="mode", required=True)],
            auto_approve=True,
            decision_tool_prefixes=(JUNIE_PLAN_REVIEW_PREFIX,),
        )
        await m.until(lambda: self._config(m).get("mode") == "plan")

        await m.command("prompt", text="permission")
        await m.until(_turn_done(m, "The build folder is gone."))
        assert not _asked(m.frames)

        await m.command("prompt", text="plan")
        await m.until(lambda: bool(m.state.get("requests")))
        request = m.state["requests"][0]

        assert [o["id"] for o in request["options"]] == [
            "implement",
            "spawn-agentic-team",
            "revise",
            "stop",
        ]
        # The plan is a message of its own.
        assert request["content"] == []
        await m.until(lambda: "awaiting_permission" in m.attention)

        await m.command("respond", request_id=request["id"], option_id="stop")
        await m.until(lambda: m.status == "ready" and m.state["requests"] == [])

    async def test_the_plan_review_is_a_request_card_and_never_a_tool_card(self, open_chat):
        """Junie sends tool call updates for its "Implement this plan?" request,
        and after the work one more for a review id that no tool call
        announced. The request card shows the review; no tool card repeats it."""
        m = await open_chat(
            argv=fake_agent_argv("junie"),
            kind=SessionKind.JUNIE,
            initial_config=[ConfigIntent("plan", option_id="mode", required=True)],
            decision_tool_prefixes=(JUNIE_PLAN_REVIEW_PREFIX,),
        )
        await m.until(lambda: self._config(m).get("mode") == "plan")

        await m.command("prompt", text="plan")
        await m.until(lambda: bool(m.state.get("requests")))
        request = m.state["requests"][0]
        assert request["tool_call_id"].startswith(JUNIE_PLAN_REVIEW_PREFIX)
        assert len(request["options"]) == 4

        answer = await m.command("respond", request_id=request["id"], option_id="implement")
        assert answer["ok"] is True
        await m.until(_turn_done(m, "The login handler now checks for a missing user."))

        assert self._config(m)["mode"] == "default"
        sent = {
            item["id"]
            for f in m.frames
            for item in (
                f["items"]
                if f["t"] == "snapshot"
                else [ev["item"] for ev in f.get("events", []) if ev["type"] == "item"]
            )
        }
        assert {i for i in sent if i.startswith(JUNIE_PLAN_REVIEW_PREFIX)} == set()

    async def test_no_model_for_the_chat_shows_what_to_do(self, open_chat):
        m = await open_chat(
            argv=fake_agent_argv("junie"), kind=SessionKind.JUNIE, error_hints=JUNIE_ERROR_HINTS
        )

        await m.command("prompt", text="nomodel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.texts("error") == [JUNIE_ERROR_HINTS["model_not_available"]]
        assert m.session.pid is not None

    async def test_an_error_without_a_hint_shows_the_agent_s_message(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("junie"), kind=SessionKind.JUNIE)

        await m.command("prompt", text="nomodel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.texts("error") == ["No models are currently available for submission"]


# Opens the stored session ``conv-9`` and lists it second, as "Fix the login
# handler". Logs each request as one JSON line ``{"method", "params"}`` to
# argv[1] and echoes prompts. argv[2] picks the rest: ``plain`` replays no
# title; ``replayed`` replays the title "Replayed title"; ``no-list`` does not
# advertise ``session/list``; ``late`` sends the title "Live title" just
# before its ``session/list`` answer.
STORED_TITLE_AGENT = r"""
import json, sys
log = open(sys.argv[1], "a", encoding="utf-8")
script = sys.argv[2]

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(body):
    send({"method": "session/update", "params": {"sessionId": "conv-9", "update": body}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method, params = msg["method"], msg.get("params") or {}
    log.write(json.dumps({"method": method, "params": params}) + "\n")
    log.flush()
    if method == "initialize":
        session_caps = {} if script == "no-list" else {"list": {}}
        caps = {"loadSession": True, "sessionCapabilities": session_caps}
        result = {"protocolVersion": 1, "agentCapabilities": caps}
    elif method == "session/load":
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Earlier answer."}})
        if script == "replayed":
            update({"sessionUpdate": "session_info_update", "title": "Replayed title"})
        result = {}
    elif method == "session/list":
        if script == "late":
            update({"sessionUpdate": "session_info_update", "title": "Live title"})
        result = {"sessions": [
            {"sessionId": "conv-8", "cwd": params.get("cwd"), "title": "Another session"},
            {"sessionId": "conv-9", "cwd": params.get("cwd"), "title": "Fix the login handler"}]}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in params["prompt"])
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _stored_title_agent(log, script: str) -> list[str]:
    return [sys.executable, "-c", STORED_TITLE_AGENT, str(log), script]


def _params_of(log, method: str) -> list[dict[str, Any]]:
    """The params of each ``method`` request in a ``{"method", "params"}`` log."""
    entries = [orjson.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [entry["params"] for entry in entries if entry["method"] == method]


class TestContinuedSessionTitle:
    """Copilot replays a stored session without its title: the chat takes the
    title from the agent's own session list."""

    async def test_a_replay_without_a_title_takes_it_from_the_session_list(
        self, open_chat, tmp_path
    ):
        log = tmp_path / "agent.log"

        m = await open_chat(load_session_id="conv-9", argv=_stored_title_agent(log, "plain"))
        await m.until(lambda: m.state.get("title") == "Fix the login handler")

        # The sessions list of the clients reads the row, not the chat state.
        assert m.session.to_info().title == "Fix the login handler"
        assert "title" in m.session_events
        assert _params_of(log, "session/list") == [{"cwd": str(tmp_path)}]

    @pytest.mark.parametrize(
        ("script", "title"),
        [("replayed", "Replayed title"), ("no-list", None)],
        ids=["title-in-the-replay", "agent-without-session-list"],
    )
    async def test_the_session_list_is_not_asked(self, open_chat, tmp_path, script, title):
        log = tmp_path / "agent.log"
        m = await open_chat(load_session_id="conv-9", argv=_stored_title_agent(log, script))

        # A lookup would reach the agent before this prompt.
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "echo hello"))

        assert _params_of(log, "session/list") == []
        assert m.state.get("title") == title

    async def test_a_title_that_arrives_during_the_lookup_wins(self, open_chat, tmp_path):
        log = tmp_path / "agent.log"
        m = await open_chat(load_session_id="conv-9", argv=_stored_title_agent(log, "late"))

        # The lookup is answered before this turn ends.
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "echo hello"))

        assert len(_params_of(log, "session/list")) == 1
        assert m.state["title"] == "Live title"
        assert m.session.to_info().title == "Live title"


# Sends the request in the prompt text (JSON ``{"method", "params"}``) to the
# client, then answers with the client's reply: ``{"result": …}`` or ``{"error":
# <code>}``. ``"updates"`` are sent first, each from the session in its ``"from"``
# (default: the conversation's own); ``"notify": true`` sends a
# notification and answers ``{"notified": true}``.
CLIENT_REQUEST_AGENT = r"""
import json, sys
pending = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(body):
    sid = body.pop("from", "asks")
    send({"method": "session/update", "params": {"sessionId": sid, "update": body}})

def end_turn(prompt_id, answer):
    update({"sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": json.dumps(answer, sort_keys=True)}})
    send({"id": prompt_id, "result": {"stopReason": "end_turn"}})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        if msg.get("id") == 900 and pending is not None:
            answer = {"error": msg["error"]["code"]} if "error" in msg else {"result": msg.get("result")}
            end_turn(pending, answer)
            pending = None
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "asks"}
    elif method == "session/prompt":
        request = json.loads(" ".join(block.get("text", "") for block in msg["params"]["prompt"]))
        for body in request.get("updates") or []:
            update(body)
        call = {"method": request["method"], "params": request.get("params") or {}}
        if request.get("notify"):
            send(call)
            end_turn(msg["id"], {"notified": True})
            continue
        pending = msg["id"]
        send({"id": 900, **call})
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
CLIENT_REQUEST_AGENT_ARGV = [sys.executable, "-c", CLIENT_REQUEST_AGENT]

# Cursor in Plan mode that refuses ``session/set_config_option`` (modes ``agent``,
# ``plan``). Prompt ``plan`` asks ``cursor/create_plan`` and ends the turn at the
# answer; ``plan, then wait`` stays open until ``session/cancel``. Any other
# prompt is echoed as ``sent: <text>``.
PLAN_MODE_AGENT = r"""
import json, sys
pending = None
wait = False
MODE = {"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": "plan",
        "options": [{"value": "agent", "name": "Agent"}, {"value": "plan", "name": "Plan"}]}

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        if msg.get("id") == 900 and pending is not None and not wait:
            send({"id": pending, "result": {"stopReason": "end_turn"}})
            pending = None
        continue
    if method == "session/cancel":
        if pending is not None:
            send({"id": pending, "result": {"stopReason": "cancelled"}})
            pending = None
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "plans", "configOptions": [MODE]}
    elif method == "session/set_config_option":
        send({"id": msg["id"], "error": {"code": -32603, "message": "The mode is locked"}})
        continue
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text.startswith("plan"):
            pending, wait = msg["id"], text != "plan"
            send({"id": 900, "method": "cursor/create_plan",
                  "params": {"name": "Cache", "plan": "1. Write it"}})
            continue
        send({"method": "session/update", "params": {"sessionId": "plans", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "sent: " + text}}}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""
PLAN_MODE_AGENT_ARGV = [sys.executable, "-c", PLAN_MODE_AGENT]

# Cursor in Plan mode with a slow mode change. Logs each method to argv[1]; while
# argv[2] exists, ``session/set_config_option`` goes unanswered. Prompt ``plan``
# asks ``cursor/create_plan`` and ends the turn at the answer; any other prompt
# is echoed as ``sent: <text>``.
SLOW_MODE_AGENT = r"""
import json, os, sys, time
log = open(sys.argv[1], "a", encoding="utf-8")
hold = sys.argv[2]
mode = "plan"
pending = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def config():
    return [{"id": "mode", "name": "Mode", "category": "mode", "type": "select", "currentValue": mode,
             "options": [{"value": "agent", "name": "Agent"}, {"value": "plan", "name": "Plan"}]}]

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        if msg.get("id") == 900 and pending is not None:
            send({"id": pending, "result": {"stopReason": "end_turn"}})
            pending = None
        continue
    log.write(method + "\n")
    log.flush()
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "slow", "configOptions": config()}
    elif method == "session/set_config_option":
        while os.path.exists(hold):
            time.sleep(0.02)
        mode = msg["params"]["value"]
        result = {"configOptions": config()}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "plan":
            pending = msg["id"]
            send({"id": 900, "method": "cursor/create_plan",
                  "params": {"name": "Cache", "plan": "1. Write it"}})
            continue
        send({"method": "session/update", "params": {"sessionId": "slow", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "sent: " + text}}}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _slow_mode_agent(log, hold) -> list[str]:
    return [sys.executable, "-c", SLOW_MODE_AGENT, str(log), str(hold)]

# Opens any stored session by replaying the session updates that argv[1]
# holds as a JSON list; those in argv[2] follow the load's answer. argv[3]
# holds the config options, which can be set. A ``[session id, update]`` pair
# goes out on that session, a subagent's.
REPLAY_AGENT = r"""
import json, sys
updates = json.loads(sys.argv[1])
after = json.loads(sys.argv[2])
config = json.loads(sys.argv[3])

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def replay(root, bodies):
    for body in bodies:
        sid, body = body if isinstance(body, list) else (root, body)
        send({"method": "session/update", "params": {"sessionId": sid, "update": body}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    if msg["method"] == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif msg["method"] == "session/load":
        replay(msg["params"]["sessionId"], updates)
        send({"id": msg["id"], "result": {"configOptions": config}})
        replay(msg["params"]["sessionId"], after)
        continue
    elif msg["method"] == "session/set_config_option":
        for option in config:
            if option["id"] == msg["params"]["configId"]:
                option["currentValue"] = msg["params"]["value"]
        result = {"configOptions": config}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _replay_agent(
    updates: list[dict[str, Any] | tuple[str, dict[str, Any]]],
    after: list[dict[str, Any]] | None = None,
    config: list[dict[str, Any]] | None = None,
) -> list[str]:
    return [
        sys.executable,
        "-c",
        REPLAY_AGENT,
        orjson.dumps(updates).decode(),
        orjson.dumps(after or []).decode(),
        orjson.dumps(config or []).decode(),
    ]


class TestReplayedInterruptNote:
    """Claude Code stores a turn that was cut as a message of the user, with
    an answer that no model gave."""

    async def test_it_ends_the_turn_and_is_no_message(self, open_chat):
        def said(kind: str, text: str, **fields: Any) -> dict[str, Any]:
            return {
                "sessionUpdate": f"{kind}_message_chunk",
                "content": {"type": "text", "text": text},
                **fields,
            }

        no_answer = "No response requested."
        quoting = "Why did I see [Request interrupted by user] here?"
        m = await open_chat(
            load_session_id="conv-9",
            argv=_replay_agent(
                [
                    said("user", "Run the tests"),
                    {"sessionUpdate": "tool_call", "toolCallId": "t1", "title": "make test",
                     "kind": "execute", "status": "in_progress"},
                    said("user", "[Request interrupted by user for tool use]"),
                    said("agent", no_answer),
                    said("user", quoting),
                    said("agent", "The turn was stopped."),
                ],
                # A model that says it now is heard.
                after=[said("agent", no_answer, messageId="live")],
            ),
        )
        await m.until(lambda: no_answer in m.texts("agent"))

        assert [i["type"] for i in m.items.values()] == [
            "user", "tool", "turn_end", "user", "agent", "agent",
        ]
        assert m.texts("user") == ["Run the tests", quoting]
        assert m.texts("agent") == ["The turn was stopped.", no_answer]
        assert m.items["t1"]["status"] == "cancelled"
        [end] = m.of_type("turn_end")
        assert end["stop_reason"] == "cancelled"


class TestOtherModelWarning:
    """Codex opens a stored conversation with its default model and warns that
    it ran on another one, before the chat sets that model again."""

    @pytest.mark.parametrize(
        ("offered", "shown"),
        [
            pytest.param(["gpt-5.6-sol", "gpt-5.6-luna"], False, id="model-is-set-again"),
            pytest.param(["gpt-5.6-sol"], True, id="model-is-gone"),
        ],
    )
    async def test_it_is_shown_only_when_it_is_true(self, open_chat, offered, shown):
        warning = (
            "This session was recorded with model `gpt-5.6-luna` but is resuming with "
            "`gpt-5.6-sol`. Consider switching back to `gpt-5.6-luna`."
        )
        m = await open_chat(
            kind=SessionKind.CODEX,
            load_session_id="conv-9",
            initial_config=[ConfigIntent("gpt-5.6-luna", category="model")],
            argv=_replay_agent(
                [
                    {"sessionUpdate": "notice", "severity": "warning", "title": warning},
                    {"sessionUpdate": "notice", "severity": "warning", "title": "Low disk space"},
                ],
                config=[
                    {"id": "model", "name": "Model", "category": "model", "type": "select",
                     "currentValue": "gpt-5.6-sol",
                     "options": [{"value": name, "name": name} for name in offered]},
                ],
            ),
        )

        [model] = m.state["config"]
        assert model["value"] == offered[-1]
        titles = [item["title"] for item in m.of_type("notice")]
        assert titles == ([warning] if shown else []) + ["Low disk space"]


class TestCursorChat:
    """A chat on ``cursor-agent acp``, against the fake agent's Cursor flavor:
    its command output in ``rawOutput``, and its own ``cursor/…`` requests as
    the chat's form, permission request and plan. In Plan mode Cursor only
    stores an accepted plan, so there the plan's card can also start the work."""

    PLAN_TEXT = (
        "The login handler fails for a user without a profile.\n\n"
        "## Steps\n\n1. Read the code\n2. Write the fix\n3. Run the tests"
    )
    STEPS = ["Read the code", "Write the fix", "Run the tests"]

    @staticmethod
    async def _request(m: TimelineMirror, prompt: str) -> dict[str, Any]:
        await m.command("prompt", text=prompt)
        await m.until(lambda: bool(m.state.get("requests")))
        return m.state["requests"][0]

    @staticmethod
    def _call(method: str, params: dict[str, Any], **fields: Any) -> str:
        """A prompt for ``CLIENT_REQUEST_AGENT``."""
        return orjson.dumps({"method": method, "params": params, **fields}).decode()

    async def _answer_of(
        self, m: TimelineMirror, method: str, params: dict[str, Any], **fields: Any
    ) -> dict[str, Any]:
        """What the chat answers to one request of ``CLIENT_REQUEST_AGENT``."""
        await m.command("prompt", text=self._call(method, params, **fields))
        await m.until(lambda: m.status == "ready" and bool(m.texts("agent")))
        return orjson.loads(m.texts("agent")[-1])

    def _plan(self, m: TimelineMirror) -> list[tuple[str, str]]:
        return [(entry["content"], entry["status"]) for entry in m.state.get("plan") or []]

    @staticmethod
    def _mode(m: TimelineMirror) -> str | None:
        return next((o["value"] for o in m.state.get("config") or [] if o["id"] == "mode"), None)

    @staticmethod
    def _ever_queued(m: TimelineMirror) -> list[str]:
        """The text of each message that the queue state has shown."""
        return [
            queued["text"]
            for frame in m.frames
            if frame["t"] == "events"
            for ev in frame["events"]
            if ev["type"] == "state"
            for queued in ev["patch"].get("queue") or []
        ]

    async def _open_in_plan_mode(self, open_chat, **plan_fields: Any) -> TimelineMirror:
        m = await open_chat(argv=fake_agent_argv("cursor"), kind=SessionKind.CURSOR, **plan_fields)
        await m.until(lambda: bool(m.state.get("config")))
        assert (await m.command("set_config", config_id="mode", value="plan"))["ok"] is True
        await m.until(lambda: self._mode(m) == "plan")
        return m

    async def test_bootstrap_reports_the_options_of_cursor(self, open_chat):
        """Cursor sends no ``agentInfo``, and the settings of a model only
        once that model is picked."""
        m = await open_chat(argv=fake_agent_argv("cursor"), kind=SessionKind.CURSOR)

        assert m.status == "ready"
        await m.until(lambda: bool(m.state.get("config")))
        assert {o["id"]: o["value"] for o in m.state["config"]} == {
            "mode": "agent",
            "model": "default",
        }
        assert m.session.to_info().kind is SessionKind.CURSOR

    async def test_a_finished_command_shows_the_output_of_its_raw_output(self, open_chat, tmp_path):
        m = await open_chat(argv=fake_agent_argv("cursor"), markdown_titles=True)

        await m.command("prompt", text="tools")
        await m.until(_turn_done(m, "Done: I updated `main()` and the tests pass."))

        # Cursor writes the command as a Markdown code span.
        run = next(t for t in m.of_type("tool") if t["kind"] == "execute")
        assert run["title"] == "pytest -q"
        assert run["status"] == "completed"
        assert run["content"] == [
            {"type": "text", "text": "```console\n....\n4 passed in 0.12s\n```"}
        ]

    async def test_a_new_file_is_a_diff_without_the_leaked_file_lines(self, open_chat, tmp_path):
        m = await open_chat(argv=fake_agent_argv("cursor"), markdown_titles=True)

        await m.command("prompt", text="tools")
        await m.until(_turn_done(m, "Done: I updated `main()` and the tests pass."))

        # The title names the file; its whole path is the subtitle.
        notes = os.path.join(str(tmp_path), "notes.txt")
        create = next(t for t in m.of_type("tool") if t["title"] == "Edit notes.txt")
        assert (create["subtitle"], create["status"]) == (notes, "completed")
        (diff,) = create["content"]
        assert (diff["type"], diff["path"], diff["new_file"]) == ("diff", notes, True)
        assert (diff["added"], diff["removed"]) == (1, 0)
        assert "The tests pass." in diff["diff"]
        assert "/dev/null" not in diff["diff"] and "++ b/" not in diff["diff"]

    async def test_a_question_is_a_form_and_its_answer_goes_back_per_question(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("cursor"))
        request = await self._request(m, "question")
        await m.until(lambda: "awaiting_permission" in m.attention)

        assert request["kind"] == "form"
        assert request["title"] == "How should I set up the project?"
        assert [(f["key"], f["title"], f["type"]) for f in request["fields"]] == [
            ("framework", "Which framework?", "select"),
            ("extras", "Which extras?", "multiselect"),
        ]
        assert [o["value"] for o in request["fields"][0]["options"]] == ["react", "vue"]

        ok = await m.command(
            "respond",
            request_id=request["id"],
            action="accept",
            values={"framework": "vue", "extras": ["lint", "tests"]},
        )
        assert ok["ok"] is True
        # Each answer is a list of option ids, also for a single choice.
        await m.until(_turn_done(m, 'Got it: {"extras": ["lint", "tests"], "framework": ["vue"]}'))
        assert m.state["requests"] == []

    @pytest.mark.parametrize(
        ("answer", "said"),
        [
            ({"action": "accept", "values": {}}, "skipped"),
            ({"action": "decline"}, "skipped"),
        ],
        ids=["nothing-selected", "declined"],
    )
    async def test_a_question_nobody_answered_is_skipped(self, open_chat, answer, said):
        m = await open_chat(argv=fake_agent_argv("cursor"))
        request = await self._request(m, "question")

        ok = await m.command("respond", request_id=request["id"], **answer)

        assert ok["ok"] is True
        await m.until(_turn_done(m, f"No problem — the questions were {said}."))

    async def test_a_plan_is_a_message_and_a_request_to_accept_it(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("cursor"))
        request = await self._request(m, "plan")
        await m.until(lambda: "awaiting_permission" in m.attention)

        assert request["kind"] == "permission"
        assert request["title"] == "Plan: Fix the login"
        assert [(o["id"], o["name"]) for o in request["options"]] == [
            ("accept", "Accept plan"),
            ("reject", "Reject plan"),
        ]
        # The plan stays in the chat after the answer: it is not in the card.
        assert self.PLAN_TEXT in m.texts("agent")
        assert self._plan(m) == [(step, "pending") for step in self.STEPS]

        ok = await m.command("respond", request_id=request["id"], option_id="accept")
        assert ok["ok"] is True
        await m.until(_turn_done(m, "All three steps are done."))

        assert m.items[request["tool_call_id"]]["status"] == "completed"
        # Each ``cursor/update_todos`` named only the tasks that changed.
        assert self._plan(m) == [(step, "completed") for step in self.STEPS]
        assert self.PLAN_TEXT in m.texts("agent")
        assert m.state["requests"] == []

    async def test_a_plan_card_holds_no_text_and_the_plan_lists_the_tasks_of_its_phases(
        self, open_chat
    ):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)
        # Cursor writes its progress over the content of the plan's tool call.
        progress = {
            "sessionUpdate": "tool_call",
            "toolCallId": "plan-1",
            "title": "Create Plan",
            "kind": "other",
            "status": "pending",
            "content": [{"type": "content", "content": {"type": "text", "text": "Reading the code"}}],
            # The plan is in the tool's input too: only a replay shows it from there.
            "rawInput": {
                "_toolName": "createPlan",
                "name": "Cache",
                "overview": "Add a cache.",
                "plan": "1. Write it\n2. Test it",
            },
        }
        params = {
            "toolCallId": "plan-1",
            "name": "Cache",
            "overview": "Add a cache.",
            "plan": "1. Write it\n2. Test it",
            "todos": [{"id": "a", "content": "Write the cache", "status": "pending"}],
            "phases": [
                {"name": "Checks", "todos": [{"id": "b", "content": "Run the tests", "status": "pending"}]},
                {"name": "Ship", "todos": [{"id": "c", "content": "Open the PR", "status": "pending"}]},
            ],
        }

        request = await self._request(m, self._call("cursor/create_plan", params, updates=[progress]))

        assert (request["kind"], request["title"]) == ("permission", "Plan: Cache")
        assert request["content"] == []
        assert m.items["plan-1"]["content"] == [{"type": "text", "text": "Reading the code"}]
        assert m.texts("agent") == ["Add a cache.\n\n1. Write it\n2. Test it"]

        await m.command("respond", request_id=request["id"], option_id="accept")
        await m.until(lambda: m.status == "ready" and len(m.texts("agent")) == 2)
        assert orjson.loads(m.texts("agent")[-1]) == {"result": {"outcome": {"outcome": "accepted"}}}

        # An update that names one task of a phase changes it in the plan's list.
        merge = {"merge": True, "todos": [{"id": "b", "content": "", "status": "completed"}]}
        await m.command("prompt", text=self._call("cursor/update_todos", merge))
        expected = [
            ("Write the cache", "pending"),
            ("Run the tests", "completed"),
            ("Open the PR", "pending"),
        ]
        await m.until(lambda: m.status == "ready" and self._plan(m) == expected)

    async def test_a_long_plan_is_cut_in_its_message_with_the_chat_s_mark(self, open_chat):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)
        steps = "1. First step\n" + "x" * 40_000 + "\n9. Last step"
        params = {"name": "Big", "overview": "Add a cache.", "plan": steps}

        request = await self._request(m, self._call("cursor/create_plan", params))

        (shown,) = m.texts("agent")
        assert shown.startswith("Add a cache.\n\n1. First step\n")
        assert shown.endswith("\n9. Last step")
        assert "characters not shown" in shown
        assert len(shown) < 40_000

        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(lambda: m.status == "ready" and m.state["requests"] == [])

    async def test_a_rejected_plan_is_dropped(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("cursor"))
        request = await self._request(m, "plan")

        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(_turn_done(m, "OK, I dropped the plan."))

        assert m.items[request["tool_call_id"]]["status"] == "failed"
        # The tasks of a plan that was not accepted are not a plan.
        assert self._plan(m) == []

    async def test_a_plan_is_asked_also_when_the_chat_accepts_every_request(self, open_chat):
        """Accepting a plan is the user's own choice, unlike a tool approval."""
        m = await open_chat(argv=fake_agent_argv("cursor"), auto_approve=True)

        await m.command("prompt", text="permission")
        await m.until(_turn_done(m, "The build folder is gone."))
        assert not _asked(m.frames)

        request = await self._request(m, "plan")
        assert [o["id"] for o in request["options"]] == ["accept", "reject"]
        await m.until(lambda: "awaiting_permission" in m.attention)

        await m.command("respond", request_id=request["id"], option_id="reject")
        await m.until(_turn_done(m, "OK, I dropped the plan."))

    async def test_cancel_answers_a_pending_plan(self, open_chat):
        m = await open_chat(argv=fake_agent_argv("cursor"))
        await self._request(m, "plan")

        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        assert m.state["requests"] == []
        assert m.attention[-1] is None
        assert self._plan(m) == []

    async def test_accept_and_start_in_plan_mode_does_the_work_in_agent_mode(self, open_chat):
        m = await self._open_in_plan_mode(open_chat)
        request = await self._request(m, "plan")

        assert [o["id"] for o in request["options"]] == ["start", "accept", "reject"]

        ok = await m.command("respond", request_id=request["id"], option_id="start")
        assert ok["ok"] is True
        await m.until(_turn_done(m, "All three steps are done."))

        # The chat sent the next message itself, after the turn of the plan.
        assert m.texts("user") == ["plan", "Implement the plan."]
        assert self._mode(m) == "agent"
        assert m.items[request["tool_call_id"]]["status"] == "completed"
        assert self._plan(m) == [(step, "completed") for step in self.STEPS]
        assert m.state["queue"] == []

    async def test_accept_in_plan_mode_only_stores_the_plan(self, open_chat):
        m = await self._open_in_plan_mode(open_chat)
        request = await self._request(m, "plan")
        tool_id = request["tool_call_id"]

        await m.command("respond", request_id=request["id"], option_id="accept")
        await m.until(lambda: m.status == "ready" and bool(m.items[tool_id]["content"]))

        assert m.items[tool_id]["status"] == "completed"
        assert m.texts("user") == ["plan"]
        # A start message would be in the queue before the turn ends.
        assert self._ever_queued(m) == []
        assert self._mode(m) == "plan"
        assert self._plan(m) == [(step, "pending") for step in self.STEPS]

    async def test_the_start_message_waits_in_the_queue_where_it_can_be_removed(self, open_chat):
        m = await open_chat(argv=PLAN_MODE_AGENT_ARGV, kind=SessionKind.CURSOR)
        request = await self._request(m, "plan, then wait")

        await m.command("respond", request_id=request["id"], option_id="start")
        await m.until(lambda: bool(m.state.get("queue")))
        (queued,) = m.state["queue"]
        assert (queued["text"], queued["images"]) == ("Implement the plan.", 0)

        assert (await m.command("dequeue", queue_id=queued["id"]))["ok"] is True
        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        assert m.texts("user") == ["plan, then wait"]
        assert m.state["queue"] == []
        assert self._mode(m) == "plan"

    async def test_a_mode_that_cannot_be_switched_stops_the_start_message(self, open_chat):
        """In Plan mode Cursor would answer the message with another plan."""
        m = await open_chat(argv=PLAN_MODE_AGENT_ARGV, kind=SessionKind.CURSOR)
        request = await self._request(m, "plan")

        await m.command("respond", request_id=request["id"], option_id="start")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.texts("error") == ["Could not switch the mode, so the message was not sent."]
        assert m.texts("user") == ["plan", "Implement the plan."]
        # The agent echoes each message it gets: only the plan is there.
        assert m.texts("agent") == ["1. Write it"]
        assert self._mode(m) == "plan"
        assert m.state["queue"] == []

        # The chat still works: the next message goes out as it is.
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "sent: hello"))

    async def test_a_stop_while_the_mode_switches_never_sends_the_start_message(
        self, open_chat, tmp_path
    ):
        """The Stop finds no prompt at the agent to cancel, so the turn itself
        must drop the message when the mode is switched at last."""
        log, hold = tmp_path / "agent.log", tmp_path / "hold"
        m = await open_chat(argv=_slow_mode_agent(log, hold), kind=SessionKind.CURSOR)
        request = await self._request(m, "plan")
        hold.touch()

        await m.command("respond", request_id=request["id"], option_id="start")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10
        while "session/set_config_option" not in _methods(log):
            assert loop.time() < deadline, _methods(log)
            await asyncio.sleep(0.02)
        assert (await m.command("cancel"))["data"] == {"cancelled": True}
        hold.unlink()
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        (end,) = m.of_type("turn_end")
        assert (end["stop_reason"], end["text"]) == ("cancelled", "Stopped")
        assert m.texts("user") == ["plan", "Implement the plan."]
        assert m.state["cancelling"] is False
        assert m.state["queue"] == []
        # The switch itself went through before the turn saw the Stop.
        assert self._mode(m) == "agent"

        # The chat still works, and the stopped message never reached the agent.
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "sent: hello"))
        assert m.texts("agent") == ["1. Write it", "sent: hello"]
        assert _methods(log).count("session/prompt") == 2

    async def test_a_start_message_refused_for_the_sign_in_is_sent_in_agent_mode_later(
        self, open_chat, tmp_path, monkeypatch
    ):
        """The message that goes out after the sign-in is still the start
        message: it switches to Agent mode, whatever the mode is by then."""
        marker = tmp_path / "signed-out"
        monkeypatch.setenv(FAKE_SIGNED_OUT_ENV, str(marker))
        m = await self._open_in_plan_mode(
            open_chat, sign_in=cursor_sign_in_methods(None, os.environ, fake=True)
        )
        request = await self._request(m, "plan")
        marker.write_text("", encoding="utf-8")

        await m.command("respond", request_id=request["id"], option_id="start")
        await m.until(lambda: m.status == "ready" and _sign_in(m) is not None)
        assert self._mode(m) == "agent"
        # The user goes back to Plan mode while the message waits.
        assert (await m.command("set_config", config_id="mode", value="plan"))["ok"] is True
        await m.until(lambda: self._mode(m) == "plan")
        assert (await m.command("sign_in", action="start", method="cursor"))["ok"] is True
        await m.until(_turn_done(m, "All three steps are done."))

        assert not marker.exists()
        assert self._mode(m) == "agent"
        assert m.texts("user").count("Implement the plan.") == 1
        assert m.state["queue"] == []

    async def test_a_replayed_plan_is_shown_by_its_name_with_its_text(self, open_chat):
        """Cursor replays a plan as its ``createPlan`` tool call only."""
        m = await open_chat(
            load_session_id="external-1111",
            argv=fake_agent_argv("cursor"),
            kind=SessionKind.CURSOR,
        )
        await m.until(lambda: m.state.get("title") == "Earlier session")

        tool = m.items["replay-plan"]
        assert (tool["title"], tool["kind"], tool["status"]) == (
            "Plan: Fix the login",
            "think",
            "completed",
        )
        assert m.texts("agent") == [
            "Sure — I read the handler and fixed the null check.",
            "## Steps\n\n1. Read the code\n2. Write the fix",
        ]
        # The plan was answered in the stored session: nothing is asked again.
        assert not _asked(m.frames)

    async def test_a_replayed_plan_with_a_later_update_is_shown_once(self, open_chat):
        raw_input = {"_toolName": "createPlan", "name": "Cache", "plan": "1. Write it"}
        replay = [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "plan-1",
                "title": "Create Plan: Cache",
                "kind": "other",
                "status": "pending",
                "rawInput": raw_input,
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "plan-1",
                "status": "completed",
                "rawInput": raw_input,
            },
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "The plan is saved."},
            },
        ]

        m = await open_chat(load_session_id="conv-1", argv=_replay_agent(replay))
        await m.until(lambda: m.status == "ready")

        tool = m.items["plan-1"]
        assert (tool["title"], tool["kind"], tool["status"]) == ("Plan: Cache", "think", "completed")
        assert m.texts("agent") == ["1. Write it", "The plan is saved."]

    async def test_a_replayed_plan_with_a_long_name_has_a_title_of_one_cut_line(self, open_chat):
        """The name of a stored plan is the agent's own text, so its title
        goes the way of a live title."""
        name = "Cache `get()`\nfor every user " + "x" * 300
        replay = [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "plan-1",
                "title": "Create Plan",
                "kind": "other",
                "status": "completed",
                "rawInput": {"_toolName": "createPlan", "name": name, "plan": "1. Write it"},
            },
        ]

        m = await open_chat(
            load_session_id="conv-1", argv=_replay_agent(replay), markdown_titles=True
        )
        await m.until(lambda: m.status == "ready")

        tool = m.items["plan-1"]
        shown = ("Plan: Cache get() for every user " + "x" * 300)[:199] + "…"
        assert (tool["title"], tool["kind"]) == (shown, "think")
        assert m.texts("agent") == ["1. Write it"]

    async def test_the_task_list_replaces_or_merges_by_id(self, open_chat):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)
        first = [
            {"id": "a", "content": "Read the code", "status": "in_progress"},
            {"id": "b", "content": "Write the fix", "status": "pending"},
        ]

        assert await self._answer_of(m, "cursor/update_todos", {"todos": first}) == {"result": {}}
        assert self._plan(m) == [("Read the code", "in_progress"), ("Write the fix", "pending")]

        merged = [
            {"id": "a", "content": "", "status": "completed"},
            {"id": "b", "content": "", "status": "cancelled"},
            {"id": "c", "content": "Run the tests", "status": "pending"},
        ]
        await self._answer_of(m, "cursor/update_todos", {"todos": merged, "merge": True})
        assert self._plan(m) == [("Read the code", "completed"), ("Run the tests", "pending")]

        replaced = [{"id": "z", "content": "Start over", "status": "pending"}]
        await self._answer_of(m, "cursor/update_todos", {"todos": replaced})
        assert self._plan(m) == [("Start over", "pending")]

    async def test_a_task_list_sent_as_a_notification_updates_the_plan(self, open_chat):
        """Cursor documents ``cursor/update_todos`` as a notification."""
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)
        todos = [
            {"id": "a", "content": "Read the code", "status": "in_progress"},
            {"id": "b", "content": "Write the fix", "status": "pending"},
        ]

        answer = await self._answer_of(m, "cursor/update_todos", {"todos": todos}, notify=True)

        assert answer == {"notified": True}
        assert self._plan(m) == [("Read the code", "in_progress"), ("Write the fix", "pending")]

    @pytest.mark.parametrize(
        ("method", "answer"),
        [
            ("cursor/task", {"result": {}}),
            ("cursor/generate_image", {"result": {}}),
            ("cursor/open_browser", {"error": -32601}),
            ("other/ask_question", {"error": -32601}),
        ],
        ids=["task-notice", "image-notice", "unknown-cursor-method", "another-prefix"],
    )
    async def test_the_other_requests_need_no_card(self, open_chat, method, answer):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)

        assert await self._answer_of(m, method, {"toolCallId": "t1"}) == answer

        assert not _asked(m.frames)
        assert m.of_type("tool") == []

    async def test_a_question_with_nothing_to_pick_is_skipped_without_a_card(self, open_chat):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV)
        params = {"title": "Pick", "questions": [{"id": "q", "prompt": "Which?", "options": []}]}

        answer = await self._answer_of(m, "cursor/ask_question", params)

        assert answer["result"]["outcome"]["outcome"] == "skipped"
        assert not _asked(m.frames)


class TestClientCapabilities:
    """``clientCapabilities`` of ``initialize``: the chat's own, plus the
    ``_meta`` keys an agent's launch plan asks for (Cursor's model picker)."""

    @staticmethod
    def _capabilities(log) -> dict[str, Any]:
        (params,) = _params_of(log, "initialize")
        return params["clientCapabilities"]

    async def test_the_meta_of_the_launch_plan_goes_to_initialize(self, open_chat, tmp_path):
        log = tmp_path / "agent.log"

        await open_chat(
            load_session_id="conv-9",
            argv=_stored_title_agent(log, "replayed"),
            client_meta={"parameterizedModelPicker": True},
        )

        assert self._capabilities(log) == {
            **session_mod.CLIENT_CAPABILITIES,
            "_meta": {"parameterizedModelPicker": True},
        }
        assert "_meta" not in session_mod.CLIENT_CAPABILITIES

    async def test_a_plan_without_meta_sends_the_capabilities_as_they_are(self, open_chat, tmp_path):
        log = tmp_path / "agent.log"

        await open_chat(load_session_id="conv-9", argv=_stored_title_agent(log, "replayed"))

        assert self._capabilities(log) == session_mod.CLIENT_CAPABILITIES

    async def test_a_plan_with_subagents_declares_them(self, open_chat, tmp_path):
        log = tmp_path / "agent.log"

        await open_chat(
            load_session_id="conv-9", argv=_stored_title_agent(log, "replayed"), subagents=True
        )

        assert self._capabilities(log) == {**session_mod.CLIENT_CAPABILITIES, "subagents": {}}
        assert "subagents" not in session_mod.CLIENT_CAPABILITIES


_NOTES_PATH = "/project/notes.md"
_CREATED_NOTES = {
    "sessionUpdate": "tool_call",
    "toolCallId": "create",
    "title": "Create notes.md",
    "kind": "edit",
    "status": "completed",
    "locations": [{"path": _NOTES_PATH}],
}


def _agent_text(text: str, **fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "agent_message_chunk", **fields, "content": {"type": "text", "text": text}}


class TestToolPathNote:
    """Copilot follows a file tool with a message that only names the file
    again ("Info: <path>"); the tool item already shows that path."""

    async def test_the_note_that_repeats_the_tool_path_is_not_shown(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)

        _agent_sends(m, _CREATED_NOTES)
        _agent_sends(m, _agent_text(f"Info: {_NOTES_PATH}"))
        _agent_sends(m, _agent_text("The notes are ready."))
        await m.until(lambda: bool(m.texts("agent")))

        assert m.texts("agent") == ["The notes are ready."]
        assert m.items["create"]["locations"] == [{"path": _NOTES_PATH}]

    @pytest.mark.parametrize(
        ("tool", "note"),
        [
            (_CREATED_NOTES, _agent_text(f"Note: {_NOTES_PATH}")),
            (_CREATED_NOTES, _agent_text("Info: /project/other.md")),
            (_CREATED_NOTES, _agent_text(f"Info: {_NOTES_PATH}", messageId="answer-1")),
            (None, _agent_text(f"Info: {_NOTES_PATH}")),
        ],
        ids=["other-prefix", "another-path", "part-of-a-message", "no-tool-before"],
    )
    async def test_any_other_agent_text_is_shown(self, open_chat, tool, note):
        m = await open_chat(argv=MINI_AGENT_ARGV)

        if tool is not None:
            _agent_sends(m, tool)
        _agent_sends(m, note)
        _agent_sends(m, _agent_text(" Done."))
        await m.until(lambda: "".join(m.texts("agent")).endswith(" Done."))

        assert "".join(m.texts("agent")) == note["content"]["text"] + " Done."


# Logs each request to argv[1] as one line: the method, and for a prompt its
# text after a space. Opens earlier sessions and echoes prompts. While the
# file named by argv[2] exists, ``session/load`` is refused.
RELOAD_AGENT = r"""
import json, os, sys
log = open(sys.argv[1], "a", encoding="utf-8")
refuse = sys.argv[2]

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method, params = msg["method"], msg.get("params") or {}
    text = " ".join(block.get("text", "") for block in params.get("prompt") or [])
    log.write(f"{method} {text}".strip() + "\n")
    log.flush()
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif method == "session/load":
        if os.path.exists(refuse):
            send({"id": msg["id"], "error": {"code": -32603, "message": "Conversation unavailable"}})
            continue
        result = {}
    elif method == "session/prompt":
        send({"method": "session/update", "params": {"sessionId": params["sessionId"], "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}}}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _reload_agent(log, refuse) -> list[str]:
    return [sys.executable, "-c", RELOAD_AGENT, str(log), str(refuse)]


@contextmanager
def _other_app_holds(path: Path) -> Iterator[None]:
    """Another app's ``agy`` presence lock (``flock`` belongs to an open
    file, so a second descriptor here stands in for another process)."""
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _free_for_another_app(path: Path) -> bool:
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(fd)
    return True


@pytest.mark.skipif(sys.platform == "win32", reason="the presence lock is POSIX only")
class TestConversationPresence:
    """A chat on an Antigravity conversation holds ``agy``'s presence lock
    while the conversation is open, and warns once when another app on the
    PC has it open. When that app closes it, the next message loads the
    conversation again before it is sent."""

    WARNING = "This conversation is also open in another app on your PC"
    LOADED = "Loaded the latest messages"

    @staticmethod
    def _lock(tmp_path: Path, session_id: str) -> Path:
        return tmp_path / "agy" / "presence" / f"{session_id}.lock"

    async def _open(
        self,
        open_chat,
        tmp_path: Path,
        load_session_id: str | None = "external-1111",
        argv: list[str] | None = None,
    ):
        return await open_chat(
            load_session_id=load_session_id,
            argv=argv or fake_agent_argv("antigravity"),
            presence=ConversationPresence(tmp_path / "agy"),
        )

    async def _open_while_another_app_has_it(self, open_chat, tmp_path: Path, log: Path):
        """The chat opens with the warning; then the other app closes it."""
        with _other_app_holds(self._lock(tmp_path, "external-1111")):
            m = await self._open(open_chat, tmp_path, argv=_reload_agent(log, tmp_path / "refuse"))
            await m.until(lambda: self.WARNING in _notices(m))
        return m

    @staticmethod
    def _before_the_reload(
        monkeypatch, session: ChatSession, step: Callable[[], Awaitable[None]]
    ) -> None:
        """Runs ``step`` after the turn gave its message to the reload, before
        the old agent process starts to close."""
        reload = session._reload_conversation

        async def step_then_reload() -> None:
            await step()
            await reload()

        monkeypatch.setattr(session, "_reload_conversation", step_then_reload)

    async def test_the_chat_holds_the_conversation_until_it_stops(self, open_chat, tmp_path):
        lock = self._lock(tmp_path, "external-1111")

        m = await self._open(open_chat, tmp_path)

        assert m.status == "ready"
        assert _free_for_another_app(lock) is False
        assert self.WARNING not in _notices(m)

        await m.session.stop()
        await m.until(lambda: "stopped" in m.session_events)

        assert _free_for_another_app(lock) is True


    async def test_another_app_on_the_conversation_gets_one_warning(self, open_chat, tmp_path):
        lock = self._lock(tmp_path, "external-1111")
        with _other_app_holds(lock):
            m = await self._open(open_chat, tmp_path)
            assert m.status == "ready"
            await m.until(lambda: self.WARNING in _notices(m))

            await m.command("prompt", text="hello")
            await m.until(_turn_done(m, "You said: hello"))

            assert _notices(m).count(self.WARNING) == 1
            notice = next(n for n in m.of_type("notice") if n.get("title") == self.WARNING)
            assert notice["severity"] == "warning"

        # The other app closed it, maybe after turns of its own: the next
        # turn takes the conversation and loads it again before it sends.
        old_epoch = m.epoch
        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "You said: again"))

        assert m.epoch != old_epoch
        assert _free_for_another_app(lock) is False
        assert _notices(m) == [self.LOADED]

    async def test_the_message_after_the_other_app_closes_it_is_sent_once_after_the_reload(
        self, open_chat, tmp_path
    ):
        log = tmp_path / "agent.log"
        m = await self._open_while_another_app_has_it(open_chat, tmp_path, log)
        old_epoch = m.epoch

        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "echo again"))

        assert m.epoch != old_epoch
        assert _methods(log) == [
            "initialize",
            "session/load",
            "initialize",
            "session/load",
            "session/prompt again",
        ]
        assert [item["type"] for item in m.items.values()] == ["notice", "user", "agent"]
        assert _notices(m) == [self.LOADED]
        assert m.texts("user") == ["again"]
        assert m.state["queue"] == []

    async def test_a_message_sent_while_the_conversation_reloads_goes_out_after_the_first(
        self, open_chat, tmp_path, monkeypatch
    ):
        """The old agent process is about to close: neither message may
        start on it."""
        log = tmp_path / "agent.log"
        m = await self._open_while_another_app_has_it(open_chat, tmp_path, log)
        queues: list[list[str]] = []

        async def second_message() -> None:
            await m.session.handle_command(b'{"id": "second", "op": "prompt", "text": "second"}')
            queues.append([q["text"] for q in m.session.timeline.state["queue"]])

        self._before_the_reload(monkeypatch, m.session, second_message)

        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "echo second"))

        assert m.results["second"]["data"]["queued"] is True
        assert queues == [["again", "second"]]
        assert _methods(log) == [
            "initialize",
            "session/load",
            "initialize",
            "session/load",
            "session/prompt again",
            "session/prompt second",
        ]
        assert m.texts("user") == ["again", "second"]
        assert m.texts("agent") == ["echo again", "echo second"]
        assert m.state["queue"] == []
        assert _notices(m) == [self.LOADED]
        notice = m.of_type("notice")[0]
        assert notice["severity"] == "info"
        assert "your message" not in notice["text"]

    async def test_while_the_conversation_reloads_stop_has_no_turn_and_keeps_the_message(
        self, open_chat, tmp_path, monkeypatch
    ):
        log = tmp_path / "agent.log"
        m = await self._open_while_another_app_has_it(open_chat, tmp_path, log)
        seen: list[dict[str, Any]] = []

        async def stop() -> None:
            state = m.session.timeline.state
            seen.append({k: state.get(k) for k in ("status", "turn_started_at", "cancelling")})
            await m.session.handle_command(b'{"id": "stop", "op": "cancel"}')
            seen.append({"queue": [q["text"] for q in state["queue"]]})

        self._before_the_reload(monkeypatch, m.session, stop)

        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "echo again"))

        assert seen == [
            {"status": "starting", "turn_started_at": None, "cancelling": False},
            {"queue": ["again"]},
        ]
        assert m.results["stop"]["data"] == {"cancelled": False}
        assert _methods(log) == [
            "initialize",
            "session/load",
            "initialize",
            "session/load",
            "session/prompt again",
        ]
        assert m.of_type("turn_end") == []
        assert m.state["queue"] == []
        assert m.state["cancelling"] is False

    @pytest.mark.parametrize("lock_at_open", [True, False], ids=["held-at-open", "taken-by-a-turn"])
    async def test_without_another_app_messages_are_sent_without_a_reload(
        self, open_chat, tmp_path, lock_at_open
    ):
        """``taken-by-a-turn``: the presence folder cannot be made while the
        chat opens, so the first turn takes the lock with no conflict seen."""
        log = tmp_path / "agent.log"
        blocker = tmp_path / "agy" / "presence"
        if not lock_at_open:
            blocker.parent.mkdir(parents=True)
            blocker.write_text("")
        m = await self._open(open_chat, tmp_path, argv=_reload_agent(log, tmp_path / "refuse"))
        assert self.WARNING not in _notices(m)
        if not lock_at_open:
            blocker.unlink()
        epoch = m.epoch

        await m.command("prompt", text="one")
        await m.until(_turn_done(m, "echo one"))
        await m.command("prompt", text="two")
        await m.until(_turn_done(m, "echo two"))

        assert m.epoch == epoch
        assert _methods(log) == [
            "initialize",
            "session/load",
            "session/prompt one",
            "session/prompt two",
        ]
        assert self.LOADED not in _notices(m)
        assert _free_for_another_app(self._lock(tmp_path, "external-1111")) is False

    async def test_while_another_app_still_has_it_messages_are_sent_without_a_reload(
        self, open_chat, tmp_path
    ):
        log = tmp_path / "agent.log"
        with _other_app_holds(self._lock(tmp_path, "external-1111")):
            m = await self._open(open_chat, tmp_path, argv=_reload_agent(log, tmp_path / "refuse"))
            await m.until(lambda: self.WARNING in _notices(m))
            epoch = m.epoch

            await m.command("prompt", text="one")
            await m.until(_turn_done(m, "echo one"))
            await m.command("prompt", text="two")
            await m.until(_turn_done(m, "echo two"))

            assert m.epoch == epoch
            assert _methods(log) == [
                "initialize",
                "session/load",
                "session/prompt one",
                "session/prompt two",
            ]
            assert _notices(m) == [self.WARNING]

    async def test_a_stop_while_the_turn_takes_the_conversation_sends_nothing(
        self, open_chat, tmp_path
    ):
        """Prompt and Stop handled in one loop tick: the turn takes the lock
        with the Stop already pending, so it neither sends nor reloads."""
        log = tmp_path / "agent.log"
        m = await self._open_while_another_app_has_it(open_chat, tmp_path, log)
        epoch = m.epoch

        await m.session.handle_command(b'{"op": "prompt", "text": "again"}')
        cancelled = await m.command("cancel")

        assert cancelled["data"] == {"cancelled": True}
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))
        assert [t["stop_reason"] for t in m.of_type("turn_end")] == ["cancelled"]
        assert m.epoch == epoch
        assert _methods(log) == ["initialize", "session/load"]
        assert self.LOADED not in _notices(m)
        assert m.state["queue"] == []

    async def test_after_such_a_stop_the_next_message_still_reloads_first(
        self, open_chat, tmp_path
    ):
        """The stopped turn took the lock but sent nothing: the agent still
        has the copy from before the other app's turns."""
        log = tmp_path / "agent.log"
        m = await self._open_while_another_app_has_it(open_chat, tmp_path, log)
        await m.session.handle_command(b'{"op": "prompt", "text": "stopped"}')
        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))
        epoch = m.epoch

        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "echo again"))

        assert _methods(log) == [
            "initialize",
            "session/load",
            "initialize",
            "session/load",
            "session/prompt again",
        ]
        assert m.epoch != epoch
        assert _notices(m) == [self.LOADED]

    async def test_a_turn_that_takes_the_conversation_after_a_new_one_is_asked_sends_nothing(
        self, open_chat, tmp_path, monkeypatch
    ):
        """The turn has the lock (so it would reload), but runs on only after
        a new conversation's request and a message in the same burst: its
        message must neither go out nor wait for the new conversation."""
        with _other_app_holds(self._lock(tmp_path, "external-1111")):
            m = await self._open(open_chat, tmp_path)
            await m.until(lambda: self.WARNING in _notices(m))
        hold = m.session._hold_presence
        taken = asyncio.Event()
        resume = asyncio.get_running_loop().create_future()

        async def take_then_wait() -> None:
            await hold()
            if not taken.is_set():
                taken.set()
                await resume

        monkeypatch.setattr(m.session, "_hold_presence", take_then_wait)
        await m.session.handle_command(b'{"id": "a", "op": "prompt", "text": "A"}')
        await asyncio.wait_for(taken.wait(), 20)
        old_epoch = m.epoch

        # The turn wakes up first: it is in the loop's queue before the request's task.
        resume.set_result(None)
        await m.session.handle_command(b'{"id": "n1", "op": "new_conversation"}')
        await m.session.handle_command(b'{"id": "b", "op": "prompt", "text": "B"}')
        await m.until(lambda: {"n1", "b"} <= m.results.keys())

        assert m.results["n1"]["ok"] is True
        assert m.results["b"]["data"]["queued"] is True
        await m.until(lambda: m.epoch != old_epoch and "You said: B" in m.texts("agent"))
        await m.until(lambda: m.status == "ready")
        assert m.texts("user") == ["B"]
        assert m.state["queue"] == []
        assert self.LOADED not in _notices(m)
        assert _fake_agent_pids() == {m.session.pid}

    async def test_a_reload_the_agent_refuses_keeps_the_message_for_restart(
        self, open_chat, tmp_path
    ):
        log, refuse = tmp_path / "agent.log", tmp_path / "refuse"
        m = await self._open_while_another_app_has_it(open_chat, tmp_path, log)
        refuse.touch()

        await m.command("prompt", text="again")
        await m.until(lambda: m.status == "error")

        assert "session/prompt again" not in _methods(log)
        assert [q["text"] for q in m.state["queue"]] == ["again"]
        assert self.LOADED not in _notices(m)

        refuse.unlink()
        assert (await m.command("restart"))["ok"] is True
        await m.until(_turn_done(m, "echo again"))

        assert _methods(log).count("session/prompt again") == 1
        assert self.LOADED not in _notices(m)
        assert m.state["queue"] == []

    async def test_a_restart_warns_again_while_another_app_still_has_it(self, open_chat, tmp_path):
        """The reload clears the timeline, warning included."""
        lock = self._lock(tmp_path, "external-1111")
        with _other_app_holds(lock):
            m = await self._open(open_chat, tmp_path)
            await m.until(lambda: self.WARNING in _notices(m))
            await m.command("prompt", text="crash now")
            await m.until(lambda: m.status == "error")
            old_epoch = m.epoch

            assert (await m.command("restart"))["ok"] is True
            await m.until(lambda: m.status == "ready" and m.epoch != old_epoch)
            await m.until(lambda: self.WARNING in _notices(m))

            assert _notices(m).count(self.WARNING) == 1

    async def test_a_crash_lets_the_conversation_go_and_restart_takes_it_back(
        self, open_chat, tmp_path
    ):
        lock = self._lock(tmp_path, "external-1111")
        m = await self._open(open_chat, tmp_path)
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")

        assert _free_for_another_app(lock) is True

        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state.get("title") == "Earlier session")

        assert _free_for_another_app(lock) is False


def _sign_in(m: TimelineMirror) -> dict[str, Any] | None:
    return next((r for r in m.state.get("requests") or [] if r["kind"] == "sign_in"), None)


class TestAntigravityKeyAuth:
    """A signed-out Antigravity chat with a Gemini API key whose ``chat``
    switch is on: the fake agent's Antigravity flavor signs a process in on
    ``authenticate`` with ``_meta.apiKey``, or with ``GEMINI_API_KEY`` in its
    env when ``MOBAIDE_FAKE_AGY_NO_META`` stands in for a build without
    ``_meta`` support."""

    KEY = "AIzaSyTestKey0123456789abcdefghijklmnop"

    @pytest.fixture(autouse=True)
    def signed_out(self, tmp_path, monkeypatch) -> None:
        marker = tmp_path / "signed-out"
        marker.write_text("", encoding="utf-8")
        monkeypatch.setenv(FAKE_SIGNED_OUT_ENV, str(marker))
        monkeypatch.delenv(GEMINI_KEY_ENV, raising=False)
        monkeypatch.delenv("MOBAIDE_FAKE_AGY_NO_META", raising=False)

    async def _open(self, open_chat, auth: AcpKeyAuth | None, **plan: Any) -> TimelineMirror:
        return await open_chat(
            argv=fake_agent_argv("antigravity"),
            authenticate=lambda: auth,
            sign_in=antigravity_sign_in_methods(None, os.environ, fake=True),
            **plan,
        )

    async def test_the_key_signs_in_through_authenticate_and_stays_out_of_the_env(self, open_chat):
        m = await self._open(open_chat, AcpKeyAuth(GEMINI_AUTH_METHOD, self.KEY, GEMINI_KEY_ENV))

        assert m.status == "ready"
        assert _sign_in(m) is None
        assert m.session._key_in_env is False
        assert GEMINI_KEY_ENV not in m.session._process_env()

    async def test_an_agent_that_refuses_the_key_in_meta_gets_it_in_its_env(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_AGY_NO_META", "1")

        m = await self._open(open_chat, AcpKeyAuth(GEMINI_AUTH_METHOD, self.KEY, GEMINI_KEY_ENV))

        assert m.status == "ready"
        assert _sign_in(m) is None
        assert m.session._key_in_env is True
        assert m.session._process_env()[GEMINI_KEY_ENV] == self.KEY

    async def test_an_auto_scan_chat_never_puts_the_key_in_the_env(self, open_chat, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_AGY_NO_META", "1")

        m = await self._open(
            open_chat,
            AcpKeyAuth(GEMINI_AUTH_METHOD, self.KEY, GEMINI_KEY_ENV),
            key_env_fallback=False,
            settle=False,
        )
        await m.until(lambda: m.status == "error")

        assert m.session._key_in_env is False
        assert GEMINI_KEY_ENV not in m.session._process_env()

    async def test_with_the_switch_off_the_agent_asks_for_a_sign_in(self, open_chat):
        m = await self._open(open_chat, None)
        await m.until(lambda: _sign_in(m) is not None)

        assert m.session._key_in_env is False


class TestSignIn:
    """The fake agent is signed out while the marker file exists; its fake
    login prints a sign-in page, refuses the code ``bad``, fails on ``fail``
    and removes the marker on any other code."""

    NOT_SIGNED_IN = "Claude Code is not signed in on your PC. Sign in to continue."
    SIGNED_IN = "Signed in to Claude Code"

    @pytest.fixture
    def signed_out(self, tmp_path, monkeypatch) -> Path:
        marker = tmp_path / "signed-out"
        marker.write_text("", encoding="utf-8")
        monkeypatch.setenv(FAKE_SIGNED_OUT_ENV, str(marker))
        monkeypatch.setattr(signin, "SUBMIT_SETTLE", 0.3)
        return marker

    @staticmethod
    def _claude() -> dict[str, Any]:
        return {"sign_in": claude_sign_in_methods(None, os.environ, fake=True)}

    @staticmethod
    def _codex() -> dict[str, Any]:
        return {
            "argv": fake_agent_argv("codex"),
            "sign_in": codex_sign_in_methods(None, os.environ, fake=True),
        }

    @staticmethod
    def _copilot() -> dict[str, Any]:
        return {
            "argv": fake_agent_argv("copilot"),
            "sign_in": copilot_sign_in_methods(None, os.environ, fake=True),
        }

    @staticmethod
    def _cursor() -> dict[str, Any]:
        return {
            "argv": fake_agent_argv("cursor"),
            "sign_in": cursor_sign_in_methods(None, os.environ, fake=True),
        }

    @staticmethod
    def _pi() -> dict[str, Any]:
        return {
            "argv": fake_agent_argv("pi"),
            "sign_in": pi_sign_in_methods(None, os.environ, fake=True),
            "sign_in_prompt": PI_SIGN_IN_PROMPT,
        }

    async def _at_the_code_field(self, m: TimelineMirror) -> dict[str, Any]:
        started = await m.command("sign_in", action="start", method="claude_ai")
        assert started["ok"] is True
        await m.until(lambda: _sign_in(m) is not None and _sign_in(m)["input"] is not None)
        request = _sign_in(m)
        assert request is not None
        return request

    async def test_a_signed_out_agent_offers_the_sign_in(self, open_chat, signed_out):
        m = await open_chat(**self._claude())
        await m.until(lambda: _sign_in(m) is not None)

        request = _sign_in(m)
        assert request is not None
        assert request["id"] == "sign-in"
        assert request["title"] == "Sign in to Claude Code"
        assert request["stage"] == "choose"
        assert [x["id"] for x in request["methods"]] == ["claude_ai", "console"]
        await m.until(lambda: "review" in [c["name"] for c in m.state.get("commands") or []])
        assert [c["name"] for c in m.state["commands"]] == [
            "review", "test", "compact", "clear", "login"
        ]

    async def test_a_signed_in_chat_offers_nothing(self, open_chat):
        m = await open_chat(**self._claude())
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))

        assert _sign_in(m) is None

    async def test_the_sign_in_page_and_the_code_field(self, open_chat, signed_out):
        m = await open_chat(**self._claude())

        request = await self._at_the_code_field(m)

        assert request["stage"] == "waiting"
        assert request["url"] == "https://example.com/claude/sign-in?state=fake"
        assert request["input"] == {"label": "Code from the sign-in page", "secret": False}
        assert (request["busy"], request["error"]) == (False, None)

    async def test_a_refused_message_is_sent_once_signed_in(self, open_chat, signed_out):
        m = await open_chat(**self._claude())
        await m.until(lambda: m.status == "ready")
        first_session = m.state["acp_session_id"]

        await m.command("prompt", text="hello")
        await m.until(lambda: self.NOT_SIGNED_IN in m.texts("error"))
        await self._at_the_code_field(m)
        submitted = await m.command("sign_in", action="submit", value="good")
        assert submitted["ok"] is True
        await m.until(
            lambda: self.SIGNED_IN in _notices(m) and "You said: hello" in m.texts("agent")
        )

        assert _sign_in(m) is None
        assert not signed_out.exists()
        # Nothing was stored before the sign-in, so a new session started.
        assert m.state["acp_session_id"] != first_session
        assert _notices(m).count(self.SIGNED_IN) == 1

    async def test_a_chat_with_turns_reloads_its_conversation_after_the_sign_in(
        self, open_chat, tmp_path, monkeypatch
    ):
        marker = tmp_path / "signed-out"
        monkeypatch.setenv(FAKE_SIGNED_OUT_ENV, str(marker))
        m = await open_chat(**self._claude())
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))
        session_id = m.state["acp_session_id"]
        marker.write_text("", encoding="utf-8")

        await m.command("prompt", text="again")
        await m.until(lambda: _sign_in(m) is not None)
        await self._at_the_code_field(m)
        await m.command("sign_in", action="submit", value="good")
        await m.until(lambda: self.SIGNED_IN in _notices(m) and "You said: again" in m.texts("agent"))

        assert m.state["acp_session_id"] == session_id
        assert m.state.get("title") == "Earlier session"

    async def test_a_wrong_code_is_shown_and_a_failed_login_goes_back_to_the_methods(
        self, open_chat, signed_out
    ):
        m = await open_chat(**self._claude())
        await self._at_the_code_field(m)

        await m.command("sign_in", action="submit", value="bad")
        await m.until(lambda: _sign_in(m)["error"] is not None)
        wrong = _sign_in(m)
        assert wrong["error"] == "Invalid code. Check the code and try again."
        assert (wrong["stage"], wrong["busy"]) == ("waiting", False)

        await m.command("sign_in", action="submit", value="fail")
        await m.until(lambda: _sign_in(m)["stage"] == "choose")

        assert _sign_in(m)["error"] == (
            "The sign-in did not finish.\nLogin failed: the sign-in server refused the code."
        )
        assert signed_out.exists()

    async def test_cancel_drops_the_sign_in(self, open_chat, signed_out):
        m = await open_chat(**self._claude())
        await self._at_the_code_field(m)

        cancelled = await m.command("sign_in", action="cancel")

        assert cancelled["ok"] is True
        assert m.state["requests"] == []
        assert signed_out.exists()

    @pytest.mark.parametrize(
        ("fields", "error"),
        [
            ({"action": "dance"}, "Unknown action"),
            ({"action": "start", "method": "nope"}, "Unknown sign-in method"),
            ({"action": "submit", "value": "abc"}, "Nothing to submit"),
        ],
    )
    async def test_invalid_commands_are_refused(self, open_chat, fields, error):
        m = await open_chat(**self._claude())

        result = await m.command("sign_in", **fields)

        assert result["error"] == error

    async def test_slash_login_opens_the_sign_in_instead_of_a_prompt(self, open_chat):
        m = await open_chat(**self._claude())

        result = await m.command("prompt", text="/Login")
        await m.until(lambda: _sign_in(m) is not None)

        assert result["data"] == {"queued": False, "queue_id": None}
        assert _sign_in(m)["stage"] == "choose"
        assert m.texts("user") == []

    async def test_slash_login_during_a_turn_is_refused(self, open_chat):
        m = await open_chat(**self._claude())
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running")

        result = await m.command("prompt", text="/login")

        assert result["error"] == "Wait for the current turn to end, or stop it, then sign in."
        assert _sign_in(m) is None

    async def test_without_sign_in_methods_slash_login_goes_to_the_agent(self, open_chat):
        m = await open_chat()

        await m.command("prompt", text="/login")

        await m.until(_turn_done(m, "You said: /login"))
        assert _sign_in(m) is None

    async def test_without_sign_in_methods_the_agents_own_hint_is_shown(
        self, open_chat, signed_out
    ):
        # OpenCode has no account of its own: the generic "sign in on the PC"
        # text would send the user to a login that does not exist.
        hint = "Connect a model provider in OpenCode on the PC."
        m = await open_chat(argv=fake_agent_argv("opencode"), sign_in_hint=hint)

        await m.command("prompt", text="hi")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("error")))

        assert m.texts("error") == [hint]
        assert _sign_in(m) is None

    async def test_a_codex_start_refused_for_the_login_offers_the_sign_in(
        self, open_chat, signed_out
    ):
        m = await open_chat(**self._codex())
        await m.until(lambda: m.status == "error" and _sign_in(m) is not None)

        assert m.state["error"] == self.NOT_SIGNED_IN
        assert [x["id"] for x in _sign_in(m)["methods"]] == ["chatgpt", "api_key"]

    async def test_a_codex_api_key_starts_the_agent(self, open_chat, signed_out):
        m = await open_chat(**self._codex())
        await m.until(lambda: _sign_in(m) is not None)

        await m.command("sign_in", action="start", method="api_key")
        assert _sign_in(m)["input"] == {"label": "OpenAI API key", "secret": True}
        refused = await m.command("sign_in", action="submit", value="bad")
        assert refused["ok"] is True
        await m.until(lambda: _sign_in(m)["error"] is not None)
        assert _sign_in(m)["error"] == "Incorrect API key provided (fake agent)."

        await m.command("sign_in", action="submit", value="sk-test")
        await m.until(lambda: m.status == "ready" and self.SIGNED_IN in _notices(m))

        assert m.state["error"] is None
        assert _sign_in(m) is None

    async def test_a_codex_device_login_shows_the_one_time_code_and_finishes_alone(
        self, open_chat, signed_out
    ):
        m = await open_chat(**self._codex())
        await m.until(lambda: _sign_in(m) is not None)

        await m.command("sign_in", action="start", method="chatgpt")
        await m.until(lambda: _sign_in(m)["url"] is not None)
        request = _sign_in(m)
        assert request["url"] == "https://example.com/codex/sign-in?state=fake"
        assert request["user_code"] == "FAKE-12345"
        assert (request["input"], request["busy"]) == (None, True)

        await m.until(lambda: m.status == "ready" and self.SIGNED_IN in _notices(m))
        assert not signed_out.exists()

    async def test_a_copilot_device_login_reads_the_page_and_the_code_from_one_line(
        self, open_chat, signed_out
    ):
        """``copilot login --device-code`` prints the page and the code in one
        line; Copilot refuses ``session/new`` until the login is done."""
        m = await open_chat(**self._copilot())
        await m.until(lambda: m.status == "error" and _sign_in(m) is not None)
        assert m.state["error"] == self.NOT_SIGNED_IN
        assert [x["id"] for x in _sign_in(m)["methods"]] == ["github"]

        await m.command("sign_in", action="start", method="github")
        await m.until(lambda: _sign_in(m)["url"] is not None)
        request = _sign_in(m)
        assert request["url"] == "https://example.com/copilot/sign-in?state=fake"
        assert request["user_code"] == "FAKE-1234"
        assert (request["input"], request["busy"]) == (None, True)

        await m.until(lambda: m.status == "ready" and self.SIGNED_IN in _notices(m))
        assert not signed_out.exists()

    async def test_a_cursor_login_shows_only_the_page_and_finishes_alone(
        self, open_chat, signed_out
    ):
        """``cursor-agent login`` prints a sign-in page and no code; Cursor
        refuses ``session/new`` until the login is done."""
        m = await open_chat(**self._cursor())
        await m.until(lambda: m.status == "error" and _sign_in(m) is not None)
        assert m.state["error"] == self.NOT_SIGNED_IN
        assert [x["id"] for x in _sign_in(m)["methods"]] == ["cursor"]

        await m.command("sign_in", action="start", method="cursor")
        await m.until(lambda: _sign_in(m)["url"] is not None)
        request = _sign_in(m)
        assert request["url"] == "https://example.com/cursor/sign-in?state=fake"
        assert request["user_code"] is None
        assert (request["input"], request["busy"]) == (None, True)

        await m.until(lambda: m.status == "ready" and self.SIGNED_IN in _notices(m))
        assert not signed_out.exists()

    @pytest.mark.parametrize("method", ["openai-codex", "github-copilot"])
    async def test_a_pi_sign_in_offers_the_accounts_and_reads_the_page_and_the_code(
        self, open_chat, signed_out, method
    ):
        """A Pi with no provider refuses ``session/new``. The card says what
        the chat can sign in to; ``pi auth login <provider> --no-browser``
        prints the page and the code in one line. The Copilot login first asks
        for a GitHub Enterprise domain, which the user never sees."""
        m = await open_chat(**self._pi())
        await m.until(lambda: m.status == "error" and _sign_in(m) is not None)
        assert m.state["error"] == self.NOT_SIGNED_IN
        assert [x["id"] for x in _sign_in(m)["methods"]] == [
            "openai-codex",
            "anthropic",
            "github-copilot",
            "radius",
            "openrouter-key",
            "google-key",
            "openai-key",
            "anthropic-key",
        ]
        assert _sign_in(m)["text"] == PI_SIGN_IN_PROMPT

        await m.command("sign_in", action="start", method=method)
        await m.until(lambda: _sign_in(m)["url"] is not None)
        request = _sign_in(m)
        assert request["url"] == "https://example.com/pi/sign-in?state=fake"
        assert request["user_code"] == "FAKE-12345"
        assert (request["input"], request["busy"]) == (None, True)

        await m.until(lambda: m.status == "ready" and self.SIGNED_IN in _notices(m))
        assert not signed_out.exists()

    async def test_refused_messages_over_the_queue_limit_drop_the_oldest(
        self, open_chat, signed_out, monkeypatch
    ):
        monkeypatch.setattr(session_mod, "QUEUE_MAX", 2)
        m = await open_chat(**self._claude())
        await m.until(lambda: m.status == "ready")

        for text in ("one", "two", "three"):
            assert (await m.command("prompt", text=text))["ok"] is True
        await m.until(lambda: m.texts("error").count(self.NOT_SIGNED_IN) == 3 and m.status == "ready")
        await self._at_the_code_field(m)
        await m.command("sign_in", action="submit", value="good")
        await m.until(
            lambda: "You said: three" in m.texts("agent") and m.status == "ready"
        )

        assert m.texts("agent") == ["You said: two", "You said: three"]

    async def test_a_finished_turn_withdraws_an_offer_nobody_took(self, open_chat):
        m = await open_chat(**self._claude())
        await m.command("prompt", text="/login")
        await m.until(lambda: _sign_in(m) is not None)

        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))

        assert _sign_in(m) is None

    async def test_a_finished_turn_keeps_a_running_login(self, open_chat):
        m = await open_chat(**self._claude())
        await self._at_the_code_field(m)

        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "You said: hi"))

        assert _sign_in(m) is not None and _sign_in(m)["stage"] == "waiting"

    async def test_a_login_the_agent_reports_withdraws_the_offer(self, open_chat, signed_out):
        m = await open_chat(**self._claude())
        await m.until(lambda: _sign_in(m) is not None)

        # claude-agent-acp pushes the login it found once the user signed in on the PC.
        m.session._on_notification(
            "_auth/status_update", {"authStatus": {"kind": "apiKey", "label": "API key"}}
        )
        await m.until(lambda: _sign_in(m) is None)

        assert m.state["requests"] == []

    async def test_a_restart_after_signing_in_on_the_pc_withdraws_the_offer(
        self, open_chat, signed_out
    ):
        m = await open_chat(**self._codex())
        await m.until(lambda: m.status == "error" and _sign_in(m) is not None)

        signed_out.unlink()
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and _sign_in(m) is None)

        assert m.state["error"] is None

    async def test_a_sign_in_during_a_turn_restarts_the_agent_once_the_turn_ends(
        self, open_chat, signed_out
    ):
        m = await open_chat(**self._claude())
        await m.until(lambda: m.status == "ready")
        await m.command("prompt", text="hello")
        await m.until(lambda: self.NOT_SIGNED_IN in m.texts("error") and m.status == "ready")
        signed_out.unlink()
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running")
        assert (await m.command("prompt", text="next"))["data"]["queued"] is True
        turn_pid = m.session.pid
        early: list[str] = []

        def done() -> bool:
            if self.SIGNED_IN in _notices(m) and m.session.pid == turn_pid:
                early.append(m.status or "")
            return m.status == "ready" and "You said: next" in m.texts("agent")

        m.session._on_signed_in()
        await m.until(done)

        assert early == []
        assert m.session.pid != turn_pid
        # The message refused before the sign-in goes first, then the queue.
        assert m.texts("agent")[-2:] == ["You said: hello", "You said: next"]
        assert _notices(m).count(self.SIGNED_IN) == 1

    async def test_a_sign_in_during_another_apps_turn_restarts_the_agent_once_it_ends(
        self, open_chat
    ):
        m = await open_chat(argv=fake_agent_argv("codex"))
        await m.command("prompt", text="external")
        await m.until(
            lambda: m.status == "running" and "Message sent from another app on your PC" in _notices(m)
        )
        turn_pid = m.session.pid
        early: list[str] = []

        def done() -> bool:
            if self.SIGNED_IN in _notices(m) and m.session.pid == turn_pid:
                early.append(m.status or "")
            return m.status == "ready" and self.SIGNED_IN in _notices(m)

        m.session._on_signed_in()
        await m.until(done)

        assert early == []
        assert m.session.pid != turn_pid
        assert _notices(m).count(self.SIGNED_IN) == 1

    async def test_a_sign_in_during_a_restart_starts_the_agent_again_once_it_is_ready(
        self, open_chat, signed_out
    ):
        m = await open_chat(**self._codex())
        await m.until(lambda: m.status == "error" and _sign_in(m) is not None)
        signed_out.unlink()
        failed_pid = m.session.pid
        pids: set[int] = set()

        def done() -> bool:
            if m.session.pid is not None and m.session.pid != failed_pid:
                pids.add(m.session.pid)
            return m.status == "ready" and self.SIGNED_IN in _notices(m)

        await m.session.handle_command(orjson.dumps({"id": "restart", "op": "restart"}))
        m.session._on_signed_in()
        await m.until(done)

        assert m.results["restart"]["ok"] is True
        # The restart the user asked for, then the one for the new login.
        assert len(pids) == 2
        assert _notices(m).count(self.SIGNED_IN) == 1
        assert m.state["error"] is None

    async def test_a_turn_that_ends_after_a_sign_in_still_alerts_it_finished(self, open_chat):
        m = await open_chat(**self._claude())
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running")
        turn_pid = m.session.pid

        m.session._on_signed_in()
        await m.until(
            lambda: m.status == "ready" and self.SIGNED_IN in _notices(m)
            and m.session.pid != turn_pid
        )

        assert "turn_finished" in m.attention
        assert "turn_failed" not in m.attention

    async def test_a_turn_that_fails_after_a_sign_in_still_alerts_it_failed(self, open_chat):
        m = await open_chat(**self._claude())
        await m.until(lambda: m.status == "ready")
        turn_pid = m.session.pid
        await m.command("prompt", text="please fail")

        m.session._on_signed_in()
        await m.until(
            lambda: m.status == "ready" and self.SIGNED_IN in _notices(m)
            and m.session.pid != turn_pid
        )

        assert m.texts("error") == ["The model request failed (fake error)"]
        assert "turn_failed" in m.attention
        assert "turn_finished" not in m.attention

    async def test_a_message_sent_while_the_sign_in_restart_closes_the_agent_waits_for_it(
        self, open_chat
    ):
        m = await open_chat(**self._claude())
        await m.until(lambda: m.status == "ready")
        old_pid = m.session.pid

        m.session._on_signed_in()
        # The restart has begun and now waits for the old agent to close.
        await asyncio.sleep(0)
        sent = await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))

        assert sent["data"]["queued"] is True
        assert m.session.pid != old_pid
        assert m.texts("user") == ["hello"]
        assert m.texts("error") == []


# Every prompt streams "Working" and is answered (``end_turn``) only once the
# file named by argv[1] exists. Advertises steering and answers it as
# claude-agent-acp does with no prompt of its own in flight (``promptRequired``).
HELD_TURN_AGENT = r"""
import json, os, sys, time
release = sys.argv[1]
options = dict(arg.split("=", 1) for arg in sys.argv[2:])
after_answer = options.get("after_answer")
rest_of_reply = options.get("rest_of_reply")
log = open(options["log"], "a", encoding="utf-8") if "log" in options else None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def chunk(text, message_id="held-1"):
    send({"method": "session/update", "params": {"sessionId": "held", "update": {
        "sessionUpdate": "agent_message_chunk", "messageId": message_id,
        "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if log is not None:
        log.write(method + "\n")
        log.flush()
    if method == "initialize":
        result = {"protocolVersion": 1, "_meta": {"steering": {"supported": True}}, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "held"}
    elif method == "_session/steering":
        result = {"outcome": "promptRequired"}
    elif method == "session/prompt":
        if rest_of_reply:
            chunk(rest_of_reply, "own-reply")
        chunk("Working")
        while not os.path.exists(release):
            time.sleep(0.02)
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        if after_answer:
            chunk(after_answer)
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _held_turn_agent(release, **options: Any) -> list[str]:
    return [
        sys.executable,
        "-c",
        HELD_TURN_AGENT,
        str(release),
        *(f"{name}={value}" for name, value in options.items()),
    ]


class _GateWindow:
    def __init__(self, callback: Callable[[], None]) -> None:
        self.callback = callback
        self.done = False

    def cancel(self) -> None:
        self.done = True


class GateWindows:
    """The quiet windows the sessions' attention gates arm with
    ``loop.call_later``. One elapses only on ``elapse()``; every other timer
    of the loop runs as usual."""

    def __init__(self, call_later: Callable[..., Any]) -> None:
        self._call_later = call_later
        self._windows: list[_GateWindow] = []

    def call_later(self, delay: float, callback: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if not isinstance(getattr(callback, "__self__", None), AttentionGate):
            return self._call_later(delay, callback, *args, **kwargs)
        window = _GateWindow(callback)
        self._windows.append(window)
        return window

    @property
    def pending(self) -> int:
        return sum(1 for window in self._windows if not window.done)

    def elapse(self) -> int:
        """Run every armed window; return how many were still armed."""
        due = [window for window in self._windows if not window.done]
        for window in due:
            window.done = True
            window.callback()
        return len(due)


@pytest.fixture
async def gate_windows(monkeypatch) -> GateWindows:
    loop = asyncio.get_running_loop()
    windows = GateWindows(loop.call_later)
    monkeypatch.setattr(loop, "call_later", windows.call_later)
    return windows


HOOK_PORT = 9100
# What the CLI submits by itself when background work reports back.
TASK_NOTIFICATION = "<task-notification>\n"


def _background(task_type: str, status: str = "running") -> dict[str, Any]:
    return {"background_tasks": [{"id": "t1", "type": task_type, "status": status}]}


def _status_patch(m: TimelineMirror, status: str) -> dict[str, Any]:
    """The last state patch that set ``status``: what a client got with it."""
    patches = [
        ev["patch"]
        for frame in m.frames
        if frame["t"] == "events"
        for ev in frame["events"]
        if ev["type"] == "state" and ev["patch"].get("status") == status
    ]
    return patches[-1]


class TestClaudeHooks:
    """A Claude chat with a hook port reads Claude Code's hooks, which the
    ``/internal/hook`` router hands to ``on_claude_hook``. The prompt answer
    still ends a turn on the chat screen; the hooks decide when the session
    reads idle and alerts, and they show a turn the agent starts by itself."""

    async def _turn(
        self, m: TimelineMirror, release: Path, *hooks: tuple[HookKind, dict[str, Any]]
    ) -> None:
        """One turn the user sends; ``hooks`` arrive before the prompt is answered."""
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        for kind, payload in hooks:
            m.session.on_claude_hook(kind, payload)
        release.touch()
        await m.until(lambda: m.status == "ready")

    async def _agent_starts_a_turn(self, m: TimelineMirror, prompt_id: str = "p1") -> None:
        m.session.on_claude_hook(
            HookKind.PROMPT_SUBMIT, {"prompt_id": prompt_id, "prompt": TASK_NOTIFICATION}
        )
        await m.until(lambda: m.status == "running")

    @pytest.mark.parametrize(
        ("load_session_id", "port"),
        [(None, HOOK_PORT), ("conv-9", HOOK_PORT), (None, None)],
        ids=["new", "load", "no-hook-port"],
    )
    async def test_hook_settings_go_to_the_agent_with_the_session(
        self, open_chat, tmp_path, load_session_id, port
    ):
        """The URLs carry the Mobaide session id (the router finds the
        session by it), not the agent's conversation id."""
        log = tmp_path / "agent.log"

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=False),
            hook_port=port,
        )

        assert m.status == "ready"
        expected = None
        if port is not None:
            settings = chat_hook_settings(m.session.session_id, port)
            expected = {"claudeCode": {"options": {"settings": settings}}}
        assert _setup_params(log).get("_meta") == expected

    @pytest.mark.parametrize("port", [HOOK_PORT, None], ids=["hook-port", "no-hook-port"])
    async def test_sdk_options_go_to_the_agent_with_the_hook_settings(
        self, open_chat, tmp_path, port
    ):
        log = tmp_path / "agent.log"

        m = await open_chat(
            argv=_params_agent(log, advertises_dirs=False),
            hook_port=port,
            claude_sdk_options={"debug": True},
        )

        assert m.status == "ready"
        expected: dict[str, Any] = {"debug": True}
        if port is not None:
            expected["settings"] = chat_hook_settings(m.session.session_id, port)
        assert _setup_params(log)["_meta"] == {"claudeCode": {"options": expected}}

    @pytest.mark.parametrize(
        ("load_session_id", "port"),
        [(None, HOOK_PORT), ("conv-9", HOOK_PORT), (None, None)],
        ids=["new", "load", "no-hook-port"],
    )
    async def test_code_mode_settings_go_to_the_agent_beside_fail_open_hooks(
        self, open_chat, tmp_path, load_session_id, port
    ):
        """Claude Code reads the Code Mode switch only from the launch's own
        settings: the hooks must not replace it, for a new and for a loaded
        session, and in Code Mode they must not refuse a tool call."""
        log = tmp_path / "agent.log"
        code_mode = {"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}}

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=False),
            hook_port=port,
            claude_sdk_options={"settings": code_mode},
            hooks_fail_open=True,
        )

        assert m.status == "ready"
        expected = dict(code_mode)
        if port is not None:
            expected.update(chat_hook_settings(m.session.session_id, port, fail_open=True))
        assert _setup_params(log)["_meta"] == {"claudeCode": {"options": {"settings": expected}}}

    @pytest.mark.parametrize("toggle_env", [None, {"OTHER": "x"}], ids=["no-toggle", "toggle"])
    @pytest.mark.parametrize("port", [HOOK_PORT, None], ids=["hooks", "no-hooks"])
    @pytest.mark.parametrize("load_session_id", [None, "conv-9"], ids=["new", "load"])
    async def test_load_settings_go_only_with_a_loaded_session(
        self, open_chat, tmp_path, load_session_id, port, toggle_env
    ):
        """A stored session keeps the mode it started in only when every
        load sends Code Mode; a new conversation follows the toggle alone.
        The load's ``env`` merges into the toggle's, and the hooks stay."""
        log = tmp_path / "agent.log"
        load_env = {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}
        sdk_options = {"settings": {"env": dict(toggle_env)}} if toggle_env else {}

        m = await open_chat(
            load_session_id=load_session_id,
            argv=_params_agent(log, advertises_dirs=False),
            hook_port=port,
            claude_sdk_options=sdk_options,
            load_settings={"env": load_env},
            hooks_fail_open=True,
        )

        assert m.status == "ready"
        env = {**(toggle_env or {}), **(load_env if load_session_id else {})}
        settings: dict[str, Any] = {"env": env} if env else {}
        if port is not None:
            settings.update(chat_hook_settings(m.session.session_id, port, fail_open=True))
        expected = {"claudeCode": {"options": {"settings": settings}}} if settings else None
        assert _setup_params(log).get("_meta") == expected
        # The plan is not changed: a restart builds the same settings again.
        assert sdk_options == ({"settings": {"env": toggle_env}} if toggle_env else {})

    @pytest.mark.parametrize("toggle", [False, True], ids=["toggle-off", "toggle-on"])
    @pytest.mark.parametrize("turn", [False, True], ids=["before-first-turn", "after-a-turn"])
    async def test_a_restart_keeps_code_mode_only_for_a_conversation_with_turns(
        self, open_chat, tmp_path, turn, toggle
    ):
        """A restart before the first turn loads a conversation with no
        stored history: it gets the toggle's settings as a new one would, not
        the load's. After a turn it is a stored session and keeps its mode."""
        log = tmp_path / "agent.log"
        code_mode = {"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}}

        m = await open_chat(
            argv=_params_agent(log, advertises_dirs=False),
            claude_sdk_options={"settings": code_mode} if toggle else {},
            load_settings=code_mode,
            hooks_fail_open=True,
        )
        assert m.status == "ready"
        if turn:
            await m.command("prompt", text="hi")
            await m.until(_turn_done(m, "done"))
        await m.command("prompt", text="crash")
        await m.until(lambda: m.status == "error")
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready" and len(_setups(log)) == 2)

        [(first, _), (method, params)] = _setups(log)
        assert (first, method) == ("session/new", "session/load")
        assert params["sessionId"] == "params-1"
        expected = (
            {"claudeCode": {"options": {"settings": code_mode}}} if toggle or turn else None
        )
        assert params.get("_meta") == expected

    @pytest.mark.parametrize(
        ("left_behind", "activity"), [("workflow", "working"), ("shell", "waiting")]
    )
    async def test_work_a_turn_leaves_behind_holds_ready_back(
        self, open_chat, gate_windows, tmp_path, left_behind, activity
    ):
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)

        await self._turn(
            m,
            release,
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"}),
            (HookKind.STOP, {"prompt_id": "p1", **_background(left_behind)}),
        )

        info = m.session.to_info()
        assert info.activity == activity
        assert info.attention is None
        assert gate_windows.pending == 0

    @pytest.mark.parametrize(
        ("left_behind", "background"), [("workflow", "working"), ("shell", "waiting")]
    )
    async def test_the_chat_shows_the_work_a_turn_leaves_behind_until_the_next_turn(
        self, open_chat, gate_windows, tmp_path, left_behind, background
    ):
        """The turn's end and the work it left come in one patch, so the chat
        never shows "Ready" in between. The work does not hold the next
        message back. A turn that leaves nothing shows "Ready" at once, while
        the session row still reads ``working`` for the quiet window."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)
        await self._turn(
            m,
            release,
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"}),
            (HookKind.STOP, {"prompt_id": "p1", **_background(left_behind)}),
        )

        assert _status_patch(m, "ready")["background"] == background

        release.unlink()
        sent = await m.command("prompt", text="more")
        await m.until(lambda: m.status == "running")

        assert sent["data"] == {"queued": False, "queue_id": None}
        assert m.state["background"] is None

        m.session.on_claude_hook(HookKind.PROMPT_SUBMIT, {"prompt_id": "p2", "prompt": "more"})
        m.session.on_claude_hook(
            HookKind.STOP, {"prompt_id": "p2", **_background(left_behind, "completed")}
        )
        release.touch()
        await m.until(lambda: m.status == "ready")

        assert m.session.to_info().activity == "working"
        assert m.state["background"] is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.state["background"] is None

    async def test_a_turn_the_agent_starts_by_itself_shows_its_work_with_its_end(
        self, open_chat, gate_windows
    ):
        """That end is sent at once, and the work it left must come with it."""
        m = await open_chat(argv=MINI_AGENT_ARGV, hook_port=HOOK_PORT)
        await self._agent_starts_a_turn(m)
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1", **_background("subagent")})
        await m.until(lambda: m.status == "ready")

        assert _status_patch(m, "ready")["background"] == "working"

        # The sub-agent reports back in a turn the agent starts by itself.
        await self._agent_starts_a_turn(m, "p2")

        assert m.state["background"] is None

    @pytest.mark.parametrize("stop_hook", [True, False], ids=["stop-hook", "stop-hook-lost"])
    async def test_a_finished_turn_alerts_after_the_quiet_window(
        self, open_chat, gate_windows, tmp_path, stop_hook
    ):
        """The window absorbs a task notification that is already on its way.
        A turn whose ``Stop`` hook was lost ends the same way."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)
        hooks = [(HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"})]
        if stop_hook:
            hooks.append((HookKind.STOP, {"prompt_id": "p1", "background_tasks": []}))

        await self._turn(m, release, *hooks)

        info = m.session.to_info()
        assert (info.activity, info.attention) == ("working", None)
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.session.to_info().activity == "idle"

    async def test_a_stop_hook_waits_for_the_prompt_answer(
        self, open_chat, gate_windows, tmp_path
    ):
        """The answer can come long after the ``Stop`` hook. Until it does the
        chat shows the turn as running, so "turn finished" would be wrong."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        m.session.on_claude_hook(HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"})
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1", "background_tasks": []})

        gate_windows.elapse()

        info = m.session.to_info()
        assert (info.activity, info.attention) == ("working", None)
        assert m.status == "running"

        release.touch()
        await m.until(lambda: m.status == "ready")
        assert m.session.to_info().attention is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.attention == ["turn_finished"]

    async def _next_turn_begins_before_the_answer(
        self, m: TimelineMirror, release: Path
    ) -> None:
        """A task notification that already waited starts the agent's next
        turn before the prompt of the turn before is answered."""
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        m.session.on_claude_hook(HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"})
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1", "background_tasks": []})
        m.session.on_claude_hook(
            HookKind.PROMPT_SUBMIT, {"prompt_id": "p2", "prompt": TASK_NOTIFICATION}
        )
        release.touch()
        # The agent sends this text after the answer.
        await m.until(lambda: any("Next turn" in text for text in m.texts("agent")))

    @pytest.mark.parametrize("ended_by", ["stop-hook", "the-user"])
    async def test_a_turn_that_begins_before_the_answer_takes_the_chat_over(
        self, open_chat, gate_windows, tmp_path, ended_by
    ):
        """The ``Stop`` of the answered prompt ends nothing any more: the
        chat stays running, as the agent's own turn, until that turn ends."""
        release = tmp_path / "release"
        m = await open_chat(
            argv=_held_turn_agent(release, after_answer="Next turn"), hook_port=HOOK_PORT
        )

        await self._next_turn_begins_before_the_answer(m, release)

        info = m.session.to_info()
        assert m.session.timeline.state["status"] == "running"
        assert (info.activity, info.attention) == ("working", None)
        assert gate_windows.pending == 0

        if ended_by == "the-user":
            cancelled = await m.command("cancel")
            await m.until(lambda: m.status == "ready" and m.state["cancelling"] is False)

            assert cancelled["data"] == {"cancelled": True}
            info = m.session.to_info()
            assert (info.activity, info.attention) == ("idle", None)
            assert gate_windows.pending == 0
        else:
            m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p2", "background_tasks": []})
            await m.until(lambda: m.status == "ready")

            assert m.session.to_info().attention is None
            assert gate_windows.elapse() == 1
            await m.until(lambda: "turn_finished" in m.attention)
            assert m.session.to_info().activity == "idle"
            assert m.attention == ["turn_finished"]

    @pytest.mark.parametrize(
        ("first_stop", "next_prompt", "last_stop"),
        [
            (_background("subagent"), "<agent-message from=", _background("subagent", "completed")),
            ({"background_tasks": []}, "also check the README", {"background_tasks": []}),
        ],
        ids=["sub-agent-hands-back", "send-now-during-a-reply"],
    )
    async def test_a_second_cycle_inside_one_prompt_ends_the_turn_once(
        self, open_chat, gate_windows, tmp_path, first_stop, next_prompt, last_stop
    ):
        """The prompt is held open across a sub-agent's hand-back, and across
        a Send now that Claude Code reads after its reply: the second ``Stop``
        is the one that counts, and the prompt answer ends the turn as usual."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)

        await self._turn(
            m,
            release,
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"}),
            (HookKind.STOP, {"prompt_id": "p1", **first_stop}),
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p2", "prompt": next_prompt}),
            (HookKind.STOP, {"prompt_id": "p2", **last_stop}),
        )

        assert m.session.to_info().attention is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.session.to_info().activity == "idle"
        assert m.attention == ["turn_finished"]

    async def test_a_hand_back_that_fails_before_the_answer_leaves_no_running_turn(
        self, open_chat, gate_windows, tmp_path
    ):
        """The hand-back cycle hit an API error, so no ``Stop`` follows its
        ``UserPromptSubmit``. The prompt answer must still end the turn: a
        chat that waits for that ``Stop`` would hold every new message."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)

        await self._turn(
            m,
            release,
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"}),
            (HookKind.STOP, {"prompt_id": "p1", **_background("subagent")}),
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p2", "prompt": "<agent-message from="}),
            (HookKind.STOP_FAILURE, {"prompt_id": "p2"}),
        )

        assert m.state["turn_started_at"] is None
        assert m.session.to_info().attention is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.session.to_info().activity == "idle"
        assert m.attention == ["turn_finished"]

        sent = await m.command("prompt", text="next")
        await m.until(lambda: m.status == "ready" and m.texts("agent").count("Working") == 2)

        assert sent["data"] == {"queued": False, "queue_id": None}
        assert m.texts("user") == ["work", "next"]

    async def test_work_left_behind_survives_a_queued_turn_with_no_hooks(
        self, open_chat, gate_windows, tmp_path
    ):
        """No alert comes between two prompts, but the workflow the first one
        left behind still runs when the second one, a local command, ends."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)
        await m.command("prompt", text="work")
        await m.until(lambda: "Working" in m.texts("agent"))
        queued = await m.command("prompt", text="second")
        assert queued["data"]["queued"] is True
        m.session.on_claude_hook(HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"})
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1", **_background("workflow")})

        release.touch()
        await m.until(
            lambda: m.status == "ready" and m.texts("agent").count("Working") == 2
        )

        assert m.texts("user") == ["work", "second"]
        info = m.session.to_info()
        assert (info.activity, info.attention) == ("working", None)
        assert gate_windows.pending == 0
        assert "turn_finished" not in m.attention

    async def test_a_turn_with_no_hooks_keeps_the_work_left_behind(
        self, open_chat, gate_windows
    ):
        """A local slash command runs no hook. It says nothing about the
        workflow the turn before left behind, so that one still runs."""
        m = await open_chat(argv=MINI_AGENT_ARGV, hook_port=HOOK_PORT)
        await self._agent_starts_a_turn(m)
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1", **_background("workflow")})
        await m.until(lambda: m.status == "ready")

        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "echo hello"))

        info = m.session.to_info()
        assert (info.activity, info.attention) == ("working", None)
        assert gate_windows.pending == 0

    async def test_a_hook_after_the_agent_process_exited_changes_nothing(
        self, open_chat, gate_windows
    ):
        """A hook that was on its way when the process died must not show a
        running turn in a chat that waits for Restart."""
        m = await open_chat(hook_port=HOOK_PORT)
        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")

        m.session.on_claude_hook(
            HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": TASK_NOTIFICATION}
        )
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1"})
        refused = await m.command("prompt", text="hello?")

        assert refused["error"] == "The agent is not running. Use Restart to start it again."
        assert m.status == "error"
        info = m.session.to_info()
        assert (info.activity, info.attention) == (None, "ended")
        assert gate_windows.pending == 0

    async def test_the_next_prompt_ends_the_quiet_window_of_the_turn_before(
        self, open_chat, gate_windows, tmp_path
    ):
        """The user answers inside the window, and the ``UserPromptSubmit``
        hook of the new prompt is not there yet (or was lost): the turn before
        must not say "turn finished" while this one runs."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)
        await self._turn(
            m,
            release,
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"}),
            (HookKind.STOP, {"prompt_id": "p1", "background_tasks": []}),
        )
        assert gate_windows.pending == 1

        release.unlink()
        await m.command("prompt", text="work")
        await m.until(lambda: m.status == "running")
        gate_windows.elapse()

        info = m.session.to_info()
        assert (info.activity, info.attention) == ("working", None)

        # The new turn still alerts at its own end, once.
        release.touch()
        await m.until(lambda: m.status == "ready")
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.attention == ["turn_finished"]

    async def test_a_cli_that_sends_no_hooks_alerts_when_the_prompt_is_answered(
        self, open_chat, gate_windows
    ):
        m = await open_chat(hook_port=HOOK_PORT)

        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))

        info = m.session.to_info()
        assert (info.activity, info.attention) == ("idle", "turn_finished")
        assert gate_windows.pending == 0

    async def test_a_turn_the_agent_starts_by_itself_runs_and_alerts_at_its_end(
        self, open_chat, gate_windows, tmp_path
    ):
        """The reported bug: the turn left a workflow behind, the chat said
        Ready at once, and nothing told the user when the work really ended."""
        release = tmp_path / "release"
        m = await open_chat(argv=_held_turn_agent(release), hook_port=HOOK_PORT)
        await self._turn(
            m,
            release,
            (HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": "work"}),
            (HookKind.STOP, {"prompt_id": "p1", **_background("workflow")}),
        )

        await self._agent_starts_a_turn(m, "p2")

        assert m.state["turn_started_at"] is not None
        assert _notices(m) == []
        assert m.session.to_info().activity == "working"

        m.session.on_claude_hook(
            HookKind.STOP, {"prompt_id": "p2", **_background("workflow", "completed")}
        )
        await m.until(lambda: m.status == "ready")

        assert m.state["turn_started_at"] is None
        assert m.session.to_info().attention is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.session.to_info().activity == "idle"
        assert m.attention == ["turn_finished"]

        # The agent wakes once more: the alert of the turn before is void.
        await self._agent_starts_a_turn(m, "p3")

        assert m.session.to_info().attention is None

    @pytest.mark.parametrize("end", [HookKind.STOP, HookKind.STOP_FAILURE], ids=["stop", "failure"])
    async def test_a_message_sent_during_the_agents_own_turn_waits_for_its_end(
        self, open_chat, gate_windows, end
    ):
        """After a failure too: the message that starts now reports its own end."""
        m = await open_chat(argv=MINI_AGENT_ARGV, hook_port=HOOK_PORT)
        await self._agent_starts_a_turn(m)
        queued = await m.command("prompt", text="hello")
        assert queued["data"]["queued"] is True
        assert m.texts("user") == []

        m.session.on_claude_hook(end, {"prompt_id": "p1"})
        await m.until(_turn_done(m, "echo hello"))

        assert m.texts("user") == ["hello"]
        assert m.state["queue"] == []
        assert m.session.to_info().attention is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert "turn_failed" not in m.attention

    async def test_send_now_during_the_agents_own_turn_sends_the_message_as_a_prompt(
        self, open_chat, gate_windows, tmp_path
    ):
        """The adapter steers only a turn it got as a prompt, so
        ``_session/steering`` would do nothing here. A prompt sent now joins
        the turn the agent runs, and this session's turn takes it over."""
        release = tmp_path / "release"
        log = tmp_path / "agent.log"
        m = await open_chat(
            argv=_held_turn_agent(release, log=log, rest_of_reply="tests passed."), hook_port=HOOK_PORT
        )
        assert m.state["steering"] is True
        await self._agent_starts_a_turn(m)
        first_half = {**_AGENT_TEXT, "messageId": "own-reply", "content": {"type": "text", "text": "The "}}
        m.session._on_notification("session/update", {"sessionId": "held", "update": first_half})
        queued = await m.command("prompt", text="also check the README")
        assert queued["data"]["queued"] is True

        steered = await m.command("steer", queue_id=queued["data"]["queue_id"])
        await m.until(lambda: "Working" in m.texts("agent"))

        assert steered["data"] == {"steered": True}
        assert m.state["queue"] == []
        # The reply that was streaming ends above the message.
        assert [i["text"] for i in m.items.values() if i["type"] in ("user", "agent")] == [
            "The tests passed.", "also check the README", "Working",
        ]
        assert m.status == "running"
        sent = [x for x in _methods(log) if x in ("session/prompt", "_session/steering")]
        assert sent == ["session/prompt"]

        m.session.on_claude_hook(
            HookKind.PROMPT_SUBMIT, {"prompt_id": "p2", "prompt": "also check the README"}
        )
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p2", "background_tasks": []})
        release.touch()
        await m.until(lambda: m.status == "ready")

        assert m.session.to_info().attention is None
        assert gate_windows.elapse() == 1
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.session.to_info().activity == "idle"
        assert m.attention == ["turn_finished"]

    async def test_a_failed_turn_of_the_agents_own_alerts_turn_failed(
        self, open_chat, gate_windows
    ):
        m = await open_chat(argv=MINI_AGENT_ARGV, hook_port=HOOK_PORT)
        await self._agent_starts_a_turn(m)

        m.session.on_claude_hook(HookKind.STOP_FAILURE, {"prompt_id": "p1"})
        await m.until(lambda: m.status == "ready")

        info = m.session.to_info()
        assert (info.activity, info.attention) == ("idle", "turn_failed")
        assert gate_windows.pending == 0

    @pytest.mark.parametrize("own_turn", [True, False], ids=["sent-by-the-user", "started-by-the-agent"])
    async def test_a_stopped_turn_reads_idle_and_a_late_tool_call_does_not_revive_it(
        self, open_chat, gate_windows, tmp_path, own_turn
    ):
        """An interrupt fires no ``Stop`` hook, and no prompt answer ends a
        turn the agent started: the user's Stop has to end both."""
        log = tmp_path / "agent.log"
        m = await open_chat(argv=_logging_agent(log), hook_port=HOOK_PORT)
        if own_turn:
            await m.command("prompt", text="work")
            await m.until(lambda: "Working" in m.texts("agent"))
        await self._agent_starts_a_turn(m)
        m.session.on_claude_hook(HookKind.TOOL, {"prompt_id": "p1"})

        cancelled = await m.command("cancel")
        await m.until(lambda: m.status == "ready" and m.state["cancelling"] is False)
        # A tool call that was on its way when the turn was stopped.
        m.session.on_claude_hook(HookKind.TOOL, {"prompt_id": "p1"})

        assert cancelled["data"] == {"cancelled": True}
        info = m.session.to_info()
        assert (info.activity, info.attention) == ("idle", None)
        assert gate_windows.pending == 0
        await m.session.stop()
        assert "session/cancel" in _methods(log)

    async def test_a_restart_forgets_what_the_old_agent_process_reported(
        self, open_chat, gate_windows
    ):
        m = await open_chat(hook_port=HOOK_PORT)
        await self._agent_starts_a_turn(m)
        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1", **_background("workflow")})
        await m.until(lambda: m.status == "ready")
        assert m.session.to_info().activity == "working"

        await m.command("prompt", text="crash now")
        await m.until(lambda: m.status == "error")
        assert (await m.command("restart"))["ok"] is True
        await m.until(lambda: m.status == "ready")

        assert m.session.to_info().activity == "idle"
        # The new process has sent no hook yet, so the prompt answer alerts.
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))
        assert m.session.to_info().attention == "turn_finished"
        assert gate_windows.pending == 0


# Answers ``work`` at once. Then, as a finished background task would, it
# wakes when the file argv[1] + ".wake" appears: a tool call that runs until
# argv[1] + ".done" appears, then a closing message.
WAKING_AGENT = r"""
import json, os, sys, time
base = sys.argv[1]

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(body):
    send({"method": "session/update", "params": {"sessionId": "woken", "update": body}})

def wait_for(path):
    while not os.path.exists(path):
        time.sleep(0.02)

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "woken"}})
    elif method == "session/prompt":
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Started"}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        wait_for(base + ".wake")
        update({"sessionUpdate": "tool_call", "toolCallId": "w1", "title": "Check",
                "kind": "execute", "status": "in_progress"})
        wait_for(base + ".done")
        update({"sessionUpdate": "tool_call_update", "toolCallId": "w1", "status": "completed"})
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Done"}})
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
"""


# WAKING_AGENT with Copilot's session events. On argv[1] + ".wake" it sends
# ``assistant.turn_start`` only when argv[2] is "signalled", then a message;
# on argv[1] + ".done" it sends ``session.idle``.
COPILOT_WAKING_AGENT = r"""
import json, os, sys, time
base, flavor = sys.argv[1], sys.argv[2]

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(body):
    send({"method": "session/update", "params": {"sessionId": "woken", "update": body}})

def event(kind):
    send({"method": "github.com/copilot/sessionEvent",
          "params": {"sessionId": "woken", "type": kind, "data": {}}})

def wait_for(path):
    while not os.path.exists(path):
        time.sleep(0.02)

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "woken"}})
    elif method == "session/prompt":
        event("assistant.turn_start")
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Started"}})
        event("assistant.idle")
        event("session.idle")
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        wait_for(base + ".wake")
        if flavor == "signalled":
            event("assistant.turn_start")
        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Woke"}})
        wait_for(base + ".done")
        event("assistant.idle")
        event("session.idle")
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
"""


class WakeWindows(GateWindows):
    """The quiet windows that end a turn the agent woke for by itself. One
    elapses only on ``elapse()``; every other timer runs as usual."""

    def call_later(self, delay: float, callback: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        if getattr(callback, "__func__", None) is not ChatSession._on_wake_quiet:
            return self._call_later(delay, callback, *args, **kwargs)
        window = _GateWindow(callback)
        self._windows.append(window)
        return window


@pytest.fixture
async def wake_windows(monkeypatch) -> WakeWindows:
    loop = asyncio.get_running_loop()
    windows = WakeWindows(loop.call_later)
    monkeypatch.setattr(loop, "call_later", windows.call_later)
    # The fake agent's work ends this long after the answer; no grace after
    # the answer, so the test need not wait it out.
    monkeypatch.setenv("MOBAIDE_FAKE_ACP_WAKE_DELAY", "0.3")
    monkeypatch.setattr(session_mod, "WAKE_GRACE_SECONDS", 0.0)
    return windows


def _says(m: TimelineMirror, text: str) -> bool:
    return any(text in said for said in m.texts("agent"))


class TestWakeAfterTurn:
    """OpenCode, Copilot and Antigravity run no hooks, but finished
    background work wakes them after the prompt's answer. The chat shows that
    work and alerts at its real end, not at the answer."""

    async def _woken(self, m: TimelineMirror, prompt: str, answer: str) -> None:
        """The answer of ``prompt``, then the turn the agent wakes for."""
        await m.command("prompt", text=prompt)
        await m.until(lambda: m.status == "ready" and _says(m, answer))
        await m.until(lambda: m.status == "running")

    async def test_a_turn_the_agent_wakes_for_runs_until_its_quiet_window_and_alerts(
        self, open_chat, wake_windows
    ):
        m = await open_chat(argv=fake_agent_argv("antigravity"), wakes_after_turn=True)
        await self._woken(m, "background", "I started the tests in the background.")

        assert m.state["turn_started_at"] is not None
        assert m.session.to_info().attention is None
        await m.until(lambda: _says(m, "The background tests passed."))
        assert m.status == "running"

        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")

        assert m.session.to_info().attention == "turn_finished"
        # One alert at the answer (no work was known then), one at the real end.
        await m.until(lambda: m.attention.count("turn_finished") == 2)

    async def test_an_agent_that_does_not_wake_after_a_turn_shows_no_turn_of_its_own(
        self, open_chat, wake_windows
    ):
        """Every other agent keeps the behaviour it had."""
        m = await open_chat(argv=fake_agent_argv("antigravity"))
        await m.command("prompt", text="background")
        await m.until(lambda: m.status == "ready" and _says(m, "The background tests passed."))

        assert m.state["turn_started_at"] is None
        assert wake_windows.pending == 0
        statuses = [
            ev["patch"]["status"]
            for frame in m.frames
            if frame["t"] == "events"
            for ev in frame["events"]
            if ev["type"] == "state" and "status" in ev["patch"]
        ]
        # Only the prompt the user sent ran.
        assert statuses.count("running") == 1

    async def test_a_tool_still_running_keeps_the_woken_turn_open(
        self, open_chat, wake_windows, tmp_path
    ):
        base = tmp_path / "agent"
        m = await open_chat(argv=[sys.executable, "-c", WAKING_AGENT, str(base)], wakes_after_turn=True)
        await m.command("prompt", text="work")
        await m.until(lambda: m.status == "ready" and _says(m, "Started"))
        (tmp_path / "agent.wake").touch()
        await m.until(lambda: m.status == "running" and "w1" in m.items)

        assert wake_windows.elapse() == 1

        assert m.status == "running"
        assert wake_windows.pending == 1
        (tmp_path / "agent.done").touch()
        await m.until(lambda: _says(m, "Done") and m.items["w1"]["status"] == "completed")
        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")
        assert m.session.to_info().attention == "turn_finished"

    async def test_stop_ends_a_woken_turn_with_no_alert(self, open_chat, wake_windows, tmp_path):
        base = tmp_path / "agent"
        m = await open_chat(argv=[sys.executable, "-c", WAKING_AGENT, str(base)], wakes_after_turn=True)
        await m.command("prompt", text="work")
        await m.until(lambda: m.status == "ready" and _says(m, "Started"))
        (tmp_path / "agent.wake").touch()
        await m.until(lambda: m.status == "running" and "w1" in m.items)

        cancelled = await m.command("cancel")
        await m.until(lambda: m.status == "ready")

        assert cancelled["data"] == {"cancelled": True}
        assert m.items["w1"]["status"] == "cancelled"
        assert m.session.to_info().attention is None
        assert wake_windows.pending == 0

    async def test_opencode_subagents_show_as_background_work_and_hold_the_alert(
        self, open_chat, wake_windows
    ):
        m = await open_chat(
            argv=fake_agent_argv("opencode"),
            wakes_after_turn=True,
            client_meta=OPENCODE_CLIENT_META,
        )
        await m.command("prompt", text="background")
        await m.until(
            lambda: m.status == "ready" and _says(m, "I started a subagent to explore the code.")
        )

        assert m.state["background"] == "working"
        info = m.session.to_info()
        assert (info.activity, info.attention) == ("working", None)
        child_tools = [t for t in m.of_type("tool") if t["id"].startswith("ses_child")]
        assert [t["title"] for t in child_tools] == ["Explore: Read app.py"]
        assert not _says(m, "child text")

        # The subagent ends and the parent wakes to report its result.
        await m.until(lambda: m.status == "running")
        await m.until(lambda: _says(m, "The subagent finished: the code looks fine."))
        assert m.state["background"] is None
        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")

        assert m.session.to_info().attention == "turn_finished"
        await m.until(lambda: "turn_finished" in m.attention)
        assert m.attention.count("turn_finished") == 1

    async def test_a_copilot_turn_that_waits_on_its_async_shell_reads_background_task(
        self, open_chat, wake_windows
    ):
        m = await open_chat(
            argv=fake_agent_argv("copilot"),
            wakes_after_turn=True,
            client_meta=COPILOT_CLIENT_META,
        )
        await m.command("prompt", text="background")
        await m.until(lambda: m.state.get("background") == "waiting")

        assert m.status == "running"
        assert m.session.to_info().activity == "waiting"

        await m.until(lambda: m.status == "ready" and _says(m, "The background tests passed."))
        assert m.state["background"] is None
        assert m.session.to_info().attention == "turn_finished"
        assert wake_windows.pending == 0

    async def test_copilot_session_idle_ends_a_woken_turn_with_no_quiet_window(
        self, open_chat, wake_windows
    ):
        m = await open_chat(
            argv=fake_agent_argv("copilot"),
            wakes_after_turn=True,
            client_meta=COPILOT_CLIENT_META,
        )
        await self._woken(m, "detached", "I started the tests in the background.")

        await m.until(lambda: m.status == "ready" and _says(m, "The background tests passed."))

        assert m.session.to_info().attention == "turn_finished"
        assert wake_windows.pending == 0
        await m.until(lambda: m.attention.count("turn_finished") == 2)

    async def test_a_woken_turn_whose_tool_runs_on_ends_after_the_silent_limit(
        self, open_chat, wake_windows, tmp_path, monkeypatch
    ):
        """A dev server or a watcher never completes: the turn must not hold
        the chat for good."""
        monkeypatch.setattr(session_mod, "WAKE_MAX_SILENT_SECONDS", 0.0)
        base = tmp_path / "agent"
        m = await open_chat(argv=[sys.executable, "-c", WAKING_AGENT, str(base)], wakes_after_turn=True)
        await m.command("prompt", text="work")
        await m.until(lambda: m.status == "ready" and _says(m, "Started"))
        (tmp_path / "agent.wake").touch()
        await m.until(lambda: m.status == "running" and "w1" in m.items)

        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")

        assert m.items["w1"]["status"] == "in_progress"
        assert m.session.to_info().attention == "turn_finished"
        assert wake_windows.pending == 0

    @pytest.mark.parametrize("flavor", ["signalled", "unsignalled"])
    async def test_a_copilot_woken_turn_ends_at_session_idle_only_when_turn_start_opened_it(
        self, open_chat, wake_windows, tmp_path, flavor
    ):
        """With ``assistant.turn_start`` the model may think quietly past the
        quiet window, as ``session.idle`` ends the turn. Without it the
        quiet window ends the turn."""
        base = tmp_path / "agent"
        m = await open_chat(
            argv=[sys.executable, "-c", COPILOT_WAKING_AGENT, str(base), flavor],
            wakes_after_turn=True,
            client_meta=COPILOT_CLIENT_META,
        )
        await m.command("prompt", text="work")
        await m.until(lambda: m.status == "ready" and _says(m, "Started"))
        (tmp_path / "agent.wake").touch()
        await m.until(lambda: m.status == "running" and _says(m, "Woke"))

        assert wake_windows.elapse() == 1

        if flavor == "signalled":
            assert m.status == "running"
            assert m.session.to_info().attention is None
            assert wake_windows.pending == 1
            (tmp_path / "agent.done").touch()
        await m.until(lambda: m.status == "ready")
        assert m.session.to_info().attention == "turn_finished"
        assert wake_windows.pending == 0



# A Claude-like agent whose subagent outlives the turn's cancel: it asks
# permission (request 900) and waits. Cancelling the parent ends the prompt
# only; cancelling the subagent reports idle. The answer to 900 goes to the
# file named by argv[1]. argv[2] ``request-only``: no update names the tool call
# before the request.
SUBAGENT_OUTLIVES_CANCEL_AGENT = r"""
import json, sys
SID, CHILD = "parent", "parent-agent-1"
prompt = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(sid, body):
    send({"method": "session/update", "params": {"sessionId": sid, "update": body}})

def subagent(state):
    update(SID, {"sessionUpdate": "subagent_update", "sessionId": CHILD, "title": "Run the tests",
                 "capabilities": {"cancel": {}}, "state": state})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        if msg.get("id") == 900:
            with open(sys.argv[1], "w", encoding="utf-8") as answer:
                json.dump(msg.get("result"), answer)
        continue
    if method == "session/cancel":
        if msg["params"]["sessionId"] == SID and prompt is not None:
            send({"id": prompt, "result": {"stopReason": "cancelled"}})
            prompt = None
        elif msg["params"]["sessionId"] == CHILD:
            subagent({"state": "idle", "stopReason": "cancelled"})
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": SID}
    elif method == "session/prompt":
        prompt = msg["id"]
        subagent({"state": "running"})
        if sys.argv[2] != "request-only":
            update(CHILD, {"sessionUpdate": "tool_call", "toolCallId": "run", "title": "pytest -q",
                           "kind": "execute", "status": "pending"})
        subagent({"state": "requires_action"})
        send({"id": 900, "method": "session/request_permission", "params": {
            "sessionId": CHILD,
            "toolCall": {"toolCallId": "run", "title": "pytest -q", "kind": "execute"},
            "options": [{"optionId": "allow", "name": "Allow once", "kind": "allow_once"}]}})
        continue
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


class TestSubagents:
    """ACP subagent sessions (``clientCapabilities.subagents``), against the
    fake agent's ``subagent`` scenario: each child is a ``subagent`` item
    with its task, checklist and answer; its tool calls are tool items of its
    own (``<child id>:<tool call id>``). The Claude and Codex flavors send
    the stable form, Cursor the draft form."""

    FOREGROUND = "Find the login code"
    BACKGROUND = "Run the tests"
    ANSWER = "The login handler checks the user in login.py, line 12."

    @staticmethod
    def _card(m: TimelineMirror, title: str) -> dict[str, Any]:
        (card,) = [item for item in m.of_type("subagent") if item["title"] == title]
        return card

    @staticmethod
    def _tools_of(m: TimelineMirror, card: dict[str, Any]) -> list[dict[str, Any]]:
        prefix = f"{card['subagent_id']}:"
        return [item for item in m.of_type("tool") if item["id"].startswith(prefix)]

    @staticmethod
    async def _run(m: TimelineMirror, answer: str = "The tests run in the background.") -> None:
        await m.command("prompt", text="subagent")
        await m.until(lambda: m.status == "ready" and _says(m, answer))

    async def test_a_subagent_is_a_card_with_its_task_checklist_tool_calls_and_answer(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY", "30")
        m = await open_chat(subagents=True)

        await self._run(m)

        done = self._card(m, self.FOREGROUND)
        assert done["id"] == f"sa:{done['subagent_id']}"
        assert done["parent_subagent_id"] is None
        assert (done["description"], done["task"]) == (
            "Explore",
            "Find where the login handler checks the user.",
        )
        assert (done["state"], done["stop_reason"], done["can_cancel"]) == ("idle", "end_turn", False)
        assert done["result"] == self.ANSWER
        assert [(e["content"], e["status"]) for e in done["plan"]] == [
            ("Find the handler", "completed"),
            ("Check the user test", "completed"),
        ]
        (read,) = self._tools_of(m, done)
        assert (read["subagent_id"], read["title"], read["status"]) == (
            done["subagent_id"],
            "Find the login code: Read login.py",
            "completed",
        )
        # The child's checklist and its own text stay on its card.
        assert not m.state.get("plan")
        assert not _says(m, "line 12")

        running = self._card(m, self.BACKGROUND)
        assert (running["state"], running["can_cancel"]) == ("running", True)
        assert running["task"] == "Run the test suite and report failures."
        (run,) = self._tools_of(m, running)
        assert (run["title"], run["status"]) == ("Run the tests: pytest -q", "in_progress")

    async def test_the_chat_s_stop_spares_a_running_subagent_and_its_own_stop_ends_it(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY", "30")
        m = await open_chat(subagents=True)
        await self._run(m)
        card = self._card(m, self.BACKGROUND)
        (run,) = self._tools_of(m, card)

        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and _says(m, "Working"))
        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        assert m.of_type("turn_end")[0]["stop_reason"] == "cancelled"
        assert m.items[run["id"]]["status"] == "in_progress"
        assert self._card(m, self.BACKGROUND)["state"] == "running"

        ok = await m.command("cancel_subagent", subagent_id=card["subagent_id"])

        assert ok["ok"] is True
        await m.until(lambda: self._card(m, self.BACKGROUND)["state"] == "idle")
        stopped = self._card(m, self.BACKGROUND)
        assert (stopped["stop_reason"], stopped["can_cancel"]) == ("cancelled", False)
        await m.until(lambda: m.items[run["id"]]["status"] == "cancelled")
        assert self._card(m, self.FOREGROUND)["state"] == "idle"
        again = await m.command("cancel_subagent", subagent_id=card["subagent_id"])
        assert again["error"] == "This subagent cannot be stopped"
        unknown = await m.command("cancel_subagent", subagent_id="no-such-agent")
        assert unknown["error"] == "Unknown subagent"

    async def test_a_foreground_subagent_the_chat_s_stop_ends_takes_its_request_with_it(
        self, open_chat
    ):
        m = await open_chat(subagents=True)
        await m.command("prompt", text="subagent permission")
        await m.until(lambda: bool(m.state.get("requests")))
        (request,) = m.state["requests"]
        await m.until(lambda: self._card(m, self.FOREGROUND)["state"] == "requires_action")
        card = self._card(m, self.FOREGROUND)

        tool = m.items[request["tool_call_id"]]
        assert request["tool_call_id"].startswith(f"{card['subagent_id']}:")
        assert (tool["subagent_id"], tool["title"]) == (
            card["subagent_id"],
            "Find the login code: rm -rf build/",
        )

        await m.command("cancel")

        await m.until(lambda: m.state["requests"] == [])
        late = await m.command("respond", request_id=request["id"], option_id="allow")
        assert late["ok"] is False
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))
        await m.until(lambda: self._card(m, self.FOREGROUND)["state"] == "idle")
        ended = self._card(m, self.FOREGROUND)
        assert (ended["stop_reason"], ended["result"]) == ("cancelled", None)
        read = next(t for t in self._tools_of(m, ended) if t["title"].endswith("Read login.py"))
        await m.until(lambda: m.items[read["id"]]["status"] == "cancelled")
        assert m.state["requests"] == []

    async def test_a_request_from_a_session_never_announced_is_refused(self, open_chat):
        m = await open_chat(argv=CLIENT_REQUEST_AGENT_ARGV, subagents=True)
        call = {
            "method": "session/request_permission",
            "params": {
                "sessionId": "someone-else",
                "toolCall": {"toolCallId": "t1", "title": "rm -rf build/", "kind": "execute"},
                "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}],
            },
        }

        await m.command("prompt", text=orjson.dumps(call).decode())
        await m.until(lambda: m.status == "ready" and bool(m.texts("agent")))

        assert orjson.loads(m.texts("agent")[-1]) == {"error": -32602}
        assert not _asked(m.frames)
        assert "t1" not in m.items

    async def test_codex_subagents_answer_with_their_last_message_and_keep_the_chat_working(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY", "30")
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_CODEX_LAST_MESSAGE", "1")
        m = await open_chat(argv=fake_agent_argv("codex"), subagents=True)

        await self._run(m)

        assert self._card(m, self.FOREGROUND)["result"] == self.ANSWER
        card = self._card(m, self.BACKGROUND)
        assert card["can_cancel"] is True
        await m.until(lambda: m.state.get("background") == "working")
        assert m.session.to_info().activity == "working"

        ok = await m.command("cancel_subagent", subagent_id=card["subagent_id"])

        assert ok["ok"] is True
        await m.until(lambda: m.state.get("background") is None)
        assert self._card(m, self.BACKGROUND)["state"] == "idle"
        assert m.session.to_info().activity == "idle"

    async def test_codex_messages_keep_the_task_through_a_follow_up_and_answer_with_the_final_reply(
        self, open_chat, monkeypatch
    ):
        """codex-acp sends the delegation, a follow-up and the child's
        progress and final replies as ``session_message``, plus a link with
        no content."""
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY", "30")
        m = await open_chat(argv=fake_agent_argv("codex"), subagents=True)

        await self._run(m)

        card = self._card(m, self.FOREGROUND)
        assert card["task"] == "Find where the login handler checks the user."
        assert card["result"] == self.ANSWER
        assert [(e["content"], e["status"]) for e in card["plan"]] == [
            ("Find the handler", "completed"),
            ("Check the user test", "completed"),
        ]
        # The follow-up never cleared the checklist or replaced the task.
        sent = _sent_items(m, card["id"])
        first_plan = next(i for i, item in enumerate(sent) if item["plan"])
        assert all(item["plan"] for item in sent[first_plan:])
        assert {item["task"] for item in sent if item["task"]} == {card["task"]}
        assert not _says(m, "Also check the logout handler.")

    async def test_cursor_s_draft_subagent_is_a_card_tied_to_the_tool_call_that_launched_it(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY", "0.2")
        m = await open_chat(argv=fake_agent_argv("cursor"), kind=SessionKind.CURSOR, subagents=True)

        await self._run(m, answer="The subagent finished: all 12 tests passed.")

        (card,) = m.of_type("subagent")
        assert (card["title"], card["task"]) == ("shell", "Run the test suite and report failures.")
        assert (card["state"], card["stop_reason"], card["can_cancel"]) == ("idle", "end_turn", False)
        # Cursor sends the answer only as the launching tool call's output.
        await m.until(lambda: self._card(m, "shell")["result"] == "All 12 tests passed.")
        (run,) = self._tools_of(m, card)
        assert (run["subagent_id"], run["status"]) == (card["subagent_id"], "completed")
        (launch,) = [
            item
            for item in m.of_type("tool")
            if item.get("subagent_id") == card["subagent_id"] and item is not run
        ]
        assert not launch["id"].startswith(f"{card['subagent_id']}:")
        assert launch["status"] == "completed"

    async def test_a_replayed_subagent_keeps_its_tool_calls_and_cannot_be_stopped(self, open_chat):
        m = await open_chat(load_session_id="external-1111", subagents=True)
        await m.until(lambda: m.state.get("title") == "Earlier session")

        (card,) = m.of_type("subagent")
        child = "external-1111-replay-agent"
        assert card["subagent_id"] == child
        assert (card["state"], card["can_cancel"], card["task"]) == (
            "idle",
            False,
            "Find the login handler.",
        )
        assert m.items[f"{child}:replay-read"]["subagent_id"] == child
        assert "replay-read" not in m.items

    async def test_a_replayed_codex_subagent_is_a_finished_card_with_its_last_message_as_the_answer(
        self, open_chat
    ):
        """The replay codex-acp 2.16.1 sent for a thread of Codex CLI 0.159.1:
        the task's messages have no content, and no answer goes to the parent."""
        child = "stored-1:subagent:01a2"
        task, received = f"d1:to:{child}", "amsg_01a2"
        between = {"senderSessionId": "stored-1", "recipientSessionId": child}
        replayed = [
            {"sessionUpdate": "session_info_update", "title": "Stored chat"},
            {"sessionUpdate": "subagent_update", "sessionId": child, "capabilities": {}, "title": "Worker"},
            {"sessionUpdate": "session_message", "messageId": task, **between},
            (child, {"sessionUpdate": "session_info_update", "title": None}),
            (child, {"sessionUpdate": "session_message", "messageId": received, "senderMessageId": task, **between}),
            {"sessionUpdate": "session_message", "messageId": task, "recipientMessageId": received},
            (child, {"sessionUpdate": "agent_message_chunk", "messageId": "msg_2", "content": {"type": "text", "text": self.ANSWER}}),
            {"sessionUpdate": "subagent_update", "sessionId": child, "state": {"state": "idle", "stopReason": "end_turn"}},
            {"sessionUpdate": "agent_message_chunk", "messageId": "msg_1", "content": {"type": "text", "text": "Done."}},
        ]

        m = await open_chat(argv=_replay_agent(replayed), load_session_id="stored-1", subagents=True)

        assert m.status == "ready"
        card = self._card(m, "Worker")
        assert (card["state"], card["stop_reason"], card["can_cancel"]) == ("idle", "end_turn", False)
        assert (card["task"], card["result"]) == (None, self.ANSWER)
        assert m.texts("agent") == ["Done."]
        assert m.state["title"] == "Stored chat"

    @pytest.mark.parametrize("reported", ["reported", "request-only"])
    async def test_the_chat_s_stop_keeps_a_waiting_subagent_s_request_until_it_reports_idle(
        self, open_chat, tmp_path, reported
    ):
        answer = tmp_path / "answer.json"
        m = await open_chat(
            argv=[sys.executable, "-c", SUBAGENT_OUTLIVES_CANCEL_AGENT, str(answer), reported],
            subagents=True,
        )
        await m.command("prompt", text="work")
        await m.until(lambda: bool(m.state.get("requests")))
        (request,) = m.state["requests"]

        await m.command("cancel")
        await m.until(lambda: m.status == "ready" and bool(m.of_type("turn_end")))

        assert [r["id"] for r in m.state["requests"]] == [request["id"]]
        assert self._card(m, "Run the tests")["state"] == "requires_action"
        assert m.items[request["tool_call_id"]]["status"] == "pending"
        assert not answer.exists()

        ok = await m.command("cancel_subagent", subagent_id="parent-agent-1")

        assert ok["ok"] is True
        await m.until(lambda: self._card(m, "Run the tests")["state"] == "idle")
        assert self._card(m, "Run the tests")["stop_reason"] == "cancelled"
        assert m.state["requests"] == []
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10
        while not answer.exists() or not answer.read_text(encoding="utf-8"):
            assert loop.time() < deadline
            await asyncio.sleep(0.02)
        assert orjson.loads(answer.read_text(encoding="utf-8")) == {"outcome": {"outcome": "cancelled"}}

    async def test_after_a_load_a_subagent_the_agent_reports_running_runs_and_the_rest_are_unknown(
        self, open_chat
    ):
        def subagent(child: str, title: str) -> dict[str, Any]:
            return {
                "sessionUpdate": "subagent_update",
                "sessionId": child,
                "title": title,
                "capabilities": {"cancel": {}},
                "state": {"state": "running"},
            }

        replayed = [subagent("live", "Run the tests"), subagent("left", "Explore")]
        current = [
            subagent("live", "Run the tests"),
            {"sessionUpdate": "session_info_update", "title": "Loaded"},
        ]
        m = await open_chat(
            argv=_replay_agent(replayed, current), load_session_id="stored-1", subagents=True
        )
        await m.until(lambda: m.state.get("title") == "Loaded" and len(m.of_type("subagent")) == 2)

        live, left = self._card(m, "Run the tests"), self._card(m, "Explore")
        assert (live["state"], live["can_cancel"]) == ("running", True)
        assert (left["state"], left["can_cancel"]) == ("unknown", False)

    async def test_the_agent_s_exit_leaves_no_subagent_running(self, open_chat, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_SUBAGENT_DELAY", "30")
        m = await open_chat(subagents=True)
        await self._run(m)
        card = self._card(m, self.BACKGROUND)

        await m.command("prompt", text="crash")
        await m.until(lambda: m.status == "error")
        await m.until(lambda: self._card(m, self.BACKGROUND)["state"] == "unknown")

        assert self._card(m, self.BACKGROUND)["can_cancel"] is False
        gone = await m.command("cancel_subagent", subagent_id=card["subagent_id"])
        assert gone["error"] == "Unknown subagent"


_SUGGESTED = "Run the tests and fix what breaks"


def _suggestion_update(*texts: str) -> dict[str, Any]:
    return {
        "sessionUpdate": "prompt_suggestions_update",
        "suggestions": [{"prompt": [{"type": "text", "text": text}]} for text in texts],
    }


def _suggestion_patches(m: TimelineMirror) -> list[Any]:
    """Each ``prompt_suggestions`` value the session sent, in order."""
    return [
        ev["patch"]["prompt_suggestions"]
        for f in m.frames
        if f["t"] == "events"
        for ev in f["events"]
        if ev["type"] == "state" and "prompt_suggestions" in ev["patch"]
    ]


class TestPromptSuggestions:
    """Claude Code's predicted next prompt (``prompt_suggestions_update``) as
    the ``prompt_suggestions`` state key: shown after a turn, withdrawn when
    the user moves on."""

    async def test_a_suggestion_after_a_turn_stays_until_the_next_prompt_is_dispatched(self, open_chat):
        m = await open_chat()
        assert m.state["prompt_suggestions"] == []

        await m.command("prompt", text="suggest something")
        await m.until(lambda: m.state.get("prompt_suggestions") == [{"text": _SUGGESTED}])

        assert m.status == "ready"
        assert not any(_SUGGESTED in (item.get("text") or "") for item in m.items.values())
        seen = len(m.frames)

        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))

        assert m.state["prompt_suggestions"] == []
        running = next(
            ev["patch"]
            for f in m.frames[seen:]
            if f["t"] == "events"
            for ev in f["events"]
            if ev["type"] == "state" and ev["patch"].get("status") == "running"
        )
        assert running["prompt_suggestions"] == []

    @pytest.mark.parametrize("op", ["new_conversation", "clear"])
    async def test_a_new_conversation_clears_the_suggestion(self, open_chat, op):
        m = await open_chat()
        await m.command("prompt", text="suggest something")
        await m.until(lambda: m.state.get("prompt_suggestions") == [{"text": _SUGGESTED}])

        if op == "clear":
            assert (await m.command("prompt", text="/clear"))["ok"] is True
        else:
            assert (await m.command("new_conversation"))["ok"] is True
        await m.until(lambda: m.status == "ready" and m.state.get("prompt_suggestions") == [])

        assert _suggestion_patches(m)[-1] == []

    async def test_a_steer_clears_the_suggestion(self, open_chat):
        m = await open_chat()
        await m.command("prompt", text="slow")
        await m.until(lambda: m.status == "running" and bool(m.of_type("agent")))
        _agent_sends_to(m, _suggestion_update("Also check the docs"))
        await m.until(lambda: m.state.get("prompt_suggestions") == [{"text": "Also check the docs"}])
        queued = await m.command("prompt", text="also check the README")

        await m.command("steer", queue_id=queued["data"]["queue_id"])

        await m.until(lambda: m.state["queue"] == [] and m.state.get("prompt_suggestions") == [])
        await m.command("cancel")
        await m.until(lambda: m.status == "ready")

    async def test_a_malformed_update_is_ignored_and_an_empty_one_withdraws(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)
        items_before = dict(m.items)

        seen = len(_suggestion_patches(m))

        _agent_sends(m, _suggestion_update("Commit it"))
        await m.until(lambda: m.state.get("prompt_suggestions") == [{"text": "Commit it"}])
        _agent_sends(m, {"sessionUpdate": "prompt_suggestions_update", "suggestions": "Push it"})
        _agent_sends(m, {"sessionUpdate": "prompt_suggestions_update"})
        _agent_sends(m, _suggestion_update("  "))
        await m.until(lambda: m.state.get("prompt_suggestions") == [])

        assert _suggestion_patches(m)[seen:] == [[{"text": "Commit it"}], []]
        assert m.items == items_before
        assert m.status == "ready"
        assert m.session.to_info().attention is None

    async def test_an_agent_exit_clears_the_suggestion_and_a_late_one_is_ignored(self, open_chat):
        m = await open_chat(argv=MINI_AGENT_ARGV)
        _agent_sends(m, _suggestion_update("Commit it"))
        await m.until(lambda: m.state.get("prompt_suggestions") == [{"text": "Commit it"}])

        psutil.Process(m.session.pid).kill()
        await m.until(lambda: m.status == "error")

        assert m.state["prompt_suggestions"] == []
        _agent_sends(m, _suggestion_update("Push it"))
        await m.session.handle_command(b'{"op": "sync"}')
        await m.until(lambda: m.frames[-1]["t"] == "snapshot")
        assert m.state["prompt_suggestions"] == []


def _agent_sends_to(m: TimelineMirror, update: dict[str, Any]) -> None:
    """Apply one ``session/update`` as if the agent of the chat's session sent it."""
    m.session._on_notification(
        "session/update", {"sessionId": m.state["acp_session_id"], "update": update}
    )


# Logs each ``session/prompt`` and ``_session/steering`` request as one JSON
# line ``{"method", "params"}`` to argv[1]. Advertises steering and takes a
# steering request at once. The prompt ``hold`` streams "Working" and is
# answered only by ``session/cancel``; any other prompt is echoed.
MENTIONS_AGENT = r"""
import json, sys
log = open(sys.argv[1], "a", encoding="utf-8")
pending = None

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def chunk(text):
    send({"method": "session/update", "params": {"sessionId": "mentions", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method is None:
        continue
    params = msg.get("params") or {}
    if method in ("session/prompt", "_session/steering"):
        log.write(json.dumps({"method": method, "params": params}) + "\n")
        log.flush()
    if method == "session/cancel":
        if pending is not None:
            send({"id": pending, "result": {"stopReason": "cancelled"}})
            pending = None
        continue
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {"protocolVersion": 1, "_meta": {"steering": {"supported": True}}, "agentCapabilities": {}}
    elif method == "session/new":
        result = {"sessionId": "mentions"}
    elif method == "session/prompt":
        text = " ".join(b.get("text", "") for b in params["prompt"] if b.get("type") == "text")
        if text == "hold":
            chunk("Working")
            pending = msg["id"]
            continue
        chunk("echo " + text)
        result = {"stopReason": "end_turn"}
    elif method == "_session/steering":
        result = {"outcome": "injected"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


def _mentions_agent(log) -> list[str]:
    return [sys.executable, "-c", MENTIONS_AGENT, str(log)]


def _links(params: dict[str, Any]) -> list[dict[str, Any]]:
    return [block for block in params["prompt"] if block["type"] == "resource_link"]


def _file_chips(item: dict[str, Any]) -> list[str]:
    return [a["name"] for a in item["attachments"] if a["kind"] == "file"]


class TestMentions:
    """Files a prompt names with ``@``: checked against the session folder,
    sent to the agent as ``resource_link`` blocks next to the text, and shown
    as file chips on the user's message, live and after a replay."""

    @pytest.fixture
    def tree(self, tmp_path) -> Path:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "config.json").write_text("{}")
        (tmp_path / "docs").mkdir()
        return tmp_path

    async def test_mentions_reach_the_agent_as_resource_links_and_show_as_file_chips(
        self, open_chat, tree
    ):
        log = tree / "agent.log"
        m = await open_chat(argv=_mentions_agent(log))
        text = "Explain @src/config.json and @docs/"

        await m.command("prompt", text=text, mentions=["src/config.json", "docs/"])
        await m.until(_turn_done(m, f"echo {text}"))

        assert _params_of(log, "session/prompt")[0]["prompt"] == [
            {"type": "text", "text": text},
            {
                "type": "resource_link",
                "uri": (tree / "src" / "config.json").as_uri(),
                "name": "config.json",
                "title": "src/config.json",
                "mimeType": "application/json",
            },
            # A folder's URI ends with "/", so a replay can tell it apart.
            {"type": "resource_link", "uri": (tree / "docs").as_uri() + "/", "name": "docs", "title": "docs"},
        ]
        user = m.of_type("user")[0]
        assert user["text"] == text
        assert user["attachments"] == [
            {"kind": "file", "name": "src/config.json"},
            {"kind": "file", "name": "docs/"},
        ]

    async def test_mentions_outside_the_folder_or_missing_are_dropped(
        self, open_chat, tree, tmp_path_factory
    ):
        outside = tmp_path_factory.mktemp("outside")
        (outside / "secret.txt").write_text("x")
        if sys.platform != "win32":
            (tree / "escape").symlink_to(outside)
        log = tree / "agent.log"
        m = await open_chat(argv=_mentions_agent(log))
        refused = [
            "/etc/hosts",
            str(outside / "secret.txt"),
            "../outside/secret.txt",
            "src/../../secret.txt",
            "./src/config.json",
            "escape/secret.txt",
            "missing.txt",
            "C:/Windows/win.ini",
            "\\\\server\\share\\x",
            "src/a\x00b",
            "a" * (session_mod.MENTION_PATH_MAX + 1),
            "",
            42,
        ]
        # The same file three ways: sent once.
        same = ["src/config.json", "src\\config.json", "src/config.json/"]
        # Only the first MENTIONS_MAX entries of a prompt are looked at.
        batches = [[*refused[:7], "src/config.json"], [*refused[7:], *same]]

        for n, batch in enumerate(batches):
            await m.command("prompt", text=f"look {n}", mentions=batch)
            await m.until(_turn_done(m, f"echo look {n}"))

        assert [[link["title"] for link in _links(p)] for p in _params_of(log, "session/prompt")] == [
            ["src/config.json"],
            ["src/config.json"],
        ]
        assert [_file_chips(u) for u in m.of_type("user")] == [["src/config.json"]] * 2

    @pytest.mark.skipif(sys.platform == "win32", reason="a backslash is a separator on Windows")
    async def test_a_backslash_in_a_posix_file_name_is_kept(self, open_chat, tmp_path):
        # The listing offers "back\slash.txt" as is; reading it as a folder
        # dropped the mention.
        (tmp_path / "back\\slash.txt").write_text("x")
        log = tmp_path / "agent.log"
        m = await open_chat(argv=_mentions_agent(log))

        await m.command("prompt", text="look", mentions=["back\\slash.txt"])
        await m.until(_turn_done(m, "echo look"))

        assert [link["title"] for link in _links(_params_of(log, "session/prompt")[0])] == [
            "back\\slash.txt"
        ]

    async def test_only_the_first_ten_mentions_are_looked_at(self, open_chat, tmp_path):
        names = [f"f{n:02}.txt" for n in range(session_mod.MENTIONS_MAX + 2)]
        for name in names:
            (tmp_path / name).write_text("x")
        log = tmp_path / "agent.log"
        m = await open_chat(argv=_mentions_agent(log))

        # A dropped entry still uses up one of the ten: no later one takes its place.
        await m.command("prompt", text="many", mentions=["missing.txt", *names])
        await m.until(_turn_done(m, "echo many"))

        kept = names[: session_mod.MENTIONS_MAX - 1]
        assert [link["title"] for link in _links(_params_of(log, "session/prompt")[0])] == kept
        assert _file_chips(m.of_type("user")[0]) == kept

    async def test_an_agent_without_prompt_links_gets_the_text_only(self, open_chat, tree):
        log = tree / "agent.log"
        m = await open_chat(argv=_mentions_agent(log), prompt_links=False)

        await m.command("prompt", text="read @src/config.json", mentions=["src/config.json"])
        await m.until(_turn_done(m, "echo read @src/config.json"))

        assert _params_of(log, "session/prompt")[0]["prompt"] == [
            {"type": "text", "text": "read @src/config.json"}
        ]
        assert _file_chips(m.of_type("user")[0]) == ["src/config.json"]

    @pytest.mark.parametrize(
        ("path", "guessed", "sent"),
        [
            ("src/app.ts", "video/mp2t", None),
            ("dist/app.zip", "application/zip", None),
            ("src/app.py", "text/x-python", "text/x-python"),
            ("logo.png", "image/png", "image/png"),
        ],
        ids=["ts-as-video", "archive", "text", "image"],
    )
    def test_a_file_link_names_only_a_type_an_agent_reads(
        self, monkeypatch, tmp_path, path, guessed, sent
    ):
        # The host's table answers guess_type; pinned, so each host maps the same.
        monkeypatch.setattr(session_mod.mimetypes, "guess_type", lambda _p, strict=True: (guessed, None))
        mention = session_mod._Mention(path=path, abs_path=str(tmp_path / path), is_dir=False)

        [link] = session_mod._prompt_blocks("", [], [mention])

        assert link.get("mimeType") == sent

    async def test_queued_messages_keep_their_mentions_through_send_now_and_the_queue(
        self, open_chat, tree
    ):
        log = tree / "agent.log"
        m = await open_chat(argv=_mentions_agent(log))
        await m.command("prompt", text="hold")
        await m.until(lambda: "Working" in m.texts("agent"))
        steered = await m.command("prompt", text="also @docs/", mentions=["docs/"])
        queued = await m.command("prompt", text="then @src/config.json", mentions=["src/config.json"])

        result = await m.command("steer", queue_id=steered["data"]["queue_id"])
        assert result["data"] == {"steered": True}
        await m.command("cancel")
        await m.until(_turn_done(m, "echo then @src/config.json"))

        [steering] = _params_of(log, "_session/steering")
        assert [link["title"] for link in _links(steering)] == ["docs"]
        prompts = _params_of(log, "session/prompt")
        assert [[link["title"] for link in _links(p)] for p in prompts] == [[], ["src/config.json"]]
        assert queued["data"]["queued"] is True
        assert [(u["text"], _file_chips(u)) for u in m.of_type("user")] == [
            ("hold", []),
            ("also @docs/", ["docs/"]),
            ("then @src/config.json", ["src/config.json"]),
        ]

    async def test_replayed_file_links_show_as_file_chips(self, open_chat, tree):
        inside = (tree / "src" / "config.json").as_uri()
        replayed = (
            f"Explain @src/config.json\n\n[@config.json]({inside}) "
            "[@notes.md](file:///elsewhere/notes.md)"
        )
        updates = [
            {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": replayed}},
            _agent_text("Done."),
        ]

        m = await open_chat(load_session_id="stored-1", argv=_replay_agent(updates))
        await m.until(lambda: "Done." in m.texts("agent"))

        user = m.of_type("user")[0]
        assert user["text"] == "Explain @src/config.json"
        # A file under the session folder by its path there; any other by its name.
        assert user["attachments"] == [
            {"kind": "file", "name": "src/config.json"},
            {"kind": "file", "name": "notes.md"},
        ]

    @pytest.mark.parametrize("form", ["block", "claude", "copilot"])
    async def test_a_replay_shows_the_file_chips_the_live_message_showed(
        self, open_chat, tree, form
    ):
        """Each form an agent replays the links it was sent in: as the
        ``resource_link`` blocks (Antigravity, OpenCode), as one
        ``[@name](uri)`` text chunk each (Claude Code, Codex), or as
        ``[Resource link: uri]`` lines after the text (Copilot)."""
        (tree / "src" / "my notes.md").write_text("x")
        log = tree / "agent.log"
        live = await open_chat(argv=_mentions_agent(log))
        text = "Explain @src/config.json, @src/my notes.md and @docs/"
        await live.command(
            "prompt", text=text, mentions=["src/config.json", "src/my notes.md", "docs/"]
        )
        await live.until(_turn_done(live, f"echo {text}"))
        links = _links(_params_of(log, "session/prompt")[0])

        def user_chunk(content: dict[str, Any]) -> dict[str, Any]:
            return {"sessionUpdate": "user_message_chunk", "content": content}

        if form == "block":
            replayed = [user_chunk({"type": "text", "text": text}), *map(user_chunk, links)]
        elif form == "claude":
            replayed = [user_chunk({"type": "text", "text": text})] + [
                user_chunk({"type": "text", "text": f"[@{link['name']}]({link['uri']})"})
                for link in links
            ]
        else:
            lines = "".join(f"\n[Resource link: {link['uri']}]" for link in links)
            replayed = [user_chunk({"type": "text", "text": text + lines})]
        m = await open_chat(
            load_session_id="stored-1", argv=_replay_agent([*replayed, _agent_text("Done.")])
        )
        await m.until(lambda: "Done." in m.texts("agent"))

        user = m.of_type("user")[0]
        assert user["text"] == text
        assert _file_chips(user) == _file_chips(live.of_type("user")[0])
        assert _file_chips(user) == ["src/config.json", "src/my notes.md", "docs/"]



# OpenCode-like agent that waits on model retries, paced by files next to
# argv[1]. The prompt text picks the scenario: ``answer`` (answers while a
# retry shows), ``stale`` (a retry whose time has passed), ``wake`` (works on
# by itself after the answer, waits on a retry, clears it on ".done").
RETRY_AGENT = r"""
import json, os, sys, time
from datetime import datetime, timedelta, timezone
base = sys.argv[1]

def send(message):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
    sys.stdout.flush()

def update(body):
    send({"method": "session/update", "params": {"sessionId": "retry", "update": body}})

def text(value):
    update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}})

def retry(attempt, seconds):
    at = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
    update({"sessionUpdate": "session_info_update", "_meta": {"opencode/retry": None if attempt is None else {
        "attempt": attempt, "nextRetryAt": at, "error": {"message": "Rate limit exceeded", "status": 429}}}})

def wait_for(path):
    while not os.path.exists(path):
        time.sleep(0.02)

for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "retry"}})
    elif method == "session/prompt":
        prompt = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if prompt == "answer":
            retry(1, 600)
            text("Answered")
            send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
            wait_for(base + ".late")
            retry(2, 600)
            update({"sessionUpdate": "session_info_update", "title": "Late"})
        elif prompt == "stale":
            retry(1, -600)
            wait_for(base + ".answer")
            text("Answered")
            send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
        elif prompt == "wake":
            text("Started")
            send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
            wait_for(base + ".wake")
            text("Woke")
            retry(1, 600)
            wait_for(base + ".done")
            retry(None, 0)
            text("Done")
        elif prompt == "wake-retry":
            text("Started")
            send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
            wait_for(base + ".wake")
            retry(1, 600)
            wait_for(base + ".done")
            retry(None, 0)
            text("Done")
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
"""


def _retry_patches(m: TimelineMirror) -> list[dict[str, Any] | None]:
    """Every ``retry`` value the session sent, in order."""
    return [
        ev["patch"]["retry"]
        for frame in m.frames
        if frame["t"] == "events"
        for ev in frame["events"]
        if ev["type"] == "state" and "retry" in ev["patch"]
    ]


class TestModelRetry:
    """OpenCode's wait to retry a failed model call shows as the ``retry``
    state of the running turn, and goes when that turn's wait ends."""

    async def test_opencodes_retries_show_in_order_then_clear_without_the_provider_response(
        self, open_chat, monkeypatch
    ):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_RETRY_DELAY", "0.2")
        m = await open_chat(argv=fake_agent_argv("opencode"))
        assert m.state["retry"] is None

        await m.command("prompt", text="retry")
        await m.until(_turn_done(m, "The model answered after two retries."))

        shown = _retry_patches(m)
        assert [r and (r["attempt"], r["reason"], r["message"]) for r in shown] == [
            (1, "rate_limit", "Rate limit exceeded"),
            (2, "rate_limit", "Rate limit exceeded"),
            None,
        ]
        assert all(r is None or r["retry_at"].endswith("+00:00") for r in shown)
        assert m.state["retry"] is None
        sent = orjson.dumps(m.frames)
        assert b"retryAfterMs" not in sent and b"rate_limit\\\"" not in sent

    async def test_the_answer_ends_the_wait_and_a_retry_after_the_turn_shows_nothing(
        self, open_chat, tmp_path
    ):
        base = tmp_path / "agent"
        m = await open_chat(argv=[sys.executable, "-c", RETRY_AGENT, str(base)])

        await m.command("prompt", text="answer")
        await m.until(_turn_done(m, "Answered"))
        assert m.state["retry"] is None
        (tmp_path / "agent.late").touch()
        await m.until(lambda: m.state.get("title") == "Late")

        assert [r and r["attempt"] for r in _retry_patches(m)] == [1, None]
        assert m.state["retry"] is None

    async def test_stop_clears_the_wait(self, open_chat, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_RETRY_DELAY", "30")
        m = await open_chat(argv=fake_agent_argv("opencode"))
        await m.command("prompt", text="retry")
        await m.until(lambda: m.state.get("retry") is not None)

        await m.command("cancel")
        await m.until(lambda: m.status == "ready")

        assert m.state["retry"] is None

    async def test_a_wait_the_agent_never_clears_goes_after_its_retry_time(
        self, open_chat, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(session_mod, "RETRY_STALE_SECONDS", 0.0)
        base = tmp_path / "agent"
        m = await open_chat(argv=[sys.executable, "-c", RETRY_AGENT, str(base)])

        await m.command("prompt", text="stale")
        await m.until(lambda: len(_retry_patches(m)) == 2)

        assert [r and r["attempt"] for r in _retry_patches(m)] == [1, None]
        assert m.status == "running"
        (tmp_path / "agent.answer").touch()
        await m.until(_turn_done(m, "Answered"))

    async def test_a_retry_wait_keeps_a_turn_the_agent_woke_for_open(
        self, open_chat, wake_windows, tmp_path
    ):
        base = tmp_path / "agent"
        m = await open_chat(
            argv=[sys.executable, "-c", RETRY_AGENT, str(base)],
            wakes_after_turn=True,
            client_meta=OPENCODE_CLIENT_META,
        )
        await m.command("prompt", text="wake")
        await m.until(_turn_done(m, "Started"))
        (tmp_path / "agent.wake").touch()
        await m.until(lambda: m.status == "running" and m.state.get("retry") is not None)

        assert wake_windows.elapse() == 1

        assert m.status == "running"
        assert wake_windows.pending == 1
        (tmp_path / "agent.done").touch()
        await m.until(lambda: _says(m, "Done") and m.state.get("retry") is None)
        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")
        assert m.session.to_info().attention == "turn_finished"

    async def test_a_retry_that_comes_first_after_the_answer_starts_a_turn_of_its_own(
        self, open_chat, wake_windows, tmp_path
    ):
        base = tmp_path / "agent"
        m = await open_chat(
            argv=[sys.executable, "-c", RETRY_AGENT, str(base)],
            wakes_after_turn=True,
            client_meta=OPENCODE_CLIENT_META,
        )
        await m.command("prompt", text="wake-retry")
        await m.until(_turn_done(m, "Started"))
        assert m.state["retry"] is None

        (tmp_path / "agent.wake").touch()
        await m.until(lambda: m.status == "running" and m.state.get("retry") is not None)

        assert m.state["retry"]["attempt"] == 1
        (tmp_path / "agent.done").touch()
        await m.until(lambda: _says(m, "Done") and m.state.get("retry") is None)
        assert wake_windows.elapse() == 1
        await m.until(lambda: m.status == "ready")


# Advertises ``quota`` and pushes no update by itself. The used percent is 10,
# and 10 more after each prompt. The file argv[1], when there, says how
# ``quota/status`` answers: ``error``, ``malformed``, ``silent`` (never), or
# ``race`` (an update of 90 right behind the answer). The prompt ``refuse``
# fails its turn.
QUOTA_AGENT = r"""
import json, os, sys

def send(*messages):
    sys.stdout.write("".join(json.dumps({"jsonrpc": "2.0", **message}) + "\n" for message in messages))
    sys.stdout.flush()

def limits(used):
    return {"pools": [{"poolId": "plan", "meters": [
        {"meterId": "five_hour", "usedPercent": used, "window": "PT5H"}]}]}

turns = 0
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    method, req = msg["method"], msg["id"]
    if method == "initialize":
        send({"id": req, "result": {"protocolVersion": 1, "agentCapabilities": {"quota": {}}}})
    elif method == "session/new":
        send({"id": req, "result": {"sessionId": "quota"}})
    elif method == "session/prompt":
        turns += 1
        text = msg["params"]["prompt"][0]["text"]
        if text == "refuse":
            send({"id": req, "error": {"code": -32603, "message": "Internal error"}})
            continue
        send({"method": "session/update", "params": {"sessionId": "quota", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}}}},
            {"id": req, "result": {"stopReason": "end_turn"}})
    elif method == "quota/status":
        mode = open(sys.argv[1]).read() if os.path.exists(sys.argv[1]) else ""
        answer = {"id": req, "result": limits(10 + 10 * turns)}
        if mode == "error":
            send({"id": req, "error": {"code": -32000, "message": "Authentication required"}})
        elif mode == "malformed":
            send({"id": req, "result": {"pools": "none"}})
        elif mode == "race":
            send(answer, {"method": "quota/status_update", "params": limits(90)})
        elif mode != "silent":
            send(answer)
    else:
        send({"id": req, "error": {"code": -32601, "message": "Method not found"}})
"""


def _quota_agent(mode: Path) -> list[str]:
    return [sys.executable, "-c", QUOTA_AGENT, str(mode)]


def _used(m: TimelineMirror) -> list[int] | None:
    """The used percent of each plan limit the chat shows."""
    usage = m.state.get("plan_usage")
    return None if usage is None else [meter["percent"] for meter in usage["meters"]]


class TestPlanUsage:
    """The limits of the account's plan (``plan_usage``), read beside the
    session from an adapter that advertises ``quota``."""

    async def test_the_limits_show_at_start_and_follow_the_agents_updates_until_they_are_gone(
        self, open_chat
    ):
        m = await open_chat()
        await m.until(lambda: _used(m) == [42, 64, 12])

        await m.command("prompt", text="quota 92 70")
        await m.until(lambda: m.status == "ready" and _used(m) == [92, 70, 12])

        late = TimelineMirror(m.session)
        await m.session.handle_command(b'{"op": "sync"}')
        await late.until(lambda: late.epoch is not None)
        assert late.state["plan_usage"] == m.state["plan_usage"]

        await late.command("prompt", text="quota none")
        await late.until(lambda: late.status == "ready" and _used(late) is None)
        assert "plan_usage" in late.state

    async def test_the_end_of_each_turn_reads_the_limits_again(self, open_chat, tmp_path):
        """Claude Code pushes nothing for a turn that changes no status."""
        m = await open_chat(argv=_quota_agent(tmp_path / "mode"))
        await m.until(lambda: _used(m) == [10])

        await m.command("prompt", text="hi")
        await m.until(lambda: _used(m) == [20])
        # The turn that meets the limit is the one the user wants to see.
        await m.command("prompt", text="refuse")
        await m.until(lambda: _used(m) == [30])

    async def test_a_turn_the_agent_starts_by_itself_reads_the_limits_again(
        self, open_chat, gate_windows, monkeypatch
    ):
        m = await open_chat(hook_port=HOOK_PORT)
        await m.until(lambda: _used(m) == [42, 64, 12])
        sent = _record_requests(monkeypatch)
        m.session.on_claude_hook(
            HookKind.PROMPT_SUBMIT, {"prompt_id": "p1", "prompt": TASK_NOTIFICATION}
        )
        await m.until(lambda: m.status == "running")

        m.session.on_claude_hook(HookKind.STOP, {"prompt_id": "p1"})
        await m.until(lambda: m.status == "ready")
        # A round trip: the request goes out from a task of its own.
        await m.command("sign_in", action="cancel")

        assert [method for method, _ in sent] == ["quota/status"]

    async def test_an_update_right_behind_the_answer_is_not_overwritten_by_it(
        self, open_chat, tmp_path
    ):
        (tmp_path / "mode").write_text("race")
        m = await open_chat(argv=_quota_agent(tmp_path / "mode"))
        await m.until(lambda: _used(m) == [90])

        for text in ("one", "two", "three"):
            await m.command("prompt", text=text)
            await m.until(_turn_done(m, f"echo {text}"))

        assert _used(m) == [90]

    async def test_the_later_of_two_replies_read_together_wins(self, open_chat, tmp_path):
        """The read at start can still run when a short first turn ends, and
        both replies can be read before either waiting task resumes."""
        (tmp_path / "mode").write_text("silent")
        m = await open_chat(argv=_quota_agent(tmp_path / "mode"))
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "echo hi"))
        conn = m.session._conn
        at_start, after_turn = conn._pending

        for req_id, used in ((at_start, 79), (after_turn, 96)):
            meters = [{"usedPercent": used, "window": "PT5H"}]
            conn._dispatch({"id": req_id, "result": {"pools": [{"poolId": "plan", "meters": meters}]}})

        await m.until(lambda: _used(m) == [96])

    async def test_a_chat_never_waits_for_the_limits(self, open_chat, tmp_path, monkeypatch):
        monkeypatch.setattr(session_mod, "QUOTA_STATUS_TIMEOUT", 600.0)
        (tmp_path / "mode").write_text("silent")

        m = await open_chat(argv=_quota_agent(tmp_path / "mode"))
        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "echo hi"))

        assert "plan_usage" not in m.state

    @pytest.mark.parametrize("mode", ["error", "malformed"])
    async def test_a_failed_read_keeps_the_limits_shown(self, open_chat, tmp_path, mode):
        m = await open_chat(argv=_quota_agent(tmp_path / "mode"))
        await m.until(lambda: _used(m) == [10])
        (tmp_path / "mode").write_text(mode)

        await m.command("prompt", text="hi")
        await m.until(_turn_done(m, "echo hi"))
        # The agent answered the read of the first turn before this prompt.
        await m.command("prompt", text="again")
        await m.until(_turn_done(m, "echo again"))

        assert _used(m) == [10]

    async def test_a_new_conversation_keeps_the_limits_until_its_process_reports(
        self, open_chat, tmp_path
    ):
        m = await open_chat(argv=_quota_agent(tmp_path / "mode"))
        await m.command("prompt", text="hi")
        await m.until(lambda: _used(m) == [20])
        old_epoch = m.epoch
        (tmp_path / "mode").write_text("silent")

        assert (await m.command("new_conversation"))["ok"] is True
        await m.until(lambda: m.epoch != old_epoch and m.status == "ready")

        assert m.texts("user") == []
        assert _used(m) == [20]

    async def test_an_adapter_without_the_capability_is_never_asked(self, open_chat, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_NO_QUOTA", "1")
        sent = _record_requests(monkeypatch)
        m = await open_chat()

        m.session._on_notification(
            "quota/status_update",
            {"pools": [{"poolId": "plan", "meters": [{"usedPercent": 91, "window": "PT5H"}]}]},
        )
        await m.command("prompt", text="hello")
        await m.until(_turn_done(m, "You said: hello"))

        assert "quota/status" not in [method for method, _ in sent]
        assert "plan_usage" not in m.state
