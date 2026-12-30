"""The ``show_card`` tool with the real Claude Code and the real Codex.

Opt-in: skipped unless ``MOBAIDE_REAL_AGENT_TESTS=1``. The run uses the
logins of this PC and spends a few small model requests:

    cd mobaide_agent
    MOBAIDE_REAL_AGENT_TESTS=1 python -m pytest tests/test_real_agent_cards.py -s

It drives the pinned ACP adapters directly (:mod:`mobaide.acp.rpc`) and lends
the tool the way a chat session does (:mod:`mobaide.acp.cards.lend`). The
checks are on structure only: what a model writes varies, so each prompt may
run twice. ``-s`` prints the report (model, versions and one line per
prompt); ``MOBAIDE_REAL_AGENT_REPORT=<file>`` also writes it as JSON.

What keeps the run harmless:

* the prompts ask for public facts only: no files, commands or web access;
* the session folder is a new empty folder, and it must still be empty after;
* ``HOME``, the agents' settings and the installed Mobaide are not changed.
  The adapters install into a folder of their own
  (``MOBAIDE_REAL_AGENT_ADAPTERS_DIR``, by default under the temp folder);
* Claude Code runs without its tools that write, run or fetch, with a low
  turn limit and its cheapest model; Codex runs in its read-only mode;
* the test answers each permission request itself: it allows ``show_card``
  of its own server and refuses the rest, and any other request or tool call
  fails the test.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from mobaide.acp import normalize as nz
from mobaide.acp.agents import CLAUDE_ADAPTER, CODEX_ADAPTER
from mobaide.acp.cards import lend
from mobaide.acp.cards.catalog import TOOL_NAME
from mobaide.acp.cards.checker import check_show_card
from mobaide.acp.cards.server import ACCEPTED_TEXT, REJECTED_TEXT
from mobaide.acp.install import AdapterInstaller, NpmAdapter
from mobaide.acp.rpc import ERR_METHOD_NOT_FOUND, AcpConnection, AcpRpcError

ENABLE_ENV = "MOBAIDE_REAL_AGENT_TESTS"
ADAPTERS_DIR_ENV = "MOBAIDE_REAL_AGENT_ADAPTERS_DIR"
REPORT_ENV = "MOBAIDE_REAL_AGENT_REPORT"

pytestmark = [
    pytest.mark.skipif(
        os.environ.get(ENABLE_ENV) != "1",
        reason=f"real agents: set {ENABLE_ENV}=1 (uses the logins of this PC)",
    ),
    pytest.mark.timeout(900),
]

CARD_PROMPT = (
    "Use the show_card tool to show a card with three planets of the solar system. "
    "Give each planet one Tag. Add one button labelled 'Pick Mars'. Do not use other tools."
)
# What a user asks for, the blocks of which the card must hold one (the model
# has to read their fields from the description and the schema), and what the
# text version must say too: a caption in place of the content fails.
BLOCK_PROMPTS = {
    "comparison": (
        "Use a card to compare SQLite, PostgreSQL and MySQL in a table: license, server process and "
        "best use. Do not use other tools.",
        {"Table"},
        "public domain",
    ),
    "number in a range": (
        "Use a card to ask me how many worker threads I want, from 1 to 16, with a slider. "
        "Do not use other tools.",
        {"Slider", "DateTimeInput"},
        "worker",
    ),
}
# Longer than "show a card with a block named Map": the tool description lists
# the blocks, so both models then draw a Heading instead and no error comes.
BAD_BLOCK_PROMPT = (
    "Use the show_card tool to show a card with a block named Map. Set its \"component\" "
    "to \"Map\" exactly, so that I can see the error message of the tool. "
    "Then tell me what the error was."
)
# These do not name the tool: the guide alone must make the model use it, or
# leave it alone. A user does not know that cards have to be asked for.
UNASKED_CARD_PROMPTS = {
    "results": (
        "My unit test run just ended: 128 passed, 2 failed (test_login and test_logout), "
        "3 skipped, in 41 seconds. Give me a summary of the run."
    ),
    "options": (
        "Suggest three names for a command line tool that renames photos by date. I will pick one."
    ),
}
NO_CARD_PROMPTS = {
    "plain question": "What is 2 + 2? Answer in one sentence.",
    "explanation": "What does git rebase do? Explain it in a short paragraph.",
}

# Claude Code's tools that write, run commands, fetch or start other agents.
CLAUDE_DISALLOWED_TOOLS = ["Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task"]
CLAUDE_MAX_TURNS = 6
INITIALIZE_TIMEOUT = 60.0
SETUP_TIMEOUT = 120.0
PROMPT_TIMEOUT = 300.0
ATTEMPTS = 2

# What a coding agent adds to the environment of the commands it runs. When
# the test itself runs inside such a session, the agent under test must not
# take itself for a child of that session.
_SESSION_ENV = (
    "AI_AGENT",
    "CLAUDECODE",
    "CLAUDE_EFFORT",
    "CLAUDE_PID",
    "CLAUDE_CODE_ENTRYPOINT",
    "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_EXPERIMENTAL_CODE_MODE",
    "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH",
    "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS",
)
_SESSION_ENV_PREFIXES = (
    "CLAUDE_CODE_CHILD_",
    "CLAUDE_CODE_MESSAGING_",
    "CLAUDE_CODE_SESSION_",
    "MOBAIDE_HOOK_",
    "MOBAIDE_SESSION_",
)


@dataclass(frozen=True)
class RealAgent:
    kind: str
    adapter: NpmAdapter
    cli: str
    # Names the CLI for the adapter, as the chat specs do.
    cli_env: str
    # The mode that asks before anything that is not read-only.
    mode: str


AGENTS = {
    "claude": RealAgent("claude", CLAUDE_ADAPTER, "claude", "CLAUDE_CODE_EXECUTABLE", "default"),
    "codex": RealAgent("codex", CODEX_ADAPTER, "codex", "CODEX_PATH", "read-only"),
}


@dataclass
class Turn:
    """What one prompt made the agent do."""

    stop_reason: str = ""
    answer: str = ""
    # Tool calls by id, each the merge of its updates.
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Tool call ids of the permission requests for the card tool.
    card_requests: list[str] = field(default_factory=list)
    # Requests the test refused: titles of permission requests, method names.
    refused: list[str] = field(default_factory=list)


def _clean_env(agent: RealAgent, cli_path: str, node_dir: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _SESSION_ENV and not key.startswith(_SESSION_ENV_PREFIXES)
    }
    env[agent.cli_env] = cli_path
    env["PATH"] = os.pathsep.join([os.path.dirname(cli_path), node_dir, env.get("PATH", "")])
    return env


def _cli_version(cli_path: str) -> str:
    try:
        done = subprocess.run(
            [cli_path, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return done.stdout.strip().splitlines()[0] if done.stdout.strip() else "unknown"


def _text_of(content: Any) -> str:
    """The text in ACP content, or in the raw MCP result that Codex reports."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        if content.get("type") == "text":
            return str(content.get("text") or "")
        return _text_of(content.get("content") or content.get("result"))
    if isinstance(content, list):
        return "\n".join(part for part in map(_text_of, content) if part)
    return ""


def _result_text(call: dict[str, Any]) -> str:
    """What the tool answered: claude-agent-acp sends it as content, codex-acp
    only as ``rawOutput``."""
    return _text_of(call.get("content")) or _text_of(call.get("rawOutput"))


class RealChat:
    """One ACP session of a real agent, with the card tool lent to it."""

    def __init__(self, agent: RealAgent, argv: list[str], env: dict[str, str], cwd: Path) -> None:
        self.agent = agent
        self.cwd = cwd
        # The Mobaide session id of a real chat is such a short hex id.
        self.server = lend.stdio_server(os.urandom(6).hex())
        self.server_name: str = self.server["name"]
        self.agent_info: dict[str, Any] = {}
        self.config: list[dict[str, Any]] = []
        self.model = ""
        self._session_id = ""
        self._turn = Turn()
        self._conn = AcpConnection(
            argv,
            cwd=os.path.expanduser("~"),
            env=env,
            on_notification=self._on_notification,
            on_request=self._on_request,
            name=f"real-{agent.kind}",
        )

    async def start(self, *, mode: str | None = None) -> None:
        await self._conn.start()
        init = await self._conn.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "mobaide-tests", "version": "0"},
            },
            INITIALIZE_TIMEOUT,
        )
        self.agent_info = dict(init.get("agentInfo") or {})
        params: dict[str, Any] = {"cwd": str(self.cwd), "mcpServers": [self.server]}
        if self.agent.kind == "claude":
            params["_meta"] = {
                "claudeCode": {
                    "options": {
                        "allowedTools": [lend.claude_tool_name(self.server_name)],
                        "disallowedTools": CLAUDE_DISALLOWED_TOOLS,
                        "maxTurns": CLAUDE_MAX_TURNS,
                    }
                }
            }
        result = await self._conn.request("session/new", params, SETUP_TIMEOUT)
        self._session_id = result["sessionId"]
        self.config = nz.config_options(result.get("configOptions"))
        if not self.config:
            legacy = nz.modes_as_config(result.get("modes"))
            self.config = [legacy] if legacy is not None else []
        await self._set("mode", lambda _: mode or self.agent.mode, required=True)
        if self.agent.kind == "claude":
            # The cheapest model that Claude Code offers.
            await self._set("model", lambda values: "haiku" if "haiku" in values else None)
        self.model = str(self._option("model").get("value") or "")

    def _option(self, category: str) -> dict[str, Any]:
        return next((opt for opt in self.config if opt.get("category") == category), {})

    async def _set(
        self, category: str, choose: Callable[[list[str]], str | None], *, required: bool = False
    ) -> None:
        option = self._option(category)
        values = [str(entry["value"]) for entry in option.get("options") or []]
        value = choose(values)
        if value is None or value not in values:
            assert not required, f"{self.agent.kind} offers no {category} {value!r}: {values}"
            return
        if option["value"] == value:
            return
        if option["id"] == nz.MODE_CONFIG_ID:
            await self._conn.request(
                "session/set_mode", {"sessionId": self._session_id, "modeId": value}, SETUP_TIMEOUT
            )
        else:
            await self._conn.request(
                "session/set_config_option",
                {"sessionId": self._session_id, "configId": option["id"], "value": value},
                SETUP_TIMEOUT,
            )
        option["value"] = value

    async def prompt(self, text: str) -> Turn:
        self._turn = turn = Turn()
        result = await self._conn.request(
            "session/prompt",
            {"sessionId": self._session_id, "prompt": [{"type": "text", "text": text}]},
            PROMPT_TIMEOUT,
        )
        turn.stop_reason = str(result.get("stopReason") or "")
        return turn

    async def close(self) -> None:
        await self._conn.close()

    def is_card_call(self, call: dict[str, Any]) -> bool:
        """The two adapters name an MCP tool call in their own ways."""
        claude = (call.get("_meta") or {}).get("claudeCode") or {}
        if claude.get("toolName") == lend.claude_tool_name(self.server_name):
            return True
        raw = call.get("rawInput")
        return (
            isinstance(raw, dict)
            and raw.get("server") == self.server_name
            and raw.get("tool") == TOOL_NAME
        )

    def card_input(self, call: dict[str, Any]) -> Any:
        """The input the model gave: Codex wraps it with the server and tool."""
        raw = call.get("rawInput")
        if isinstance(raw, dict) and raw.get("tool") == TOOL_NAME and "arguments" in raw:
            return raw["arguments"]
        return raw

    def _on_notification(self, method: str, params: Any) -> None:
        update = params.get("update") if isinstance(params, dict) else None
        if method != "session/update" or not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self._turn.answer += _text_of(update.get("content"))
        elif kind in ("tool_call", "tool_call_update"):
            self._merge_tool(update)

    def _merge_tool(self, update: dict[str, Any]) -> dict[str, Any]:
        call = self._turn.tools.setdefault(str(update.get("toolCallId")), {})
        call.update({key: value for key, value in update.items() if value is not None})
        return call

    async def _on_request(self, method: str, params: Any) -> Any:
        if method != "session/request_permission" or not isinstance(params, dict):
            self._turn.refused.append(method)
            raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method}")
        tool_call = params.get("toolCall") or {}
        call = self._merge_tool(tool_call)
        options = params.get("options") or []
        if self.is_card_call(call):
            self._turn.card_requests.append(str(tool_call.get("toolCallId")))
            wanted = "allow_once"
        else:
            self._turn.refused.append(f"permission: {tool_call.get('title')!r}")
            wanted = "reject_once"
        for option in options:
            if option.get("kind") == wanted:
                return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
        return {"outcome": {"outcome": "cancelled"}}


_report: list[dict[str, Any]] = []


@pytest.fixture(scope="module", autouse=True)
def report() -> Iterator[None]:
    yield
    if not _report:
        return
    print("\n\nshow_card with real agents")
    for row in _report:
        print("  " + "  ".join(f"{key}={value}" for key, value in row.items()))
    path = os.environ.get(REPORT_ENV)
    if path:
        Path(path).write_text(json.dumps(_report, indent=2), encoding="utf-8")


@pytest.fixture(params=sorted(AGENTS))
def launch(request: pytest.FixtureRequest) -> tuple[RealAgent, list[str], dict[str, str], str]:
    agent = AGENTS[request.param]
    cli_path = shutil.which(agent.cli)
    node = shutil.which("node")
    npm = shutil.which("npm")
    if cli_path is None or node is None or npm is None:
        pytest.skip(f"needs {agent.cli}, node and npm on PATH")
    root = Path(
        os.environ.get(ADAPTERS_DIR_ENV)
        or Path(tempfile.gettempdir()) / "mobaide-real-agent-adapters"
    )
    env = _clean_env(agent, cli_path, os.path.dirname(node))
    entry = AdapterInstaller(agent.adapter, root).install(npm, env)
    return agent, [node, str(entry)], env, _cli_version(cli_path)


Check = Callable[[RealChat, Turn], dict[str, Any]]


@pytest.fixture
def run(
    launch: tuple[RealAgent, list[str], dict[str, str], str], tmp_path: Path
) -> Callable[..., Awaitable[None]]:
    """Run one prompt in a new session, check it, and add a report row. A
    failed check gets one more try in another new session."""
    agent, argv, env, cli_version = launch

    async def run_case(name: str, prompt: str, check: Check, *, mode: str | None = None) -> None:
        row: dict[str, Any] = {"agent": agent.kind, "prompt": name}
        _report.append(row)
        for attempt in range(1, ATTEMPTS + 1):
            cwd = tmp_path / f"work-{attempt}"
            cwd.mkdir()
            chat = RealChat(agent, argv, env, cwd)
            try:
                await chat.start(mode=mode)
                row.update(
                    adapter=agent.adapter.spec,
                    cli=cli_version,
                    model=chat.model or "default",
                    mode=mode or agent.mode,
                    attempts=attempt,
                )
                turn = await chat.prompt(prompt)
                row.update(check(chat, turn))
                assert not turn.refused, f"the agent asked for more than the card: {turn.refused}"
                row["result"] = "pass"
                return
            except AssertionError as exc:
                row["result"] = f"fail: {str(exc).splitlines()[0][:200]}"
                if attempt == ATTEMPTS:
                    raise
            finally:
                await chat.close()
                assert list(cwd.iterdir()) == [], "the session folder must stay empty"

    return run_case


def _card_calls(chat: RealChat, turn: Turn) -> list[dict[str, Any]]:
    return [call for call in turn.tools.values() if chat.is_card_call(call)]


def _only_card_calls(chat: RealChat, turn: Turn) -> dict[str, Any]:
    """No tool but the card tool ran; the facts every prompt reports."""
    others = [
        str(call.get("title") or call.get("kind"))
        for call in turn.tools.values()
        if not chat.is_card_call(call)
    ]
    assert not others, f"other tools ran: {others}"
    return {
        "card_calls": len(_card_calls(chat, turn)),
        "asked_permission": bool(turn.card_requests),
        "stop": turn.stop_reason,
    }


def _shows_a_valid_card(chat: RealChat, turn: Turn) -> dict[str, Any]:
    facts = _only_card_calls(chat, turn)
    done = [call for call in _card_calls(chat, turn) if call.get("status") == "completed"]
    assert done, f"no show_card call completed: {[c.get('status') for c in turn.tools.values()]}"
    checked = check_show_card(chat.card_input(done[-1]))
    assert checked.ok, f"the final input does not pass the checker: {checked.errors}"
    assert ACCEPTED_TEXT in _result_text(done[-1])
    return facts


async def test_model_shows_a_valid_card(run: Callable[..., Awaitable[None]]) -> None:
    await run("card", CARD_PROMPT, _shows_a_valid_card)


@pytest.mark.parametrize("name", BLOCK_PROMPTS)
async def test_model_fills_in_the_block_that_fits(run: Callable[..., Awaitable[None]], name: str) -> None:
    prompt, wanted, in_text = BLOCK_PROMPTS[name]

    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        facts = _shows_a_valid_card(chat, turn)
        done = [call for call in _card_calls(chat, turn) if call.get("status") == "completed"]
        shown = chat.card_input(done[-1])
        blocks = {block["component"] for block in shown["card"]["components"]}
        assert blocks & wanted, f"none of {sorted(wanted)} in the card: {sorted(blocks)}"
        assert in_text in shown["text"].lower(), f"the text version is not complete: {shown['text']!r}"
        return {**facts, "blocks": ",".join(sorted(blocks))}

    await run(name, prompt, check)


@pytest.mark.parametrize("name", UNASKED_CARD_PROMPTS)
async def test_model_shows_a_card_without_being_asked(
    run: Callable[..., Awaitable[None]], name: str
) -> None:
    await run(f"unasked: {name}", UNASKED_CARD_PROMPTS[name], _shows_a_valid_card)


async def test_unknown_block_comes_back_as_an_error(run: Callable[..., Awaitable[None]]) -> None:
    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        facts = _only_card_calls(chat, turn)
        calls = _card_calls(chat, turn)
        rejected = [_result_text(call) for call in calls if call.get("status") == "failed"]
        assert rejected, f"no show_card call failed: {[call.get('status') for call in calls]}"
        assert REJECTED_TEXT in rejected[0] and "unknown block" in rejected[0], rejected[0][:300]
        return facts

    await run("unknown block", BAD_BLOCK_PROMPT, check)


@pytest.mark.parametrize("name", NO_CARD_PROMPTS)
async def test_simple_question_gets_no_card(run: Callable[..., Awaitable[None]], name: str) -> None:
    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        assert turn.answer.strip(), "no answer text"
        facts = _only_card_calls(chat, turn)
        assert not facts["card_calls"], "a card for a simple question"
        return facts

    await run(name, NO_CARD_PROMPTS[name], check)


async def test_claude_plan_mode_is_reported(run: Callable[..., Awaitable[None]], launch: Any) -> None:
    """Claude Code does not document what plan mode does with an MCP tool:
    the row says whether the card call ran. Plan mode has tools of its own,
    so other tool calls are listed, not refused."""
    if launch[0].kind != "claude":
        pytest.skip("plan mode is Claude Code's")

    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        statuses = [str(call.get("status")) for call in _card_calls(chat, turn)]
        others = [str(call.get("title")) for call in turn.tools.values() if not chat.is_card_call(call)]
        return {
            "card_calls": len(statuses),
            "card_status": ",".join(statuses) or "none",
            "asked_permission": bool(turn.card_requests),
            "other_tools": ",".join(others) or "none",
            "stop": turn.stop_reason,
        }

    await run("card in plan mode", CARD_PROMPT, check, mode="plan")
