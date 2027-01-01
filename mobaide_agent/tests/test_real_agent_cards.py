"""The ``show_card`` tool with the real agents: Claude Code, Codex, Cursor,
Antigravity, GitHub Copilot, OpenCode, Pi and Junie.

Opt-in: skipped unless ``MOBAIDE_REAL_AGENT_TESTS=1``. The run uses the
logins of this PC and spends a few small model requests:

    cd mobaide_agent
    MOBAIDE_REAL_AGENT_TESTS=1 python -m pytest tests/test_real_agent_cards.py -s

It drives the pinned ACP adapters, the ACP server of the CLI itself, or the Pi
bridge (:mod:`mobaide.acp.rpc`). It lends the tool, reads the calls and answers the
permission requests the way a chat session does (:mod:`mobaide.acp.cards`).
The checks are on structure only: what a model writes varies, so each prompt
may run twice. ``-s`` prints the report (model, versions and one line per
prompt); ``MOBAIDE_REAL_AGENT_REPORT=<file>`` also writes it as JSON.

``MOBAIDE_REAL_AGENT_<KIND>_MODEL`` (``CODEX``, ``CURSOR``, ...) picks another
model. With ``MOBAIDE_REAL_AGENT_REPO=<git folder>`` it also counts how often each
agent adds a card without being asked in a clone of that repository
(``MOBAIDE_REAL_AGENT_RUNS`` runs per prompt, 3 by default). The project's own
instructions and files lower that number. It is for the report: no number fails.

What keeps the run harmless:

* the prompts ask for public facts only: no files, commands or web access;
* the session folder is a new empty folder (or a new clone), and it must be
  unchanged after;
* ``HOME``, the agents' settings and the installed Mobaide are not changed.
  The adapters install into a folder of their own
  (``MOBAIDE_REAL_AGENT_ADAPTERS_DIR``, by default under the temp folder).
  Cursor and Copilot work on a copy of their settings. The agents keep their
  usual records of the test sessions (Antigravity lists its conversations);
* Claude Code runs without its tools that write, run or fetch, with a low
  turn limit and its cheapest model; Codex runs in its read-only mode; Pi,
  which never asks, runs without its tools that write or run anything; the
  others ask before they do (OpenCode gets rules for that; Junie does not ask
  while the Brave mode that the user saved is on);
* the test answers each permission request itself: it allows what a chat
  session allows without the user, ``show_card`` of its own server, and
  refuses the rest. Any other request or tool call fails the test. Junie also
  asks before a card that the tool will refuse: the test allows it once, as
  the user can.

Junie needs an account or a key that offers it a model over ACP.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from mobaide.acp import normalize as nz
from mobaide.acp import pi_bridge
from mobaide.acp.agents import (
    CLAUDE_ADAPTER,
    CODEX_ADAPTER,
    CURSOR_CLIENT_META,
    PI_BRIDGE_SCRIPT,
    CardStarter,
    OpenCodeChatSpec,
    PiChatSpec,
)
from mobaide.acp.cards import calls as card_calls
from mobaide.acp.cards import forms, lend
from mobaide.acp.cards.checker import check_show_card
from mobaide.acp.cards.leftovers import remove_card_folder
from mobaide.acp.cards.server import ACCEPTED_TEXT, REJECTED_TEXT
from mobaide.acp.fake_agent import COPILOT_MODE_PREFIX
from mobaide.acp.install import AdapterInstaller, NpmAdapter
from mobaide.acp.presence import default_app_data_dir
from mobaide.acp.rpc import ERR_METHOD_NOT_FOUND, AcpConnection, AcpRpcError
from mobaide.acp.wake import COPILOT_USER_CLIENT_META, OPENCODE_CLIENT_META
from mobaide.core.cli_launcher import shim_safe_argv

ENABLE_ENV = "MOBAIDE_REAL_AGENT_TESTS"
ADAPTERS_DIR_ENV = "MOBAIDE_REAL_AGENT_ADAPTERS_DIR"
REPORT_ENV = "MOBAIDE_REAL_AGENT_REPORT"
REPO_ENV = "MOBAIDE_REAL_AGENT_REPO"
RUNS_ENV = "MOBAIDE_REAL_AGENT_RUNS"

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
# leave it alone. A user does not know that cards have to be asked for. Not
# every agent does (``RealAgent.adds_cards``).
UNASKED_CARD_PROMPTS = {
    "results": (
        "My unit test run just ended: 128 passed, 2 failed (test_login and test_logout), "
        "3 skipped, in 41 seconds. Give me a summary of the run."
    ),
    "options": (
        "Suggest three names for a command line tool that renames photos by date. I will pick one."
    ),
}
# The prompt, and a word that a real answer to it has (an agent out of quota
# answers with a text of its own).
NO_CARD_PROMPTS = {
    "plain question": ("What is 2 + 2? Answer in one sentence.", "4"),
    "explanation": ("What does git rebase do? Explain it in a short paragraph.", "commit"),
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


# What OpenCode must ask for, also when the user's own rules allow it: the
# action names of OpenCode 2 and of OpenCode 1.
OPENCODE_ASKS = ("shell", "edit", "subagent", "webfetch", "websearch")
OPENCODE_1_ASKS = ("bash", "edit", "task", "webfetch", "websearch")
# Pi's default tools that do more than read. ``--tools`` with the read-only ones
# would take the lent tool away from the model.
PI_CHANGING_TOOLS = "bash,edit,write"


class _OnPath:
    """Finds the CLI that this run drives: the launchers' own lookup is pinned
    for every test."""

    def __init__(self, cli: str) -> None:
        self._cli = cli

    def resolve_binary(self) -> str:
        path = shutil.which(self._cli)
        assert path is not None
        return path


def _opencode_start(server: dict[str, Any], env: dict[str, str]) -> lend.CardStart | None:
    """The start of a chat, with the rules above in the same inline config."""
    start = OpenCodeChatSpec(_OnPath("opencode"))._card_start(server, env)
    if start is None:
        return None
    config = json.loads(start.env.get("OPENCODE_CONFIG_CONTENT") or "{}")
    if start.named:
        config["permission"] = dict.fromkeys(OPENCODE_1_ASKS, "ask")
    else:
        asks = [{"action": action, "resource": "*", "effect": "ask"} for action in OPENCODE_ASKS]
        config["permissions"] = [*config.get("permissions", []), *asks]
    return replace(start, env={**start.env, "OPENCODE_CONFIG_CONTENT": json.dumps(config)})


def _pi_start(server: dict[str, Any], env: dict[str, str]) -> lend.CardStart | None:
    return PiChatSpec(_OnPath("pi"))._card_start(server, env)


@dataclass(frozen=True)
class RealAgent:
    kind: str
    form: forms.CardForm
    cli: str
    # The mode that asks before anything that is not read-only; "" for an
    # agent without modes.
    mode: str
    # The model to use when the agent offers it, else the saved one.
    # ``MOBAIDE_REAL_AGENT_<KIND>_MODEL`` names another.
    model: str = ""
    # ``clientCapabilities._meta`` of a chat session.
    client_meta: Mapping[str, Any] = field(default_factory=dict)
    # The npm package that speaks ACP for the CLI, and the variable that
    # names the CLI to it, as in the chat specs.
    adapter: NpmAdapter | None = None
    cli_env: str = ""
    # Without an adapter: the arguments that start the CLI's own ACP server,
    # and the command of a bridge that goes before the CLI.
    args: tuple[str, ...] = ()
    bridge: tuple[str, ...] = ()
    card_args: Callable[[str], list[str]] | None = None
    card_start: CardStarter | None = None
    # The server works in its process folder, not in that of ``session/new``.
    runs_in_folder: bool = False
    # Variable, folder under HOME and file of the settings to run on a copy of.
    own_settings: tuple[str, str, str] | None = None
    # Settings files under HOME that must not name the lent server.
    settings: tuple[str, ...] = ()
    # What the agent reports as the result of an accepted card, and one of the
    # texts for a refused one; None when it reports neither.
    accepted: str | None = ACCEPTED_TEXT
    rejected: tuple[str, ...] | None = (REJECTED_TEXT,)
    # The agent's own tool that loads the lent one, which may run before it.
    finder: str | None = None
    # A card must come without being asked for; else the report only says so.
    adds_cards: bool = False
    # A chat asks the user before a card call that the tool will refuse.
    asks_before_refused_card: bool = False


AGENTS = {
    agent.kind: agent
    for agent in (
        RealAgent(
            "claude",
            forms.CLAUDE,
            "claude",
            "default",
            # The cheapest model that Claude Code offers.
            model="haiku",
            adapter=CLAUDE_ADAPTER,
            cli_env="CLAUDE_CODE_EXECUTABLE",
            settings=(".claude.json", ".claude/settings.json"),
            adds_cards=True,
        ),
        RealAgent(
            "codex",
            forms.CODEX,
            "codex",
            "read-only",
            adapter=CODEX_ADAPTER,
            cli_env="CODEX_PATH",
            settings=(".codex/config.toml",),
            adds_cards=True,
        ),
        RealAgent(
            "cursor",
            forms.CURSOR,
            "cursor-agent",
            "agent",
            # Cursor's own choice: a free plan refuses a named model.
            model="default",
            client_meta=CURSOR_CLIENT_META,
            args=("acp",),
            runs_in_folder=True,
            own_settings=("CURSOR_CONFIG_DIR", ".cursor", "cli-config.json"),
            settings=(".cursor/cli-config.json", ".cursor/mcp.json"),
            accepted=None,
            rejected=None,
        ),
        RealAgent(
            "antigravity",
            forms.ANTIGRAVITY,
            "agy",
            "default",
            args=("acp",),
            runs_in_folder=True,
            settings=(".gemini/antigravity-cli/settings.json", ".gemini/config/mcp_config.json"),
            # agy checks the input against the tool's schema itself.
            rejected=("invalid arguments",),
        ),
        RealAgent(
            "copilot",
            forms.COPILOT,
            "copilot",
            COPILOT_MODE_PREFIX + "agent",
            client_meta=COPILOT_USER_CLIENT_META,
            args=("--acp",),
            card_args=lend.copilot_allow_args,
            own_settings=("COPILOT_HOME", ".copilot", "config.json"),
            settings=(".copilot/config.json", ".copilot/mcp-config.json"),
            finder="tool_search_tool",
        ),
        RealAgent(
            "opencode",
            forms.OPENCODE,
            "opencode",
            "build",
            client_meta=OPENCODE_CLIENT_META,
            args=("acp",),
            card_start=_opencode_start,
            settings=(".config/opencode/opencode.json", ".config/opencode/opencode.jsonc"),
            # OpenCode 2 checks the input against the tool's schema itself.
            rejected=("Invalid arguments for tool", REJECTED_TEXT),
        ),
        RealAgent(
            "pi",
            forms.PI,
            "pi",
            "",
            args=(pi_bridge.SESSION_OPTIONS_SEPARATOR, "--exclude-tools", PI_CHANGING_TOOLS),
            bridge=(sys.executable, "-I", PI_BRIDGE_SCRIPT),
            card_start=_pi_start,
            settings=(".pi/agent/settings.json", ".pi/agent/mcp.json"),
            # Pi checks the input against the tool's schema itself.
            rejected=("Validation failed for tool", REJECTED_TEXT),
        ),
        RealAgent(
            "junie",
            forms.JUNIE,
            "junie",
            # Its option of the category "mode" is Brave mode, which Junie
            # would save for every session of the user.
            "",
            args=("--acp=true",),
            settings=(
                ".junie/config.json",
                ".junie/settings.json",
                ".junie/allowlist.json",
                ".junie/mcp/mcp.json",
            ),
            # It ends each call with a summary, also a refused one.
            accepted=None,
            rejected=None,
            asks_before_refused_card=True,
        ),
    )
}


@dataclass
class Turn:
    """What one prompt made the agent do."""

    stop_reason: str = ""
    answer: str = ""
    # Tool calls by id, each the merge of its updates.
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The ones of the lent card tool, with the input the model gave.
    cards: dict[str, forms.CardCall] = field(default_factory=dict)
    # Tool call ids of the permission requests for the card tool.
    card_requests: list[str] = field(default_factory=list)
    # Requests the test refused: titles of permission requests, method names.
    refused: list[str] = field(default_factory=list)


def _model(agent: RealAgent) -> str:
    return os.environ.get(f"MOBAIDE_REAL_AGENT_{agent.kind.upper()}_MODEL") or agent.model


def _clean_env(agent: RealAgent, cli_path: str, node_dir: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _SESSION_ENV and not key.startswith(_SESSION_ENV_PREFIXES)
    }
    if agent.cli_env:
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
        return _text_of(content.get("content") or content.get("result") or content.get("message"))
    if isinstance(content, list):
        return "\n".join(part for part in map(_text_of, content) if part)
    return ""


def _result_text(call: dict[str, Any]) -> str:
    """What the tool answered: most agents send it as content, codex-acp only
    as ``rawOutput``, and so does Copilot for a refused call."""
    return _text_of(call.get("content")) or _text_of(call.get("rawOutput"))


class RealChat:
    """One ACP session of a real agent, with the card tool lent to it."""

    def __init__(self, agent: RealAgent, argv: list[str], env: dict[str, str], cwd: Path) -> None:
        self.agent = agent
        self.cwd = cwd
        # The Mobaide session id of a real chat is such a short hex id.
        self.server = lend.stdio_server(os.urandom(6).hex())
        self.server_name: str = self.server["name"]
        if agent.card_args is not None:
            argv = [*argv, *agent.card_args(self.server_name)]
        self._named = True
        if agent.card_start is not None:
            start = agent.card_start(self.server, env)
            assert start is not None, f"this {agent.cli}, or its settings, cannot take the card tool"
            env, self._named = start.env, start.named
        self.agent_info: dict[str, Any] = {}
        self.config: list[dict[str, Any]] = []
        self.model = ""
        self._session_id = ""
        self._turn = Turn()
        self._conn = AcpConnection(
            argv,
            cwd=str(cwd) if agent.runs_in_folder else os.path.expanduser("~"),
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
                "clientCapabilities": {"_meta": dict(self.agent.client_meta)} if self.agent.client_meta else {},
                "clientInfo": {"name": "mobaide-tests", "version": "0"},
            },
            INITIALIZE_TIMEOUT,
        )
        self.agent_info = dict(init.get("agentInfo") or {})
        servers = [self.server] if self._named else []
        params: dict[str, Any] = {"cwd": str(self.cwd), "mcpServers": servers}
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
        if mode or self.agent.mode:
            await self._set("mode", lambda _: mode or self.agent.mode, required=True)
        model = _model(self.agent)
        await self._set("model", lambda values: model if model in values else None)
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
        if self.agent.kind == "antigravity":
            remove_card_folder(default_app_data_dir(), self.server_name)

    def _on_notification(self, method: str, params: Any) -> None:
        update = params.get("update") if isinstance(params, dict) else None
        if method != "session/update" or not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self._turn.answer += _text_of(update.get("content"))
        elif kind in ("tool_call", "tool_call_update"):
            self._merge_tool(update)

    def _merge_tool(self, update: dict[str, Any]) -> None:
        tool_id = str(update.get("toolCallId"))
        call = self._turn.tools.setdefault(tool_id, {})
        call.update({key: value for key, value in update.items() if value is not None})
        card = card_calls.card_call(self.agent.form, update, self._turn.cards.get(tool_id))
        if card is not None and card.server == self.server_name:
            self._turn.cards[tool_id] = card

    async def _on_request(self, method: str, params: Any) -> Any:
        if method != "session/request_permission" or not isinstance(params, dict):
            self._turn.refused.append(method)
            raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method}")
        tool_call = params.get("toolCall") or {}
        tool_id = str(tool_call.get("toolCallId"))
        known = self._turn.cards.get(tool_id)
        self._merge_tool(tool_call)
        options = params.get("options") or []
        if self.agent.form.allows(params, self.server_name, known):
            self._turn.card_requests.append(tool_id)
            wanted = "allow_once"
        elif (
            self.agent.asks_before_refused_card
            and known is not None
            and known.server == self.server_name
            and not check_show_card(known.arguments).ok
        ):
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


class Launch(NamedTuple):
    agent: RealAgent
    argv: list[str]
    env: dict[str, str]
    cli_version: str
    # Settings files that must not name the lent server.
    settings: list[Path]


@pytest.fixture(params=sorted(AGENTS))
def launch(request: pytest.FixtureRequest) -> Iterator[Launch]:
    agent = AGENTS[request.param]
    cli_path = shutil.which(agent.cli)
    node = shutil.which("node")
    npm = shutil.which("npm")
    if cli_path is None or node is None or npm is None:
        pytest.skip(f"needs {agent.cli}, node and npm on PATH")
    env = _clean_env(agent, cli_path, os.path.dirname(node))
    if agent.adapter is not None:
        root = Path(
            os.environ.get(ADAPTERS_DIR_ENV)
            or Path(tempfile.gettempdir()) / "mobaide-real-agent-adapters"
        )
        argv = [node, str(AdapterInstaller(agent.adapter, root).install(npm, env))]
    else:
        argv = [*agent.bridge, *shim_safe_argv(cli_path, *agent.args)]
    settings = [Path.home() / name for name in agent.settings]
    with tempfile.TemporaryDirectory(prefix="mobaide-real-agent-") as own:
        if agent.own_settings is not None:
            variable, folder, name = agent.own_settings
            source = Path(env.get(variable) or Path.home() / folder) / name
            if source.exists():
                shutil.copy(source, own)
            env[variable] = own
            settings.append(Path(own) / name)
        yield Launch(agent, argv, env, _cli_version(cli_path), settings)


Check = Callable[[RealChat, Turn], dict[str, Any]]


def _facts(launch: Launch, chat: RealChat) -> dict[str, str]:
    agent = launch.agent
    return {
        "adapter": agent.adapter.spec if agent.adapter is not None else "none",
        "cli": launch.cli_version,
        "model": chat.model or "default",
    }


def _check_settings(launch: Launch, chat: RealChat) -> None:
    named = [
        str(path)
        for path in launch.settings
        if path.exists() and chat.server_name in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert not named, f"the agent's settings name the lent server: {named}"


@pytest.fixture
def run(launch: Launch, tmp_path: Path) -> Callable[..., Awaitable[None]]:
    """Run one prompt in a new session, check it, and add a report row. A
    failed check gets one more try in another new session."""
    agent = launch.agent

    async def run_case(name: str, prompt: str, check: Check, *, mode: str | None = None) -> None:
        row: dict[str, Any] = {"agent": agent.kind, "prompt": name}
        _report.append(row)
        for attempt in range(1, ATTEMPTS + 1):
            cwd = tmp_path / f"work-{attempt}"
            cwd.mkdir()
            chat = RealChat(agent, launch.argv, launch.env, cwd)
            try:
                await chat.start(mode=mode)
                row.update(**_facts(launch, chat), mode=mode or agent.mode, attempts=attempt)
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
                _check_settings(launch, chat)
                assert list(cwd.iterdir()) == [], "the session folder must stay empty"

    return run_case


def _other_tools(turn: Turn) -> list[str]:
    return [
        str(call.get("title") or call.get("kind"))
        for tool_id, call in turn.tools.items()
        if tool_id not in turn.cards
    ]


def _only_card_calls(chat: RealChat, turn: Turn) -> dict[str, Any]:
    """No tool but the card tool ran; the facts every prompt reports."""
    others = [title for title in _other_tools(turn) if title != chat.agent.finder]
    assert not others, f"other tools ran: {others}"
    return {
        "card_calls": len(turn.cards),
        "asked_permission": bool(turn.card_requests),
        "stop": turn.stop_reason,
    }


def _shown_inputs(turn: Turn) -> list[Any]:
    """The inputs of the card calls that completed with a valid card."""
    return [
        card.arguments
        for tool_id, card in turn.cards.items()
        if turn.tools[tool_id].get("status") == "completed" and check_show_card(card.arguments).ok
    ]


def _shows_a_valid_card(chat: RealChat, turn: Turn) -> dict[str, Any]:
    facts = _only_card_calls(chat, turn)
    done = [tool_id for tool_id in turn.cards if turn.tools[tool_id].get("status") == "completed"]
    assert done, f"no show_card call completed: {[c.get('status') for c in turn.tools.values()]}"
    checked = check_show_card(turn.cards[done[-1]].arguments)
    assert checked.ok, f"the final input does not pass the checker: {checked.errors}"
    if chat.agent.accepted is not None:
        assert chat.agent.accepted in _result_text(turn.tools[done[-1]])
    return facts


async def test_model_shows_a_valid_card(run: Callable[..., Awaitable[None]]) -> None:
    await run("card", CARD_PROMPT, _shows_a_valid_card)


@pytest.mark.parametrize("name", BLOCK_PROMPTS)
async def test_model_fills_in_the_block_that_fits(run: Callable[..., Awaitable[None]], name: str) -> None:
    prompt, wanted, in_text = BLOCK_PROMPTS[name]

    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        facts = _shows_a_valid_card(chat, turn)
        shown = _shown_inputs(turn)[-1]
        blocks = {block["component"] for block in shown["card"]["components"]}
        assert blocks & wanted, f"none of {sorted(wanted)} in the card: {sorted(blocks)}"
        assert in_text in shown["text"].lower(), f"the text version is not complete: {shown['text']!r}"
        return {**facts, "blocks": ",".join(sorted(blocks))}

    await run(name, prompt, check)


@pytest.mark.parametrize("name", UNASKED_CARD_PROMPTS)
async def test_model_shows_a_card_without_being_asked(
    run: Callable[..., Awaitable[None]], name: str
) -> None:
    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        if chat.agent.adds_cards or turn.cards:
            return _shows_a_valid_card(chat, turn)
        return _only_card_calls(chat, turn)

    await run(f"unasked: {name}", UNASKED_CARD_PROMPTS[name], check)


@pytest.mark.skipif(not os.environ.get(REPO_ENV), reason=f"set {REPO_ENV} to a git folder")
@pytest.mark.parametrize("name", UNASKED_CARD_PROMPTS)
async def test_cards_without_being_asked_in_a_repository(
    launch: Launch, tmp_path: Path, name: str
) -> None:
    """How many runs in a clone of a real repository end with a valid card.
    The agent may look at the project first, as in a user's chat."""
    agent = launch.agent
    runs = int(os.environ.get(RUNS_ENV) or 3)
    row: dict[str, Any] = {"agent": agent.kind, "prompt": f"unasked in a repository: {name}"}
    _report.append(row)
    with_card = 0
    others: set[str] = set()
    for number in range(1, runs + 1):
        cwd = tmp_path / f"clone-{number}"
        subprocess.run(["git", "clone", "--quiet", os.environ[REPO_ENV], str(cwd)], check=True)
        chat = RealChat(agent, launch.argv, launch.env, cwd)
        try:
            await chat.start()
            turn = await chat.prompt(UNASKED_CARD_PROMPTS[name])
        finally:
            await chat.close()
            _check_settings(launch, chat)
        with_card += bool(_shown_inputs(turn))
        others.update(_other_tools(turn))
        row.update(
            **_facts(launch, chat),
            with_card=f"{with_card}/{number}",
            other_tools=",".join(sorted(others)) or "none",
        )
        changed = subprocess.run(
            ["git", "status", "--porcelain"], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout
        assert not changed, f"the agent changed the repository: {changed}"


async def test_unknown_block_comes_back_as_an_error(run: Callable[..., Awaitable[None]]) -> None:
    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        facts = _only_card_calls(chat, turn)
        refused = [
            tool_id for tool_id, card in turn.cards.items() if not check_show_card(card.arguments).ok
        ]
        assert refused, "no show_card call with an input that the checker refuses"
        call = turn.tools[refused[0]]
        if chat.agent.rejected is not None:
            assert call.get("status") == "failed", f"the refused call is {call.get('status')}"
            result = _result_text(call)
            assert any(text in result for text in chat.agent.rejected), result[:300]
        return facts

    await run("unknown block", BAD_BLOCK_PROMPT, check)


@pytest.mark.parametrize("name", NO_CARD_PROMPTS)
async def test_simple_question_gets_no_card(run: Callable[..., Awaitable[None]], name: str) -> None:
    prompt, word = NO_CARD_PROMPTS[name]

    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        assert word in turn.answer, f"not an answer: {turn.answer[:200]!r}"
        facts = _only_card_calls(chat, turn)
        assert not facts["card_calls"], "a card for a simple question"
        return facts

    await run(name, prompt, check)


async def test_claude_plan_mode_is_reported(run: Callable[..., Awaitable[None]], launch: Launch) -> None:
    """Claude Code does not document what plan mode does with an MCP tool:
    the row says whether the card call ran. Plan mode has tools of its own,
    so other tool calls are listed, not refused."""
    if launch.agent.kind != "claude":
        pytest.skip("plan mode is Claude Code's")

    def check(chat: RealChat, turn: Turn) -> dict[str, Any]:
        statuses = [str(turn.tools[tool_id].get("status")) for tool_id in turn.cards]
        return {
            "card_calls": len(statuses),
            "card_status": ",".join(statuses) or "none",
            "asked_permission": bool(turn.card_requests),
            "other_tools": ",".join(_other_tools(turn)) or "none",
            "stop": turn.stop_reason,
        }

    await run("card in plan mode", CARD_PROMPT, check, mode="plan")
