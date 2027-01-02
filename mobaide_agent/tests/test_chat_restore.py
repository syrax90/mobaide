"""Open chats come back after a restart of the agent (``mobaide/acp/restore.py``).

``Computer`` runs agent processes one after another on one state folder: each
boot is a new ``SessionManager`` with a new record store, and the chats run the
scripted fake ACP agent (a real subprocess). ``quit`` is a graceful stop,
``crash`` leaves the file as it was the moment before.
"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import orjson
import psutil
import pytest
from httpx import ASGITransport, AsyncClient

from mobaide.acp import agents as agents_mod
from mobaide.acp import restore as rs
from mobaide.acp import session as session_mod
from mobaide.acp.agents import (
    FAKE_SIGNED_OUT_ENV,
    ChatAgentUnavailableError,
    ChatLaunchPlan,
    build_chat_capabilities,
    claude_sign_in_methods,
    fake_agent_argv,
)
from mobaide.acp.restore import ChatRecordStore
from mobaide.acp.session import (
    BACKGROUND_CONTINUE_PROMPT,
    RESTART_CONTINUE_PROMPT,
    RESTARTS_ERROR,
    ChatSession,
)
from mobaide.agent import app as agent_app
from mobaide.agent.app import create_app
from mobaide.agent.config import AgentConfig
from mobaide.core import session_manager
from mobaide.core.attention_gate import HookKind
from mobaide.core.models import SessionConfig, SessionKind, SessionState
from mobaide.core.session_manager import SessionManager
from mobaide.relay.config import RelayConfig
from tests.conftest import skip_if_not_linux

pytestmark = pytest.mark.timeout(60)

PORT = 18123
SECRET = "sk-ant-secret-0123456789"
FLAVORS: dict[str, str | None] = {
    "claude": None, "codex": "codex", "antigravity": "antigravity", "opencode": "opencode",
    "copilot": "copilot", "cursor": "cursor", "junie": "junie", "pi": "pi",
}
# A setting the user changes during the chat, by kind: ``(option id, value)``.
CHANGED: dict[str, tuple[str, str]] = {
    "claude": ("effort", "max"),
    "codex": ("reasoning_effort", "xhigh"),
    "antigravity": ("thought_level", "low"),
    "opencode": ("model", "anthropic/claude-sonnet-5-5"),
    "copilot": ("allow_all", "auto"),
    "cursor": ("model", "composer-2.5"),
    "junie": ("effort", "high"),
    "pi": ("thought_level", "xhigh"),
}

# Takes no ``session/load`` (it stored nothing). The prompt ``hang`` never
# ends; anything else is echoed.
UNSTORED_AGENT = r"""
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
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif method == "session/new":
        result = {"sessionId": "fresh"}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "hang":
            continue
        send({"method": "session/update", "params": {"sessionId": "fresh", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "echo " + text}}}})
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32002, "message": "Session not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""

# Codex's shared app-server: a turn runs in it when the thread is loaded, until
# the file named by argv[1] exists. ``session/cancel`` leaves argv[1].cancelled
# and ends the turn. With argv[2] only its output shows that it runs, as with
# the Codex adapter.
BUSY_HOST_AGENT = r"""
import json, os, sys, threading, time
lock = threading.Lock()

def send(message):
    with lock:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        sys.stdout.flush()

def thread_status(kind):
    send({"method": "session/update", "params": {"sessionId": "shared", "update": {
        "sessionUpdate": "session_info_update", "_meta": {"codex": {"threadStatus": {"type": kind}}}}}})

def say(text):
    send({"method": "session/update", "params": {"sessionId": "shared", "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})

def end_when_released():
    while not os.path.exists(sys.argv[1]):
        time.sleep(0.02)
        if sys.argv[2:]:
            say(".")
    thread_status("idle")

for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "session/cancel":
        for name in (sys.argv[1] + ".cancelled", sys.argv[1]):
            open(name, "w").close()
    if "id" not in msg or "method" not in msg:
        continue
    method = msg["method"]
    if method == "initialize":
        result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif method == "session/load":
        if not os.path.exists(sys.argv[1]):
            if not sys.argv[2:]:
                thread_status("active")
            threading.Thread(target=end_when_released, daemon=True).start()
        result = {}
    elif method == "session/new":
        result = {"sessionId": "shared"}
    elif method == "session/prompt":
        text = " ".join(block.get("text", "") for block in msg["params"]["prompt"])
        if text == "hang":
            continue
        say("echo " + text)
        result = {"stopReason": "end_turn"}
    else:
        send({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
        continue
    send({"id": msg["id"], "result": result})
"""


async def _until(predicate: Callable[[], Any], timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


class _Spec:
    """A chat agent of the computer, played by the fake agent."""

    display_name = "Fake Agent"
    supports_resume = True
    rich_answers = False

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.installed = True
        # What keeps the installed agent from starting, as an old version does.
        self.problem: str | None = None
        self.argv = fake_agent_argv(FLAVORS[kind])
        self.plan_fields: dict[str, Any] = {}
        self.launches: list[tuple[str, Any]] = []

    def available(self) -> bool:
        return self.installed

    def check_ready(self) -> None:
        if self.problem is not None:
            raise ChatAgentUnavailableError(self.kind, self.problem)

    async def prepare(self, target: Any, options: Any) -> ChatLaunchPlan:
        cwd = getattr(target, "path", None) or target.cwd
        self.launches.append((cwd, options))
        return ChatLaunchPlan(
            argv=list(self.argv),
            env={**os.environ, "ANTHROPIC_API_KEY": SECRET},
            cwd=cwd,
            initial_prompt=getattr(options, "initial_prompt", None),
            check_start=self.check_ready,
            **self.plan_fields,
        )


class Computer:
    def __init__(self, tmp_path: Path) -> None:
        self.state = tmp_path / "state"
        self.folder = tmp_path / "project"
        self.folder.mkdir()
        self.file = self.state / rs.RECORDS_DIR / f"{PORT}.json"
        self.specs = {kind: _Spec(kind) for kind in FLAVORS}
        self.max_sessions = 10
        self.continues = False
        self.manager: SessionManager | None = None

    async def boot(self, *, start_agents: bool = True) -> SessionManager:
        self.store = ChatRecordStore(self.state, port=PORT, agent_version="1.0.0")
        self.manager = SessionManager(
            max_sessions=self.max_sessions,
            chat_agents=self.specs,
            chat_records=self.store,
            continue_interrupted=lambda: self.continues,
        )
        await self.manager.restore_chats()
        if start_agents:
            self.manager.start_restored_chats()
        return self.manager

    async def open(
        self, session_id: str = "chat-1", kind: str = "claude", *, ready: bool = True, **fields: Any
    ) -> ChatSession:
        assert self.manager is not None
        options_type, _ = rs._OPTIONS[kind]
        fields = {
            "cwd": str(self.folder), "restorable": True, f"{kind}_options": options_type(), **fields,
        }
        chat = await self.manager.create_session(
            SessionConfig(
                session_id=session_id, command=[], kind=SessionKind(kind), ui="chat", **fields
            )
        )
        if ready:
            await _until(lambda: _state(chat)["status"] == "ready")
        return chat

    def chat(self, session_id: str = "chat-1") -> ChatSession:
        assert self.manager is not None
        return self.manager._sessions[session_id]

    async def quit(self) -> None:
        assert self.manager is not None
        await self.manager.save_chats()
        await self.manager.shutdown()
        self.manager = None

    async def crash(self, *, away_seconds: float = 0.0) -> None:
        assert self.manager is not None
        await self.store.flush()
        saved = orjson.loads(self.file.read_bytes())
        for info in self.manager.list_sessions():
            if info.pid is not None:
                psutil.Process(info.pid).kill()
        await self.manager.shutdown()
        self.manager = None
        saved["alive_at"] -= away_seconds
        self.file.write_bytes(orjson.dumps(saved))

    async def reboot(self, *, crash: bool = False, **kwargs: Any) -> ChatSession:
        """The agent restarts; the first chat, once its start is over."""
        await (self.crash() if crash else self.quit())
        await self.boot(**kwargs)
        chat = self.chat()
        await _until(lambda: _state(chat)["status"] in ("ready", "running", "error"))
        return chat

    def saved(self) -> list[dict[str, Any]]:
        return orjson.loads(self.file.read_bytes())["chats"]

    def change_saved(self, **changes: Any) -> None:
        body = orjson.loads(self.file.read_bytes())
        body["chats"][0].update(changes)
        self.file.write_bytes(orjson.dumps(body))


@pytest.fixture
async def computer(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "WRITE_INTERVAL", 0.01)
    monkeypatch.setattr(rs, "LOCK_WAIT_SECONDS", 0.2)
    monkeypatch.setenv("MOBAIDE_FAKE_ACP_STORE", str(tmp_path / "fake-acp"))
    machine = Computer(tmp_path)
    await machine.boot()
    yield machine
    if machine.manager is not None:
        await machine.manager.shutdown()


def _state(chat: ChatSession) -> dict[str, Any]:
    return chat.timeline.state


def _items(chat: ChatSession, kind: str) -> list[dict[str, Any]]:
    return [item for item in chat.timeline.items() if item["type"] == kind]


def _texts(chat: ChatSession, kind: str) -> list[str]:
    return [item.get("text", "") for item in _items(chat, kind)]


def _notices(chat: ChatSession) -> list[str]:
    return [item["title"] for item in _items(chat, "notice")]


def _queue(chat: ChatSession) -> list[str]:
    return [entry["text"] for entry in _state(chat)["queue"]]


def _alerts(chat: ChatSession) -> list[str | None]:
    """The attention changes the chat reported since the last call."""
    alerts = []
    while not chat.event_queue.empty():
        event = chat.event_queue.get_nowait()
        if event.event_type == "attention":
            alerts.append(event.attention)
    return alerts


def _config(chat: ChatSession) -> dict[str, Any]:
    return {option["id"]: option["value"] for option in _state(chat)["config"]}


async def _send(chat: ChatSession, op: str, **fields: Any) -> None:
    await chat.handle_command(orjson.dumps({"id": "c", "op": op, **fields}))


async def _ran_a_turn(chat: ChatSession, text: str = "hello") -> None:
    await _send(chat, "prompt", text=text)
    await _until(lambda: _answered(chat, text))


def _answered(chat: ChatSession, text: str) -> bool:
    return _state(chat)["status"] == "ready" and f"You said: {text}" in _texts(chat, "agent")


async def _in_a_turn(computer: Computer, *queued: str) -> ChatSession:
    """A chat with one finished turn, one that runs, and ``queued`` behind it."""
    chat = await computer.open()
    await _ran_a_turn(chat)
    await _send(chat, "prompt", text="slow please")
    await _until(lambda: _state(chat)["status"] == "running" and chat._prompt_dispatched)
    for text in queued:
        await _send(chat, "prompt", text=text)
    return chat


async def _in_a_shared_host(
    computer: Computer, release: Path, *, turn: bool = True, silent: bool = False
) -> ChatSession:
    """A Codex chat on a host that outlives the agent, during a turn of its own."""
    spec = computer.specs["codex"]
    spec.argv = [sys.executable, "-c", BUSY_HOST_AGENT, str(release), *(["silent"] if silent else [])]
    spec.plan_fields = {"shared_host": True}
    chat = await computer.open(kind="codex")
    await _send(chat, "prompt", text="first")
    await _until(lambda: "echo first" in _texts(chat, "agent") and _state(chat)["status"] == "ready")
    if turn:
        await _send(chat, "prompt", text="hang")
        await _until(lambda: _state(chat)["status"] == "running" and chat._prompt_dispatched)
    return chat


class TestIdleChat:
    @pytest.mark.parametrize(
        ("kind", "crash"), [*((kind, False) for kind in FLAVORS), ("claude", True)]
    )
    async def test_it_comes_back_as_it_was(self, computer, kind, crash):
        """The same row, conversation and settings, in the worktree it ran in
        (never a new one), and nothing that reads as a problem. Its badge stays
        and alerts nobody again."""
        worktree = computer.folder / "wt"
        worktree.mkdir()
        chat = await computer.open(
            kind=kind,
            cwd=str(worktree),
            project_name=None,
            worktree_branch="feature/x",
            worktree_workspace="app",
        )
        option, value = CHANGED[kind]
        await _send(chat, "set_config", config_id=option, value=value)
        await _until(lambda: _config(chat).get(option) == value)
        await _ran_a_turn(chat)
        before, config, acp_id = chat.to_info(), _config(chat), chat.acp_session_id

        back = await computer.reboot(crash=crash)

        assert back is not chat
        after = back.to_info()
        for name in ("session_id", "created_at", "cwd", "kind", "worktree_branch", "worktree_workspace"):
            assert getattr(after, name) == getattr(before, name), name
        assert back.acp_session_id == acp_id
        assert _state(back)["status"] == "ready"
        assert _config(back) == config
        assert _texts(back, "user") == ["Can you check the login handler?"]
        assert _notices(back) == [] and _items(back, "turn_end") == []
        assert _state(back)["prompt_suggestions"] == []
        assert after.attention == before.attention == "turn_finished"
        assert _alerts(back) == []
        assert computer.specs[kind].launches[-1][0] == str(worktree)

    async def test_a_chat_whose_agent_had_ended_opens_again(self, computer, monkeypatch):
        """And no longer reads as ended: that badge was about the old process."""
        monkeypatch.setattr(session_mod, "EXIT_RECORD_SECONDS", 0.0)
        chat = await computer.open()
        await _ran_a_turn(chat)
        psutil.Process(chat.pid).kill()
        await _until(lambda: chat.to_info().attention == "ended" and chat._exit_record is None)

        back = await computer.reboot()

        assert (_state(back)["status"], back.to_info().attention) == ("ready", None)
        assert _alerts(back) == []

    @pytest.mark.parametrize("allowed", [True, False])
    async def test_it_keeps_rich_answers_unless_the_relay_had_turned_them_off(
        self, computer, allowed
    ):
        computer.specs["claude"].rich_answers = True
        chat = await computer.open(rich_answers=True)
        await _ran_a_turn(chat)
        assert _state(chat)["rich_answers"] is True
        computer.manager.rich_answers_allowed = allowed

        # The new process has not heard from the relay yet.
        chat = await computer.reboot()

        assert _state(chat)["rich_answers"] is allowed

    async def test_it_is_listed_before_its_agent_starts(self, computer):
        """A client that connects now must find the chat, or it closes the
        open screen. The start waits, also for a slow install."""
        chat = await computer.open(chat_title_prefix="Fork: ")
        await _ran_a_turn(chat)
        await _until(lambda: chat.to_info().title == "Fork: hello")
        await computer.quit()

        manager = await computer.boot(start_agents=False)

        [info] = manager.list_sessions()
        assert (info.session_id, info.state, info.pid) == ("chat-1", SessionState.RUNNING, None)
        assert info.title == "Fork: hello"
        assert info.blocks_update is True
        assert _state(computer.chat())["status"] == "starting"

    async def test_a_chat_with_no_message_starts_a_new_conversation(self, computer):
        """Some agents store nothing before the first message."""
        chat = await computer.open()
        first = chat.acp_session_id

        back = await computer.reboot()

        assert _state(back)["status"] == "ready"
        assert back.acp_session_id != first
        assert back.timeline.items() == []

    async def test_it_finds_the_users_tools_when_the_login_shell_answers_late(
        self, computer, monkeypatch
    ):
        """Right after the PC started, the launch is prepared before the PATH
        of the user is known."""
        await _ran_a_turn(await computer.open())
        await computer.quit()
        spec = computer.specs["claude"]
        found, spec.argv = spec.argv, [str(computer.folder / "not-on-path")]

        async def shell_answers() -> None:
            spec.argv = found

        monkeypatch.setattr(session_manager, "login_path_pending", lambda: True)
        monkeypatch.setattr(session_manager, "login_path_settled", shell_answers)
        await computer.boot()
        back = computer.chat()
        await _until(lambda: _state(back)["status"] in ("ready", "error"))

        assert _state(back)["error"] is None
        assert _state(back)["status"] == "ready"

    async def test_a_chat_whose_claude_code_is_too_old_waits_in_the_list_for_restart(self, computer):
        """An update of the PC agent can need a newer Claude Code: that must
        not cost the user the open chats, only a Restart after the update."""
        chat = await computer.open()
        await _ran_a_turn(chat)
        acp_id = chat.acp_session_id
        spec = computer.specs["claude"]
        spec.problem = "The chat view needs Claude Code 2.1.327 or later. The PC has 2.1.326."

        # Each time from the record that the refused chat left. A refused start
        # must not count as one that may have brought the agent down.
        for _ in range(rs.RESTARTS_MAX):
            back = await computer.reboot()

        assert [info.session_id for info in computer.manager.list_sessions()] == ["chat-1"]
        assert (_state(back)["status"], _state(back)["error"]) == ("error", spec.problem)
        assert _texts(back, "error") == [spec.problem]
        assert back.to_info().attention == "turn_failed"
        assert back.pid is None
        await computer.store.flush()
        assert [saved["acp_session_id"] for saved in computer.saved()] == [acp_id]

        spec.problem = None
        await _send(back, "restart")
        await _until(lambda: _state(back)["status"] == "ready")

        assert back.acp_session_id == acp_id
        assert _texts(back, "user") == ["Can you check the login handler?"]
        assert _texts(back, "error") == []

    async def test_an_untrusted_folder_is_asked_about_again(self, computer):
        class Untrusted:
            prompt_title, prompt_text = "Trust this folder?", "Its settings can run commands."

            def is_trusted(self) -> bool:
                return False

            def grant(self) -> bool:
                return False

        computer.specs["claude"].plan_fields = {"trust": Untrusted()}
        await _ran_a_turn(await computer.open(trust_folder=True))
        await computer.quit()
        await computer.boot()

        back = computer.chat()
        await _until(lambda: _state(back)["requests"])

        assert _state(back)["requests"][0]["title"] == "Trust this folder?"
        assert _state(back)["status"] == "starting"


class TestCutTurn:
    @pytest.mark.parametrize("crash", [False, True], ids=["graceful", "crash"])
    async def test_it_says_so_and_sends_nothing(self, computer, crash):
        await _in_a_turn(computer, "queued one", "queued two")

        back = await computer.reboot(crash=crash)

        assert _state(back)["status"] == "ready"
        assert _items(back, "turn_end")[-1]["stop_reason"] == "cancelled"
        assert _notices(back) == ["The PC agent restarted during this turn"]
        assert _state(back)["prompt_suggestions"] == [{"text": RESTART_CONTINUE_PROMPT}]
        assert back.to_info().attention == "turn_failed"
        assert (_queue(back), _state(back)["queue_held"]) == (["queued one", "queued two"], True)
        assert back._turn_task is None

    async def test_the_next_message_goes_first_and_the_queue_follows(self, computer):
        await _in_a_turn(computer, "queued one", "queued two")
        back = await computer.reboot()

        await _send(back, "prompt", text="go on")
        await _until(lambda: _answered(back, "queued two"))

        assert _texts(back, "user")[-3:] == ["go on", "queued one", "queued two"]
        assert (_queue(back), _state(back)["queue_held"]) == ([], False)
        assert _state(back)["prompt_suggestions"] == []

    async def test_a_message_sent_while_the_chat_comes_back_goes_first(self, computer):
        await _in_a_turn(computer, "queued one")
        await computer.quit()
        await computer.boot(start_agents=False)
        back = computer.chat()

        await _send(back, "prompt", text="go on")
        computer.manager.start_restored_chats()
        await _until(lambda: _answered(back, "queued one"))

        assert _texts(back, "user")[-2:] == ["go on", "queued one"]
        assert _state(back)["prompt_suggestions"] == []

    async def test_send_now_sends_a_held_message_then_the_others(self, computer):
        await _in_a_turn(computer, "queued one", "queued two")
        back = await computer.reboot()

        await _send(back, "steer", queue_id=_state(back)["queue"][1]["id"])
        await _until(lambda: _answered(back, "queued one"))

        assert _texts(back, "user")[-2:] == ["queued two", "queued one"]
        assert _state(back)["queue_held"] is False

    async def test_removing_the_held_messages_ends_the_hold(self, computer):
        await _in_a_turn(computer, "queued one")
        back = await computer.reboot()

        await _send(back, "dequeue", queue_id=_state(back)["queue"][0]["id"])

        assert (_queue(back), _state(back)["queue_held"]) == ([], False)
        assert _texts(back, "user")[-1] != "queued one"

    async def test_the_adapter_that_dies_a_moment_before_the_agent_counts_as_cut(self, computer):
        """A service stop or a PC shutdown ends the adapters first. The chat
        must come back as it was before that, not as a chat with an error."""
        chat = await _in_a_turn(computer, "queued one")
        psutil.Process(chat.pid).kill()
        await _until(lambda: _state(chat)["status"] == "error")

        back = await computer.reboot()

        assert _state(back)["status"] == "ready"
        assert _notices(back) == ["The PC agent restarted during this turn"]
        assert _queue(back) == ["queued one"]

    async def test_a_turn_that_the_stop_signal_ended_counts_as_cut(self, computer):
        """A service stop signals the coding agent too, and Claude Code then
        answers that the turn was cancelled. The queue must not go out to it."""
        chat = await _in_a_turn(computer, "queued one")
        computer.manager.hold_chats()
        chat._conn.notify("session/cancel", {"sessionId": chat._acp_session_id})
        await _until(lambda: _state(chat)["status"] == "ready")
        psutil.Process(chat.pid).kill()
        await _until(lambda: _state(chat)["status"] == "error")

        back = await computer.reboot()

        assert _notices(back) == ["The PC agent restarted during this turn"]
        assert _state(back)["prompt_suggestions"] == [{"text": RESTART_CONTINUE_PROMPT}]
        assert (_queue(back), _state(back)["queue_held"]) == (["queued one"], True)
        assert "queued one" not in _texts(back, "user")

    async def test_a_turn_the_user_stopped_is_not_cut(self, computer, monkeypatch):
        chat = await _in_a_turn(computer)
        monkeypatch.setattr(session_mod, "CANCEL_GRACE", 60.0)
        chat.timeline.patch_state(cancelling=True)

        back = await computer.reboot()

        assert _notices(back) == []
        assert _state(back)["prompt_suggestions"] == []

    async def test_the_cut_is_still_shown_after_one_more_restart(self, computer):
        """The user was away for both: the chip and the hold must not be lost,
        and one cut gives one alert."""
        await _in_a_turn(computer, "queued one")
        assert _alerts(await computer.reboot()) == ["turn_failed"]

        back = await computer.reboot()

        assert _state(back)["prompt_suggestions"] == [{"text": RESTART_CONTINUE_PROMPT}]
        assert (_queue(back), _state(back)["queue_held"]) == (["queued one"], True)
        assert back.to_info().attention == "turn_failed"
        assert _alerts(back) == []

    async def test_background_work_that_stopped_is_named(self, computer, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_WAKE_DELAY", "60")
        computer.specs["claude"].plan_fields = {"hook_port": 18000}
        chat = await computer.open()
        await _ran_a_turn(chat)
        chat.timeline.patch_state(background={"tasks": 1})
        assert chat.to_record().background is True

        back = await computer.reboot()

        assert _notices(back) == ["The PC agent restarted"]
        assert _state(back)["prompt_suggestions"] == [{"text": BACKGROUND_CONTINUE_PROMPT}]

    async def test_a_first_message_the_agent_never_stored_starts_over(self, computer):
        """``session/load`` finds nothing: an error here would leave a chat that
        no Restart can open, and the message would be gone."""
        computer.specs["claude"].argv = [sys.executable, "-c", UNSTORED_AGENT]
        chat = await computer.open()
        await _send(chat, "prompt", text="hang")
        await _until(lambda: _state(chat)["status"] == "running" and chat._prompt_dispatched)

        back = await computer.reboot()

        assert _state(back)["status"] == "ready"
        assert _texts(back, "user") == ["hang"]
        assert _state(back)["prompt_suggestions"] == [{"text": "hang"}]
        assert _notices(back) == ["The PC agent restarted during your first message"]
        await _send(back, "prompt", text="again")
        await _until(lambda: "echo again" in _texts(back, "agent"))

    @pytest.mark.parametrize(
        ("silent", "service_stop"),
        [(False, False), (True, False), (True, True)],
        ids=["reported", "shown-by-its-output", "service-stop"],
    )
    async def test_a_turn_that_went_on_in_a_shared_host_is_not_cut(
        self, computer, tmp_path, silent, service_stop
    ):
        """Codex's app-server outlives the agent: its turn still runs, so the
        chat follows it, and the queue goes out behind it. A service stop ends
        the adapter before anybody can cancel the turn."""
        release = tmp_path / "release"
        chat = await _in_a_shared_host(computer, release, silent=silent)
        await _send(chat, "prompt", text="queued one")
        if service_stop:
            computer.manager.hold_chats()
            psutil.Process(chat.pid).kill()
            await _until(lambda: _state(chat)["status"] == "error")

        back = await computer.reboot(crash=not service_stop)
        await _until(lambda: _state(back)["status"] == "running")

        assert (_queue(back), _state(back)["queue_held"]) == (["queued one"], False)
        assert _notices(back) == [] and _items(back, "turn_end") == []
        assert _state(back)["prompt_suggestions"] == []

        release.touch()
        await _until(lambda: "echo queued one" in _texts(back, "agent"))
        assert back.to_info().attention != "turn_failed"

    @pytest.mark.parametrize("again", [False, True], ids=["once", "again-before-it-opened"])
    async def test_a_turn_that_may_have_finished_in_a_shared_host_is_not_called_stopped(
        self, computer, tmp_path, again
    ):
        """After a crash the host went on, and no turn runs in it now. Nobody
        knows how it ended, so no continue goes out by itself."""
        computer.continues = True
        release = tmp_path / "release"
        await _in_a_shared_host(computer, release)
        await computer.crash()
        release.touch()
        if again:
            await computer.boot(start_agents=False)
            await computer.quit()

        await computer.boot()
        back = computer.chat()
        await _until(lambda: _state(back)["status"] == "ready")

        assert "may have finished" in _items(back, "notice")[-1]["text"]
        assert _items(back, "turn_end") == [] and _texts(back, "user") == []
        assert _state(back)["prompt_suggestions"] == [{"text": RESTART_CONTINUE_PROMPT}]
        assert back.to_info().attention == "turn_finished"

    async def test_a_graceful_stop_ends_the_turn_in_a_shared_host_too(
        self, computer, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(session_mod, "SHARED_CANCEL_WAIT", 0.5)
        await _in_a_shared_host(computer, tmp_path / "release")

        back = await computer.reboot()

        assert _items(back, "turn_end")[-1]["stop_reason"] == "cancelled"
        assert back.to_info().attention == "turn_failed"

    @pytest.mark.parametrize(
        ("own_turn", "op", "cancelled"),
        [(True, "stop", True), (True, "new_conversation", True), (False, "stop", False)],
        ids=["stop", "new-conversation", "turn-of-another-app"],
    )
    async def test_leaving_the_chat_stops_its_turn_in_the_shared_host(
        self, computer, tmp_path, own_turn, op, cancelled
    ):
        """No prompt of this process waits for the resumed turn, so nothing
        else would stop it: it would go on with nobody to see it."""
        release = tmp_path / "release"
        await _in_a_shared_host(computer, release, turn=own_turn)
        back = await computer.reboot(crash=True)
        await _until(lambda: _state(back)["status"] == "running")

        if op == "stop":
            await computer.manager.stop_session("chat-1")
        else:
            await _send(back, op)
            await _until(lambda: _state(back)["status"] == "ready")

        assert (tmp_path / "release.cancelled").exists() is cancelled


class TestSlowStop:
    """The rest of the shutdown takes a while after the first save."""

    async def test_a_turn_that_ends_meanwhile_is_not_cut_and_no_other_starts(self, computer):
        chat, idle = await computer.open(), await computer.open("chat-2")
        await _ran_a_turn(chat)
        await _ran_a_turn(idle)
        await _send(chat, "prompt", text="permission")
        await _until(lambda: _state(chat)["requests"])
        await _send(chat, "prompt", text="queued one")
        await computer.manager.save_chats()
        assert [saved["running"] for saved in computer.saved()] == [True, False]

        [request] = _state(chat)["requests"]
        await _send(
            chat, "respond", request_id=request["id"], option_id=request["options"][0]["id"]
        )
        await _until(lambda: _state(chat)["status"] == "ready")
        await _send(idle, "prompt", text="late")

        assert (_queue(chat), _queue(idle)) == (["queued one"], ["late"])
        await computer.quit()
        await computer.boot()
        back = computer.chat()
        await _until(lambda: _answered(back, "queued one") and _answered(computer.chat("chat-2"), "late"))
        assert _notices(back) == [] and _items(back, "turn_end") == []


class TestUsageLimitWait:
    async def test_the_wait_comes_back_with_the_same_reset(self, computer, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_LIMIT_RESET", "3600")
        chat = await computer.open()
        await _send(chat, "prompt", text="usagelimit")
        await _until(lambda: _state(chat)["status"] == "ready" and _state(chat)["limit_wait"])
        wait = _state(chat)["limit_wait"]

        back = await computer.reboot()

        restored = _state(back)["limit_wait"]
        assert (restored["resets_at"], restored["limit_type"]) == (wait["resets_at"], wait["limit_type"])
        assert _queue(back) == [session_mod.AUTO_CONTINUE_PROMPT]
        assert restored["queue_id"] == _state(back)["queue"][0]["id"]
        assert _notices(back) == []

    async def test_the_messages_that_wait_follow_the_continue(self, computer, monkeypatch):
        """The user was away: nobody else would send them after the reset."""
        monkeypatch.setattr(session_mod, "LIMIT_WAIT_MARGIN", 0.0)
        await _in_a_turn(computer, "queued one")
        await computer.crash()
        computer.change_saved(
            running=False, background=True, limit_wait={"resets_at": time.time(), "limit_type": None}
        )

        await computer.boot()
        back = computer.chat()
        await _until(lambda: _answered(back, "queued one"))

        assert _texts(back, "user")[-2:] == [session_mod.AUTO_CONTINUE_PROMPT, "queued one"]


async def test_a_first_message_that_waits_for_a_sign_in_goes_out_once(
    computer, tmp_path, monkeypatch
):
    marker = tmp_path / "signed-out"
    marker.touch()
    monkeypatch.setenv(FAKE_SIGNED_OUT_ENV, str(marker))
    computer.specs["claude"].plan_fields = {
        "sign_in": claude_sign_in_methods(None, os.environ, fake=True)
    }
    chat = await computer.open()
    await _send(chat, "prompt", text="hello")
    await _until(lambda: _state(chat)["requests"] and _state(chat)["status"] == "ready")
    await computer.quit()
    marker.unlink()

    await computer.boot()
    back = computer.chat()
    await _until(lambda: _answered(back, "hello"))

    assert _texts(back, "user") == ["hello"]
    assert _notices(back) == []


class TestContinueByItself:
    """The opt-in setting of the agent."""

    async def test_it_continues_once_and_the_queue_follows(self, computer):
        computer.continues = True
        await _in_a_turn(computer, "queued one")

        await computer.reboot(crash=True)
        back = computer.chat()
        await _until(lambda: _answered(back, "queued one"))

        assert _texts(back, "user")[-2:] == [RESTART_CONTINUE_PROMPT, "queued one"]
        assert _notices(back) == ["The PC agent restarted during this turn"]
        assert _state(back)["prompt_suggestions"] == []

    @pytest.mark.parametrize("why", ["setting-off", "an-hour-away", "asked-the-user", "second-restart"])
    async def test_it_waits_for_the_user(self, computer, why):
        computer.continues = why != "setting-off"
        chat = await computer.open()
        await _ran_a_turn(chat)
        await _send(chat, "prompt", text="permission" if why == "asked-the-user" else "slow please")
        await _until(
            lambda: _state(chat)["requests"]
            if why == "asked-the-user"
            else _state(chat)["status"] == "running" and chat._prompt_dispatched
        )
        if why == "second-restart":
            # The agent goes down again during the turn that it continued.
            back = await computer.reboot(crash=True)
            await _until(lambda: back._prompt_dispatched and _state(back)["status"] == "running")
            back._turn_text = "slow please"
        await computer.crash(away_seconds=3601.0 if why == "an-hour-away" else 0.0)
        await computer.boot()

        back = computer.chat()
        await _until(lambda: _state(back)["status"] == "ready")

        assert RESTART_CONTINUE_PROMPT not in _texts(back, "user")
        assert _state(back)["prompt_suggestions"] == [{"text": RESTART_CONTINUE_PROMPT}]


class TestRestartLoop:
    async def test_the_third_restart_without_a_finished_turn_starts_nothing(self, computer):
        await _in_a_turn(computer)
        for _ in range(2):
            back = await computer.reboot(crash=True)
            assert _state(back)["status"] == "ready"
        acp_id = back.acp_session_id

        back = await computer.reboot(crash=True)

        assert (_state(back)["status"], _state(back)["error"]) == ("error", RESTARTS_ERROR)
        assert back.pid is None
        # The next restarts leave it closed too.
        back = await computer.reboot(crash=True)
        assert _state(back)["error"] == RESTARTS_ERROR

        # The user's Restart opens it, and sends nothing by itself.
        computer.continues = True
        await _send(back, "restart")
        await _until(lambda: _state(back)["status"] == "ready")
        assert back.acp_session_id == acp_id
        assert RESTART_CONTINUE_PROMPT not in _texts(back, "user")
        assert _state(back)["prompt_suggestions"] == [{"text": RESTART_CONTINUE_PROMPT}]
        assert _state(await computer.reboot(crash=True))["status"] == "ready"

    async def test_a_chat_that_the_limit_closes_alerts_once(self, computer):
        """Nothing was cut here, so only the badge says that it is closed."""
        await _ran_a_turn(await computer.open())
        for _ in range(2):
            assert _alerts(await computer.reboot(crash=True)) == []

        closed = await computer.reboot(crash=True)
        assert (_state(closed)["status"], closed.to_info().attention) == ("error", "turn_failed")
        assert _alerts(closed) == ["turn_failed"]

        still_closed = await computer.reboot(crash=True)
        assert (_state(still_closed)["status"], still_closed.to_info().attention) == (
            "error", "turn_failed",
        )
        assert _alerts(still_closed) == []

    async def test_the_restart_is_counted_before_the_agent_starts(self, computer):
        """A chat that brings the agent down as it opens must find itself
        counted at the next boot."""
        await _ran_a_turn(await computer.open())
        await computer.quit()
        counted: list[int] = []
        spawn = ChatSession._spawn

        async def record_then_spawn(chat: ChatSession) -> None:
            counted.append(computer.saved()[0]["restarts"])
            await spawn(chat)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(ChatSession, "_spawn", record_then_spawn)
            await computer.boot()
            await _until(lambda: _state(computer.chat())["status"] == "ready")

        assert counted == [1]

    async def test_a_finished_turn_starts_the_count_again(self, computer):
        await _ran_a_turn(await computer.open())
        for _ in range(4):
            back = await computer.reboot(crash=True)
            assert _state(back)["status"] == "ready"
            await _ran_a_turn(back)


class TestNotRestored:
    async def test_a_stopped_chat_and_one_the_agent_made_for_itself_do_not_come_back(self, computer):
        await computer.open("kept")
        await computer.open("stopped")
        await computer.open("auto-scan", restorable=False)
        await computer.manager.stop_session("stopped")

        await computer.crash()
        manager = await computer.boot()

        assert [info.session_id for info in manager.list_sessions()] == ["kept"]

    @pytest.mark.parametrize(
        "why",
        ["folder-gone", "agent-uninstalled", "agent-cannot-reopen", "session-limit", "launch-fails"],
    )
    async def test_a_chat_that_cannot_open_is_skipped_and_forgotten(self, computer, why):
        gone = computer.folder / "gone"
        gone.mkdir()
        await _ran_a_turn(await computer.open("kept"))
        await _ran_a_turn(await computer.open("skipped", kind="pi", cwd=str(gone)))
        await computer.quit()
        spec = computer.specs["pi"]
        if why == "folder-gone":
            gone.rmdir()
        elif why == "agent-uninstalled":
            spec.installed = False
        elif why == "agent-cannot-reopen":
            spec.supports_resume = False
        elif why == "session-limit":
            computer.max_sessions = 1
        else:
            spec.plan_fields = {"no_such_field": 1}

        manager = await computer.boot()

        listed = [info.session_id for info in manager.list_sessions()]
        # Which of the two gets the last free place is not promised.
        assert len(listed) == 1 and (why == "session-limit" or listed == ["kept"])
        await computer.store.flush()
        assert [chat["session_id"] for chat in computer.saved()] == listed


class TestRecordFile:
    async def test_it_is_private_and_holds_no_secret(self, computer):
        chat = await computer.open(env={"OPENAI_API_KEY": SECRET})
        await _ran_a_turn(chat)
        await computer.store.flush()

        assert SECRET not in computer.file.read_text(encoding="utf-8")
        assert set(computer.saved()[0]) == {field.name for field in dataclasses.fields(rs.ChatRecord)}
        if sys.platform != "win32":
            assert computer.file.stat().st_mode & 0o777 == 0o600
            assert computer.file.parent.stat().st_mode & 0o777 == 0o700

    @pytest.mark.parametrize("damage", ["other-prefix", "other-port", "newer-format", "not-json", "empty"])
    async def test_a_file_that_is_not_this_agents_restores_nothing(self, computer, damage):
        await _ran_a_turn(await computer.open())
        await computer.quit()
        saved = orjson.loads(computer.file.read_bytes())
        if damage == "other-prefix":
            saved["owner"]["prefix"] = "/somewhere/else"
        elif damage == "other-port":
            saved["owner"]["port"] = PORT + 1
        elif damage == "newer-format":
            saved["version"] += 1
        body = {"not-json": b"{", "empty": b""}.get(damage) if damage in ("not-json", "empty") else None
        computer.file.write_bytes(orjson.dumps(saved) if body is None else body)

        manager = await computer.boot()

        assert manager.list_sessions() == []
        # The next chat is kept again.
        await _ran_a_turn(await computer.open("chat-2"))
        await computer.quit()
        await computer.boot()
        assert [info.session_id for info in computer.manager.list_sessions()] == ["chat-2"]

    @pytest.mark.parametrize(
        "change",
        [
            {"session_id": "../../etc"}, {"cwd": "relative/path"}, {"acp_session_id": "a b"},
            {"kind": "shell"}, {"queue": [{"text": 1}]}, {"config": [{"option_id": "mode"}]},
            {"created_at": "yesterday"}, {"limit_wait": {"resets_at": "soon"}},
        ],
        ids=lambda change: next(iter(change)),
    )
    async def test_one_damaged_record_does_not_stop_the_others(self, computer, change):
        await _ran_a_turn(await computer.open("damaged"))
        await _ran_a_turn(await computer.open("sound"))
        await computer.quit()
        saved = orjson.loads(computer.file.read_bytes())
        next(chat for chat in saved["chats"] if chat["session_id"] == "damaged").update(change)
        computer.file.write_bytes(orjson.dumps(saved))

        manager = await computer.boot()

        assert [info.session_id for info in manager.list_sessions()] == ["sound"]

    async def test_a_second_agent_on_the_same_port_leaves_the_file_alone(self, computer):
        """It cannot open the chats of the live one, and its own chats would
        not come back, so they hold an update."""
        await _ran_a_turn(await computer.open())
        await computer.store.flush()
        before = computer.file.read_bytes()
        second = ChatRecordStore(computer.state, port=PORT, agent_version="1.0.0")

        assert await second.open(list) == []
        assert second.working is False
        second.changed()
        await second.freeze()
        await second.close()

        assert computer.file.read_bytes() == before

    @pytest.mark.parametrize("restoring", [True, False], ids=["on", "off"])
    async def test_a_write_that_a_crash_cut_leaves_no_copy(self, computer, restoring):
        """Its temp file holds the messages of the chats, and has a random name."""
        await computer.quit()
        left = computer.file.with_name(f"{computer.file.name}.0123456789abcdef.tmp")
        other = computer.file.with_name(f"{PORT + 1}.json.0123456789abcdef.tmp")
        left.write_text("{", encoding="utf-8")
        other.write_text("{", encoding="utf-8")

        if restoring:
            await computer.boot()
        else:
            await ChatRecordStore(computer.state, port=PORT, agent_version="1.0.0").discard()

        assert not left.exists()
        assert other.exists()

    async def test_images_too_large_for_the_file_leave_a_note(self, computer, monkeypatch):
        monkeypatch.setattr(rs, "QUEUE_IMAGES_B64_MAX", 12)
        chat = await _in_a_turn(computer)
        small = {"mime": "image/png", "data": "iVBORw0KGgo="}
        await _send(chat, "prompt", text="small", images=[small])
        await _send(chat, "prompt", text="large", images=[small])

        back = await computer.reboot()

        assert [entry["images"] for entry in _state(back)["queue"]] == [1, 0]
        assert _queue(back)[0] == "small"
        assert _queue(back)[1].startswith("large\n\n(An image of this message did not survive")


@pytest.mark.parametrize("kind", FLAVORS)
def test_every_launch_option_is_saved_or_left_out_on_purpose(kind):
    """An option missing from the list is lost at the restart without a word."""
    options_type, saved = rs._OPTIONS[kind]
    left_out = {
        "worktree", "branch_name", "base_branch", "initial_prompt",
        # Auto Scan's names for its worktree.
        "identifier", "title",
        # A sign-in runs in a terminal session.
        "connect",
    }

    assert {field.name for field in dataclasses.fields(options_type)} - left_out == set(saved)


async def test_the_launch_options_survive(computer):
    options = rs.load_options("claude", {"model": "opus", "append_system_prompt": "Be brief."})
    await _ran_a_turn(await computer.open(claude_options=options))
    dirs = rs.load_options("antigravity", {"add_dirs": ["/a", "/b"]})
    await _ran_a_turn(await computer.open("agy", kind="antigravity", antigravity_options=dirs))

    await computer.reboot()

    assert computer.specs["claude"].launches[-1][1] == options
    assert computer.specs["antigravity"].launches[-1][1] == dirs


class TestLeftoverAdapter:
    """The adapter of a crashed agent that did not exit by itself."""

    @pytest.fixture
    def leftover(self, monkeypatch):
        monkeypatch.setattr(rs, "LEFTOVER_GRACE", 0.1)
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        yield psutil.Process(process.pid)
        process.kill()
        process.wait()

    @skip_if_not_linux
    async def test_it_ends_before_the_conversation_opens_again(self, computer, leftover):
        await _ran_a_turn(await computer.open())
        await computer.quit()
        computer.change_saved(adapter_pid=leftover.pid, adapter_started=leftover.create_time())
        alive_at_spawn: list[bool] = []
        spawn = ChatSession._spawn

        async def look_then_spawn(chat: ChatSession) -> None:
            alive_at_spawn.append(
                leftover.is_running() and leftover.status() != psutil.STATUS_ZOMBIE
            )
            await spawn(chat)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(ChatSession, "_spawn", look_then_spawn)
            await computer.boot()
            await _until(lambda: _state(computer.chat())["status"] == "ready")

        assert alive_at_spawn == [False]

    def test_another_process_with_the_same_id_is_left_alone(self, leftover):
        rs.end_leftover_adapter(leftover.pid, leftover.create_time() - 60.0)

        assert leftover.is_running() and leftover.status() != psutil.STATUS_ZOMBIE


class TestBlocksUpdate:
    async def test_only_a_chat_with_something_to_lose_holds_an_update(self, computer, monkeypatch):
        monkeypatch.setenv("MOBAIDE_FAKE_ACP_LIMIT_RESET", "3600")
        chat = await computer.open(ready=False)
        assert chat.to_info().blocks_update is True
        await _until(lambda: _state(chat)["status"] == "ready")
        await computer.store.flush()
        assert chat.to_info().blocks_update is False

        await _send(chat, "prompt", text="permission")
        await _until(lambda: _state(chat)["requests"])
        assert chat.to_info().blocks_update is True
        await _send(chat, "cancel")
        await _until(lambda: _state(chat)["status"] == "ready")
        assert chat.to_info().blocks_update is False

        await _send(chat, "prompt", text="usagelimit")
        await _until(lambda: _state(chat)["limit_wait"] and _state(chat)["status"] == "ready")
        assert chat.to_info().blocks_update is True

    async def test_a_chat_that_would_not_come_back_holds_it(self, computer, monkeypatch):
        scan = await computer.open("auto-scan", restorable=False)
        chat = await computer.open()
        assert scan.to_info().blocks_update is True

        def disk_full(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(rs, "WRITE_RETRY_SECONDS", 0.01)
        with monkeypatch.context() as full:
            full.setattr(rs, "atomic_write", disk_full)
            await _ran_a_turn(chat)
            await computer.store.flush()
            assert chat.to_info().blocks_update is True

        await _until(lambda: chat.to_info().blocks_update is False)
        assert [saved["stored"] for saved in computer.saved()] == [True]

    @pytest.mark.parametrize("op", ["restart", "new_conversation"])
    async def test_a_dev_server_holds_it_until_the_process_that_ran_it_is_gone(self, computer, op):
        """Its chat reads idle, as a dev server never reports back. An update
        would still end it."""
        computer.specs["claude"].plan_fields = {"hook_port": 18000}
        chat = await computer.open(attention_quiet_seconds=0.0)
        await _ran_a_turn(chat)
        server = {"background_tasks": [{"id": "t1", "type": "shell", "status": "running"}]}
        for prompt_id in ("p1", "p2"):
            chat.on_claude_hook(HookKind.PROMPT_SUBMIT, {"prompt_id": prompt_id, "prompt": "go on"})
            chat.on_claude_hook(HookKind.STOP, {"prompt_id": prompt_id, **server})
        await computer.store.flush()

        info = chat.to_info()
        assert (info.activity, info.blocks_update) == ("idle", True)
        assert computer.saved()[0]["background"] is True

        before = info.pid
        if op == "restart":
            psutil.Process(before).kill()
            await _until(lambda: _state(chat)["status"] == "error")
        await _send(chat, op)
        await _until(lambda: chat.pid not in (None, before) and _state(chat)["status"] == "ready")
        # A turn the user stops sends no Stop hook, which would list the tasks again.
        await _send(chat, "prompt", text="permission")
        await _until(lambda: _state(chat)["requests"])
        chat.on_claude_hook(HookKind.PROMPT_SUBMIT, {"prompt_id": "p3", "prompt": "permission"})
        await _send(chat, "cancel")
        await _until(lambda: _state(chat)["status"] == "ready")
        await computer.store.flush()
        assert chat.to_info().blocks_update is False
        assert computer.saved()[0]["background"] is False


class TestAgentStart:
    """The wiring in ``create_app``, over whole runs of the agent."""

    @pytest.fixture
    def make_app(self, tmp_path, monkeypatch):
        monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(tmp_path / "prefix"))
        monkeypatch.setattr(agent_app, "state_prefix", lambda *_a, **_kw: tmp_path / "prefix")
        monkeypatch.setattr(rs, "WRITE_INTERVAL", 0.01)
        (tmp_path / "project").mkdir()

        def make(**config: Any) -> Any:
            return create_app(
                AgentConfig(
                    jwt_secret_key="x" * 40,
                    env="test",
                    port=PORT,
                    user_store_path=str(tmp_path / "users.json"),
                    projects_store_path=str(tmp_path / "projects.json"),
                    voice_dir=str(tmp_path / "voice"),
                    **config,
                )
            )

        return make

    async def _create_chat(self, app: Any, folder: Path) -> str:
        token = app.state.jwt_service.create_access_token("user")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            created = await http.post(
                "/api/sessions",
                headers={"Authorization": f"Bearer {token}"},
                json={"cli": "claude", "ui": "chat", "cwd": str(folder)},
            )
        assert created.status_code == 201, created.text
        return created.json()["session_id"]

    async def test_the_chats_are_back_before_the_relay_connects(
        self, make_app, tmp_path, monkeypatch
    ):
        app = make_app()
        async with app.router.lifespan_context(app):
            session_id = await self._create_chat(app, tmp_path / "project")
        listed: list[list[str]] = []

        async def connect(app: Any, _config: Any) -> None:
            listed.append([info.session_id for info in app.state.session_manager.list_sessions()])
            app.state.relay_client = app.state.updater = app.state.https_poll_task = None

        monkeypatch.setattr(agent_app, "_start_relay_in_process", connect)
        app = make_app(
            relay_config=RelayConfig(
                server_url="wss://relay.example.com", agent_id="agent", agent_token="token"
            )
        )
        async with app.router.lifespan_context(app):
            chat = app.state.session_manager._sessions[session_id]
            await _until(lambda: chat.pid is not None)

        assert listed == [[session_id]]

    async def test_with_the_switch_off_nothing_is_kept(self, make_app, tmp_path):
        """``RESTORE_CHAT_SESSIONS=false``, also after a run with it on: no file,
        no chat, no setting, and an open chat holds an update as before."""
        file = tmp_path / "prefix" / rs.RECORDS_DIR / f"{PORT}.json"
        app = make_app()
        async with app.router.lifespan_context(app):
            await self._create_chat(app, tmp_path / "project")
            await _until(file.exists)

        app = make_app(restore_chat_sessions=False)
        async with app.router.lifespan_context(app):
            manager = app.state.session_manager
            assert manager.list_sessions() == []
            session_id = await self._create_chat(app, tmp_path / "project")
            await _until(lambda: manager._sessions[session_id].pid is not None)
            assert manager.list_sessions()[0].blocks_update is True
            assert app.state.agent_settings.status().continue_interrupted_chats is None

        assert not file.exists()

    async def test_the_old_card_folders_of_antigravity_go(self, make_app, tmp_path, monkeypatch):
        folders = tmp_path / "agy-data" / "mcp"
        for name in ("mobaide_cards_0a1b2c", "figma"):
            (folders / name).mkdir(parents=True)
            os.utime(folders / name, (0, 0))
        monkeypatch.setattr(agents_mod, "default_app_data_dir", lambda: tmp_path / "agy-data")

        app = make_app(acp_antigravity_command="agy acp")
        async with app.router.lifespan_context(app):
            assert [path.name for path in folders.iterdir()] == ["figma"]

    async def test_a_command_that_does_not_parse_costs_that_agent_alone(self, make_app):
        """An operator's typing mistake must not keep the PC agent from starting."""
        app = make_app(acp_antigravity_command='agy "acp')

        async with app.router.lifespan_context(app):
            kinds = build_chat_capabilities(app.state.chat_agents)
            assert "claude" in kinds and "antigravity" not in kinds
