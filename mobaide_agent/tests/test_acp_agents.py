"""Tests for the ACP launch specs: which command starts the Claude, Codex,
Antigravity and GitHub Copilot chat agents (including the pinned install on
first use and the ``agy help acp`` probe with its cache), the create-session
options as ACP config intents (Antigravity's model name split into model and
thinking level), the launch plan (Codex's shared app-server included) and the
``capabilities.chat`` map."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mobaide.acp import agents, codex_bridge, pi_bridge
from mobaide.acp.agents import (
    CODEX_USER_CODE_PATTERN,
    COPILOT_USER_CODE_PATTERN,
    JUNIE_PLAN_REVIEW_PREFIX,
    AntigravityChatSpec,
    ChatAgentUnavailableError,
    ClaudeChatSpec,
    CodexChatSpec,
    ConfigIntent,
    CopilotChatSpec,
    CursorChatSpec,
    JunieChatSpec,
    OpenCodeChatSpec,
    PiChatSpec,
    antigravity_config_intents,
    antigravity_sign_in_methods,
    build_chat_agents,
    build_chat_capabilities,
    claude_config_intents,
    claude_sign_in_methods,
    codex_config_intents,
    codex_mode,
    codex_sign_in_methods,
    copilot_sign_in_methods,
    cursor_sign_in_methods,
    fake_agent_argv,
    fake_login_argv,
    pi_sign_in_methods,
    resolve_antigravity_config,
)
from mobaide.acp.cards import forms as card_forms
from mobaide.acp.fake_agent import CARD_FORM
from mobaide.acp.install import INSTALLED_MARKER
from mobaide.acp.trust import (
    AntigravityFolderTrust,
    CodexFolderTrust,
    CopilotFolderTrust,
    CursorFolderTrust,
    JunieFolderTrust,
    PiFolderTrust,
)
from mobaide.core.antigravity_auth import AntigravityKeyStore, fake_check_gemini_key
from mobaide.core.antigravity_launcher import AntigravityBinaryNotFoundError, AntigravityOptions
from mobaide.core.claude_launcher import (
    NO_AUTO_MEMORY_ENV,
    ClaudeBinaryNotFoundError,
    ClaudeLauncher,
    ClaudeOptions,
)
from mobaide.core import cli_launcher, codex_auth
from mobaide.core.cli_launcher import AdHocLaunch, LaunchSpec
from mobaide.core.codex_launcher import CodexBinaryNotFoundError, CodexOptions
from mobaide.core.copilot_launcher import (
    CopilotBinaryNotFoundError,
    CopilotLauncher,
    CopilotOptions,
)
from mobaide.core.cursor_launcher import CursorBinaryNotFoundError, CursorOptions
from mobaide.core.junie_launcher import JunieBinaryNotFoundError, JunieOptions
from mobaide.core.models import SessionConfig
from mobaide.core.opencode_launcher import OpenCodeBinaryNotFoundError, OpenCodeOptions
from mobaide.core.pi_launcher import PiBinaryNotFoundError, PiOptions
from mobaide.core.session_manager import SessionManager
from mobaide.core.workspaces_config import WorkspaceConfig
from tests.conftest import skip_if_not_linux
from tests.git_repo_support import init_repo, requires_git, run_git_sync
from tests.test_acp_install import fake_npm

PI_BRIDGE_ARGV = [
    sys.executable,
    "-I",
    pi_bridge.__file__,
    pi_bridge.STOP_GRACE_OPTION,
    str(pi_bridge.STOP_GRACE),
]


class FakeLauncher:
    """What a chat spec uses of a ``ClaudeLauncher``: four calls and its hook endpoint."""

    def __init__(
        self,
        binary: str | None = "/opt/claude/bin/claude",
        env: dict[str, str] | None = None,
        hook_endpoint: tuple[int, str] | None = None,
        code_mode_error: Exception | None = None,
        chat_code_mode: bool = False,
    ) -> None:
        self.binary = binary
        self.env = env or {}
        self.hook_endpoint = hook_endpoint
        self.code_mode_error = code_mode_error
        self.chat_code_mode = chat_code_mode
        self.built: list[tuple[object, ClaudeOptions, str | None]] = []
        self.code_mode_checks: list[tuple[object, bool]] = []
        self.chat_code_mode_asked: list[object] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise ClaudeBinaryNotFoundError(["/nowhere/claude"])
        return self.binary

    async def check_code_mode(self, target, *, chat: bool = False) -> None:
        self.code_mode_checks.append((target, chat))
        if self.code_mode_error is not None:
            raise self.code_mode_error

    async def chat_code_mode_known(self, target) -> bool:
        self.chat_code_mode_asked.append(target)
        return self.chat_code_mode

    async def build(self, target, options, session_id=None) -> LaunchSpec:
        self.built.append((target, options, session_id))
        return LaunchSpec(
            argv=["claude"],
            cwd=target.cwd,
            env={"PATH": "/usr/bin", "LAUNCHER": "1", **self.env},
            created_files=["/work/.mcp.json"],
        )


class FakeCodexLauncher:
    """The two ``CodexLauncher`` calls a chat spec makes."""

    def __init__(
        self, binary: str | None = "/opt/codex/bin/codex", env: dict[str, str] | None = None
    ) -> None:
        self.binary = binary
        self.env = env or {}
        self.require_auth: list[bool] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise CodexBinaryNotFoundError(["/nowhere/codex"])
        return self.binary

    async def build(self, target, options, session_id=None, *, require_auth=True) -> LaunchSpec:
        self.require_auth.append(require_auth)
        cwd = target.path if isinstance(target, WorkspaceConfig) else target.cwd
        return LaunchSpec(
            argv=["codex"], cwd=cwd, env={"PATH": "/usr/bin", "LAUNCHER": "1", **self.env}
        )


class FakeAgyLauncher:
    """The two ``AntigravityLauncher`` calls a chat spec makes."""

    def __init__(self, binary: str | None = "/opt/agy/bin/agy") -> None:
        self.binary = binary
        self.built: list[tuple[object, AntigravityOptions]] = []
        self.key_envs: list[bool] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise AntigravityBinaryNotFoundError(searched_paths=["PATH:agy"])
        return self.binary

    async def build(self, target, options, session_id=None, *, key_env=True) -> LaunchSpec:
        self.built.append((target, options))
        self.key_envs.append(key_env)
        cwd = target.path if isinstance(target, WorkspaceConfig) else target.cwd
        return LaunchSpec(argv=["agy"], cwd=cwd, env={"PATH": "/usr/bin", "LAUNCHER": "1"})


class FakeCopilotLauncher:
    """The three ``CopilotLauncher`` calls a chat spec makes."""

    def __init__(
        self, binary: str | None = "/opt/copilot/bin/copilot", env: dict[str, str] | None = None
    ) -> None:
        self.binary = binary
        self.env = env or {}
        self.resolved: list[tuple[object, CopilotOptions]] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise CopilotBinaryNotFoundError(searched_paths=["PATH:copilot"])
        return self.binary

    async def resolve_cwd(self, target, options) -> str:
        self.resolved.append((target, options))
        return target.path if isinstance(target, WorkspaceConfig) else target.cwd

    def build_env(self, target) -> dict[str, str]:
        return {"PATH": "/usr/bin", "LAUNCHER": "1", **self.env}


class FakeCursorLauncher:
    """The three ``CursorLauncher`` calls a chat spec makes."""

    def __init__(
        self, binary: str | None = "/opt/cursor/bin/cursor-agent", env: dict[str, str] | None = None
    ) -> None:
        self.binary = binary
        self.env = env or {}
        self.resolved: list[tuple[object, CursorOptions]] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise CursorBinaryNotFoundError(searched_paths=["PATH:cursor-agent"])
        return self.binary

    async def resolve_cwd(self, target, options) -> str:
        self.resolved.append((target, options))
        return target.path if isinstance(target, WorkspaceConfig) else target.cwd

    def build_env(self, target) -> dict[str, str]:
        return {"PATH": "/usr/bin", "LAUNCHER": "1", **self.env}


class FakeJunieLauncher:
    """The three ``JunieLauncher`` calls a chat spec makes."""

    def __init__(
        self, binary: str | None = "/opt/junie/bin/junie", env: dict[str, str] | None = None
    ) -> None:
        self.binary = binary
        self.env = env or {}
        self.resolved: list[tuple[object, JunieOptions]] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise JunieBinaryNotFoundError(searched_paths=["PATH:junie"])
        return self.binary

    async def resolve_cwd(self, target, options) -> str:
        self.resolved.append((target, options))
        return target.path if isinstance(target, WorkspaceConfig) else target.cwd

    def build_env(self, target) -> dict[str, str]:
        return {"PATH": "/usr/bin", "LAUNCHER": "1", **self.env}


class FakePiLauncher:
    """The ``PiLauncher`` calls a chat spec makes."""

    def __init__(
        self,
        binary: str | None = "/opt/pi/bin/pi",
        env: dict[str, str] | None = None,
        version_error: str | None = None,
    ) -> None:
        self.binary = binary
        self.env = env or {}
        self.version_error = version_error
        self.resolved: list[tuple[object, PiOptions]] = []
        self.version_checks: list[dict[str, str]] = []

    async def check_code_mode_version(self, env: dict[str, str]) -> None:
        self.version_checks.append(env)
        if self.version_error is not None:
            raise ValueError(self.version_error)

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise PiBinaryNotFoundError(searched_paths=["PATH:pi"])
        return self.binary

    async def resolve_cwd(self, target, options) -> str:
        self.resolved.append((target, options))
        return target.path if isinstance(target, WorkspaceConfig) else target.cwd

    def build_env(self, target) -> dict[str, str]:
        return {"PATH": "/usr/bin", "LAUNCHER": "1", **self.env}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        agents.CLAUDE_ACP_COMMAND_ENV,
        agents.CODEX_ACP_COMMAND_ENV,
        agents.ANTIGRAVITY_ACP_COMMAND_ENV,
        agents.COPILOT_ACP_COMMAND_ENV,
        agents.CURSOR_ACP_COMMAND_ENV,
        agents.PI_ACP_COMMAND_ENV,
        agents.REAL_IN_TEST_ENV,
        "CLAUDE_CODE_EXECUTABLE",
        agents.CLAUDE_ARTIFACT_ENV,
        "CODEX_PATH",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def bin_dir(tmp_path, monkeypatch) -> Path:
    """An empty PATH directory and no npm fallback locations."""
    directory = tmp_path / "bin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    monkeypatch.setattr(agents, "posix_npm_fallbacks", lambda _name: [])
    monkeypatch.setattr(agents, "windows_npm_fallbacks", lambda _name: [])
    return directory


def _install(directory: Path, name: str) -> str:
    path = directory / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def _installed_adapter(root: Path, adapter) -> Path:
    """A complete pinned install of ``adapter`` under ``root``; returns its entry."""
    base = root / adapter.folder_name
    package = base.joinpath("node_modules", *adapter.package.split("/"))
    (package / "dist").mkdir(parents=True)
    entry = package / "dist" / "index.js"
    entry.write_text("// adapter\n", encoding="utf-8")
    (package / "package.json").write_text(
        json.dumps({"bin": {adapter.bin_name: "dist/index.js"}}), encoding="utf-8"
    )
    (base / INSTALLED_MARKER).write_text(adapter.version, encoding="utf-8")
    return entry.resolve()


@pytest.fixture(autouse=True)
def _no_shared_codex(monkeypatch):
    """No Codex app-server answers unless a test says so (never the host's)."""
    monkeypatch.setattr(codex_bridge, "socket_reachable", lambda _path, timeout=1.0: False)


def _socket_answers(monkeypatch) -> list[str]:
    probed: list[str] = []

    def reachable(path: str, timeout: float = 1.0) -> bool:
        probed.append(path)
        return True

    monkeypatch.setattr(codex_bridge, "socket_reachable", reachable)
    return probed


class TestCommandResolution:

    def test_env_override_beats_test_mode(self, bin_dir, monkeypatch):
        monkeypatch.setenv(agents.CLAUDE_ACP_COMMAND_ENV, "env-adapter --y")
        spec = ClaudeChatSpec(FakeLauncher(), test_mode=True)

        assert spec.command() == ["env-adapter", "--y"]

    def test_test_mode_runs_the_fake_agent(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(), test_mode=True)

        argv = spec.command()

        assert argv[0] == sys.executable
        assert os.path.basename(argv[1]) == "fake_agent.py"
        assert os.path.isfile(argv[1])

    @skip_if_not_linux
    def test_real_flag_in_test_mode_resolves_the_real_adapter(self, bin_dir, monkeypatch):
        monkeypatch.setenv(agents.REAL_IN_TEST_ENV, "1")
        adapter = _install(bin_dir, agents.CLAUDE_ACP_BIN)
        spec = ClaudeChatSpec(FakeLauncher(), test_mode=True)

        assert spec.command() == [adapter]

    @skip_if_not_linux
    def test_adapter_on_path_is_preferred_over_the_pinned_install(self, bin_dir, tmp_path):
        adapter = _install(bin_dir, agents.CLAUDE_ACP_BIN)
        _install(bin_dir, "node")
        adapters = tmp_path / "adapters"
        _installed_adapter(adapters, agents.CLAUDE_ADAPTER)
        spec = ClaudeChatSpec(FakeLauncher(), adapters_dir=adapters)

        assert spec.command() == [adapter]

    @skip_if_not_linux
    def test_the_pinned_install_runs_with_node_not_npx(self, bin_dir, tmp_path):
        node = _install(bin_dir, "node")
        _install(bin_dir, "npx")
        adapters = tmp_path / "adapters"
        entry = _installed_adapter(adapters, agents.CLAUDE_ADAPTER)
        spec = ClaudeChatSpec(FakeLauncher(), adapters_dir=adapters)

        assert spec.command() == [node, str(entry)]
        assert spec.available() is True

    @skip_if_not_linux
    def test_node_and_npm_without_an_install_mean_install_on_first_use(self, bin_dir, tmp_path):
        _install(bin_dir, "node")
        _install(bin_dir, "npm")
        spec = ClaudeChatSpec(FakeLauncher(), adapters_dir=tmp_path / "adapters")

        assert spec.command() is None
        assert spec.available() is True

    @skip_if_not_linux
    def test_node_from_a_version_manager_off_path_is_found_past_a_bare_volta_shim(self, bin_dir, tmp_path, monkeypatch):
        home = tmp_path / "home"
        fnm_bin = home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin"
        fnm_bin.mkdir(parents=True)
        node = _install(fnm_bin, "node")
        npm = _install(fnm_bin, "npm")
        volta_bin = home / ".volta" / "bin"
        volta_bin.mkdir(parents=True)
        _install(volta_bin, "node")
        _install(volta_bin, "npm")
        monkeypatch.setattr(cli_launcher.Path, "home", classmethod(lambda cls: home))
        monkeypatch.setattr(
            agents,
            "posix_npm_fallbacks",
            lambda name: [p for p in cli_launcher.posix_npm_fallbacks(name) if p.startswith(str(home))],
        )
        spec = ClaudeChatSpec(FakeLauncher(), adapters_dir=tmp_path / "adapters")

        assert spec.available() is True
        assert spec._resolved().install_with == (npm, node)

    @skip_if_not_linux
    @pytest.mark.parametrize(
        ("tools", "with_adapters_dir"),
        [((), True), (("npx",), True), (("node",), True), (("node", "npm"), False)],
        ids=["nothing", "npx-only", "node-without-npm", "no-adapters-dir"],
    )
    def test_unavailable(self, bin_dir, tmp_path, tools, with_adapters_dir):
        for tool in tools:
            _install(bin_dir, tool)
        adapters = tmp_path / "adapters" if with_adapters_dir else None
        spec = ClaudeChatSpec(FakeLauncher(), adapters_dir=adapters)

        assert spec.command() is None
        assert spec.available() is False

    @skip_if_not_linux
    def test_resolution_is_cached_for_the_ttl(self, bin_dir, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(agents.time, "monotonic", lambda: now[0])
        spec = ClaudeChatSpec(FakeLauncher())
        assert spec.available() is False

        _install(bin_dir, agents.CLAUDE_ACP_BIN)
        now[0] += agents.AVAILABILITY_TTL - 1
        assert spec.available() is False

        now[0] += 2
        assert spec.available() is True


class TestPrepare:
    async def test_plan_carries_the_options_and_the_launcher_env(self, bin_dir):
        launcher = FakeLauncher()
        spec = ClaudeChatSpec(launcher, command_override="adapter")
        options = ClaudeOptions(
            skip_permissions=False,
            model="smart",
            append_system_prompt="Be brief.",
            initial_prompt="Run the tests",
            title="Tests",
        )

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), options)

        assert plan.argv == ["adapter"]
        assert plan.cwd == "/work"
        assert plan.env["LAUNCHER"] == "1"
        assert plan.env["CLAUDE_CODE_EXECUTABLE"] == "/opt/claude/bin/claude"
        assert plan.env["PATH"].split(os.pathsep)[0] == "/opt/claude/bin"
        assert plan.initial_config == [ConfigIntent("smart", category="model")]
        assert plan.system_prompt_append == "Be brief."
        assert plan.initial_prompt == "Run the tests"
        assert plan.title == "Tests"
        assert plan.created_files == ["/work/.mcp.json"]
        assert launcher.built[0][2] is None
        # No chat gets the card tool by itself; a Claude chat that gets it
        # names it in the Agent SDK's allowedTools.
        assert (plan.rich_answers, plan.sdk_allowed_tools) == (False, True)

    async def test_missing_claude_binary_leaves_the_adapter_default(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(binary=None), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert "CLAUDE_CODE_EXECUTABLE" not in plan.env

    async def test_plan_signs_in_with_the_host_claude(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert [(m.id, m.argv) for m in plan.sign_in] == [
            ("claude_ai", ["/opt/claude/bin/claude", "auth", "login", "--claudeai"]),
            ("console", ["/opt/claude/bin/claude", "auth", "login", "--console"]),
        ]
        assert plan.sign_in[0].env is not None and plan.sign_in[0].env["LAUNCHER"] == "1"

    async def test_without_claude_there_is_no_sign_in(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(binary=None), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert plan.sign_in == []

    async def test_host_claude_executable_is_not_overridden(self, bin_dir, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", "/custom/claude")
        spec = ClaudeChatSpec(FakeLauncher(), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert "CLAUDE_CODE_EXECUTABLE" not in plan.env

    async def test_windows_npm_shim_gives_the_adapter_its_claude_exe(
        self, bin_dir, tmp_path, monkeypatch
    ):
        # Node.js cannot spawn a batch file: every chat failed with EINVAL.
        monkeypatch.setattr(sys, "platform", "win32")
        shim = tmp_path / "npm" / "claude.cmd"
        exe = shim.parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ\x90\x00")
        spec = ClaudeChatSpec(FakeLauncher(binary=str(shim)), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert plan.env["CLAUDE_CODE_EXECUTABLE"] == str(exe)
        assert plan.env["PATH"].split(os.pathsep)[0] == str(shim.parent)
        assert all(str(shim) in method.argv for method in plan.sign_in)

    async def test_windows_batch_file_without_claude_exe_fails_before_the_launcher_builds(
        self, bin_dir, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(sys, "platform", "win32")
        shim = str(tmp_path / "claude.cmd")
        launcher = FakeLauncher(binary=shim)
        spec = ClaudeChatSpec(launcher, command_override="adapter")

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert shim in str(excinfo.value)
        assert "MOBAIDE_CLAUDE_BIN" in str(excinfo.value)
        assert launcher.built == []

    @pytest.mark.parametrize(
        ("spec_fields", "operator_value"),
        [({"command_override": "adapter"}, r"C:\custom\claude.exe"), ({"test_mode": True}, None)],
        ids=["operator-executable", "fake-agent"],
    )
    async def test_windows_batch_file_is_no_error_when_the_adapter_does_not_run_it(
        self, bin_dir, tmp_path, monkeypatch, spec_fields, operator_value
    ):
        monkeypatch.setattr(sys, "platform", "win32")
        if operator_value is not None:
            monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", operator_value)
        launcher = FakeLauncher(binary=str(tmp_path / "claude.cmd"))
        spec = ClaudeChatSpec(launcher, **spec_fields)

        await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert len(launcher.built) == 1

    async def test_plan_turns_on_claude_artifacts(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert plan.env[agents.CLAUDE_ARTIFACT_ENV] == "1"

    async def test_user_artifact_choice_is_kept(self, bin_dir):
        launcher = FakeLauncher()
        launcher.env[agents.CLAUDE_ARTIFACT_ENV] = "0"
        spec = ClaudeChatSpec(launcher, command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert plan.env[agents.CLAUDE_ARTIFACT_ENV] == "0"

    async def test_no_command_raises_unavailable(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher())

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert excinfo.value.kind == "claude"
        assert "Node.js" in str(excinfo.value)

    async def test_adapter_process_runs_from_home_not_from_the_workspace(self, bin_dir, tmp_path):
        spec = ClaudeChatSpec(FakeLauncher(), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), ClaudeOptions())

        assert plan.cwd == str(tmp_path)
        assert plan.process_cwd == os.path.expanduser("~")

    async def test_trust_gate_reads_the_config_dir_of_the_launch_env(
        self, bin_dir, tmp_path, monkeypatch
    ):
        workspace = tmp_path / "project"
        workspace.mkdir()
        launch_config = tmp_path / "launch-config"
        launch_config.mkdir()
        (launch_config / ".claude.json").write_text(
            json.dumps({"projects": {os.path.realpath(workspace): {"hasTrustDialogAccepted": True}}}),
            encoding="utf-8",
        )
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "host-config"))
        launcher = FakeLauncher(env={"CLAUDE_CONFIG_DIR": str(launch_config)})
        spec = ClaudeChatSpec(launcher, command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd=str(workspace)), ClaudeOptions())

        assert plan.trust is not None
        assert plan.trust.is_trusted() is True

    async def test_fake_agent_has_no_trust_gate(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert plan.trust is None

    @pytest.mark.parametrize(
        ("spec_fields", "port", "token"),
        [({"command_override": "adapter"}, 9001, "tok-1"), ({"test_mode": True}, None, None)],
        ids=["adapter", "fake-agent"],
    )
    async def test_plan_carries_the_hook_port_and_the_token_only_in_the_env(
        self, bin_dir, spec_fields, port, token
    ):
        # The CLI's hooks read the token from its environment: every local
        # user can read a process's arguments. The fake agent runs no Claude
        # Code, so nothing would send its hooks.
        spec = ClaudeChatSpec(FakeLauncher(hook_endpoint=(9001, "tok-1")), **spec_fields)

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())

        assert plan.hook_port == port
        assert plan.env.get("MOBAIDE_HOOK_TOKEN") == token
        assert not any("tok-1" in arg for arg in plan.argv)

    @pytest.mark.parametrize(("debug", "expected"), [(True, {"debug": True}), (False, {})])
    async def test_debug_logging_goes_to_the_adapter_as_an_sdk_option(
        self, bin_dir, debug, expected
    ):
        # The chat has no terminal: Claude Code writes the log to ~/.claude/debug/.
        spec = ClaudeChatSpec(FakeLauncher(), command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions(debug=debug))

        assert plan.claude_sdk_options == expected

    @pytest.mark.parametrize(("no_memory", "expected"), [(True, "1"), (False, None)])
    async def test_no_memory_turns_off_auto_memory_in_the_chat(
        self, bin_dir, tmp_path, monkeypatch, no_memory, expected
    ):
        # The real launcher: the chat must get the env a terminal session gets.
        monkeypatch.delenv(NO_AUTO_MEMORY_ENV, raising=False)
        spec = ClaudeChatSpec(ClaudeLauncher(), command_override="adapter")

        plan = await spec.prepare(
            AdHocLaunch(cwd=str(tmp_path)), ClaudeOptions(no_memory=no_memory)
        )

        assert plan.env.get(NO_AUTO_MEMORY_ENV) == expected
        assert "CLAUDE_NO_MEMORY" not in plan.env

    async def test_catalog_plan_runs_in_home_with_the_claude_preset(self, bin_dir):
        spec = ClaudeChatSpec(FakeLauncher(), command_override="adapter")

        plan = await spec.catalog_plan()

        assert plan.argv == ["adapter"]
        assert plan.cwd == os.path.expanduser("~")
        assert plan.env["ENABLE_PROMPT_CACHING_1H"] == "1"
        assert plan.initial_config == []


@skip_if_not_linux
class TestClaudeMinimumVersion:
    """The pinned adapter gives the chat's settings to Claude Code over stdin.
    An older Claude Code exits at the start, and the adapter's error then names
    a variable the user never set."""

    @staticmethod
    def _claude(tmp_path: Path, body: str) -> str:
        """A Claude Code that runs ``body`` for ``claude --version``."""
        path = tmp_path / "claude"
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return str(path)

    @pytest.mark.parametrize("installed", [True, False], ids=["installed", "first-use"])
    async def test_a_new_chat_on_an_older_claude_is_refused_before_the_worktree(
        self, bin_dir, tmp_path, installed
    ):
        _install(bin_dir, "node")
        _install(bin_dir, "npm")
        adapters = tmp_path / "adapters"
        if installed:
            _installed_adapter(adapters, agents.CLAUDE_ADAPTER)
        launcher = FakeLauncher(binary=self._claude(tmp_path, 'echo "2.1.326 (Claude Code)"'))
        spec = ClaudeChatSpec(launcher, adapters_dir=adapters)
        manager = SessionManager(chat_agents={"claude": spec})

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await manager.create_session(
                SessionConfig(
                    session_id="chat-1", command=[], cwd="/work", ui="chat",
                    claude_options=ClaudeOptions(worktree=True),
                )
            )

        message = str(excinfo.value)
        assert "2.1.326" in message
        assert "2.1.327" in message
        assert "claude update" in message
        assert "CLAUDE_CODE_EXECUTABLE" not in message
        assert launcher.built == []
        assert manager.list_sessions() == []

    @pytest.mark.parametrize(
        "body", ['echo "2.1.327 (Claude Code)"', "exit 1"], ids=["minimum", "unreadable"]
    )
    async def test_the_minimum_or_an_unreadable_version_starts(self, bin_dir, tmp_path, body):
        node = _install(bin_dir, "node")
        adapters = tmp_path / "adapters"
        entry = _installed_adapter(adapters, agents.CLAUDE_ADAPTER)
        spec = ClaudeChatSpec(
            FakeLauncher(binary=self._claude(tmp_path, body)), adapters_dir=adapters
        )

        spec.check_ready()
        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())
        plan.check_start()

        assert plan.argv == [node, str(entry)]

    async def test_an_open_chat_starts_once_the_claude_behind_a_wrapper_is_updated(
        self, bin_dir, tmp_path
    ):
        """A chat that comes back after an agent restart is prepared on an old
        Claude Code too, and refused only at its start: Restart then opens it.
        A Volta shim or a wrapper script stays as it is when the Claude Code
        behind it is updated: the user must not have to restart the agent."""
        _install(bin_dir, "node")
        adapters = tmp_path / "adapters"
        _installed_adapter(adapters, agents.CLAUDE_ADAPTER)
        behind = tmp_path / "versions"
        behind.mkdir()
        real = self._claude(behind, 'echo "2.1.326 (Claude Code)"')
        launcher = FakeLauncher(binary=self._claude(tmp_path, f'exec "{real}" "$@"'))
        spec = ClaudeChatSpec(launcher, adapters_dir=adapters)
        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())
        with pytest.raises(ChatAgentUnavailableError, match="2.1.326"):
            plan.check_start()

        self._claude(behind, 'echo "2.1.327 (Claude Code)"')

        plan.check_start()
        spec.check_ready()

    @pytest.mark.parametrize("own", ["adapter-command", "adapter-on-path", "claude-executable"])
    async def test_an_adapter_or_claude_of_the_users_own_is_not_checked(
        self, bin_dir, tmp_path, monkeypatch, own
    ):
        """The minimum is the pinned adapter's, and the version read is of the
        Claude Code the agent found: neither says anything about these."""
        _install(bin_dir, "node")
        adapters = tmp_path / "adapters"
        _installed_adapter(adapters, agents.CLAUDE_ADAPTER)
        if own == "adapter-command":
            monkeypatch.setenv(agents.CLAUDE_ACP_COMMAND_ENV, "my-adapter")
        elif own == "adapter-on-path":
            _install(bin_dir, agents.CLAUDE_ACP_BIN)
        else:
            monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", "/custom/claude")
        launcher = FakeLauncher(binary=self._claude(tmp_path, 'echo "2.1.326 (Claude Code)"'))
        spec = ClaudeChatSpec(launcher, adapters_dir=adapters)

        spec.check_ready()
        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions())
        plan.check_start()

        assert len(launcher.built) == 1


class TestClaudeConfigIntents:
    def test_plan_mode_wins_over_skip_permissions(self):
        intents = claude_config_intents(ClaudeOptions(plan_mode=True, skip_permissions=True))
        assert intents == [ConfigIntent("plan", category="mode", required=True)]

    def test_bypass_permissions_is_not_required(self):
        # Falling back to the agent's default asks more, never less.
        intents = claude_config_intents(ClaudeOptions(skip_permissions=True))
        assert intents[0].required is False

    def test_skip_permissions_means_bypass(self):
        intents = claude_config_intents(ClaudeOptions(skip_permissions=True))
        assert intents == [ConfigIntent("bypassPermissions", category="mode")]


    def test_model_effort_and_fast(self):
        intents = claude_config_intents(
            ClaudeOptions(skip_permissions=False, model="opus", effort="high", fast_mode=True)
        )
        assert intents == [
            ConfigIntent("opus", category="model"),
            ConfigIntent("high", category="thought_level"),
            ConfigIntent(True, option_id="fast"),
        ]

    def test_ultracode_keeps_effort(self):
        # Ultracode is a separate toggle that leaves the effort unchanged.
        intents = claude_config_intents(
            ClaudeOptions(skip_permissions=False, effort="high", ultracode=True)
        )
        assert intents == [
            ConfigIntent("high", category="thought_level"),
            ConfigIntent(True, option_id="ultracode"),
        ]


class _StubSpec:
    def __init__(self, available, resume=True, live=False, rich_answers=False):
        self._available = available
        self.supports_resume = resume
        self.live_sessions = live
        self.rich_answers = rich_answers

    def available(self):
        if isinstance(self._available, Exception):
            raise self._available
        return self._available


class TestCapabilitiesAndRegistry:
    def test_capabilities_list_only_runnable_agents(self):
        caps = build_chat_capabilities(
            {
                "claude": _StubSpec(True),
                "codex": _StubSpec(False),
                "broken": _StubSpec(RuntimeError("probe failed")),
                "other": _StubSpec(True, resume=False),
                "live": _StubSpec(True, live=True),
                "cards": _StubSpec(True, rich_answers=True),
            }
        )
        assert caps == {
            "claude": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
            "other": {"resume": False, "live": False, "code_mode": False, "rich_answers": False},
            "live": {"resume": True, "live": True, "code_mode": False, "rich_answers": False},
            "cards": {"resume": True, "live": False, "code_mode": False, "rich_answers": True},
        }

    def test_the_relay_switch_turns_rich_answers_off_for_every_kind(self):
        specs = {"claude": _StubSpec(True, rich_answers=True), "other": _StubSpec(True)}

        caps = build_chat_capabilities(specs, rich_answers=False)

        assert caps == {
            "claude": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
            "other": {"resume": True, "live": False, "code_mode": False, "rich_answers": False},
        }

    def test_capabilities_say_which_chats_honour_code_mode(self, bin_dir):
        """A client offers Code Mode in a kind's chat only on this flag."""
        specs = {
            "claude": ClaudeChatSpec(FakeLauncher(), command_override="claude-adapter"),
            "codex": CodexChatSpec(FakeCodexLauncher(), command_override="codex-adapter"),
            "opencode": OpenCodeChatSpec(
                FakeOpenCodeLauncher(), command_override="opencode-dev acp"
            ),
            "pi": PiChatSpec(FakePiLauncher(), command_override="pi-server"),
        }

        caps = build_chat_capabilities(specs)

        assert {kind: entry["code_mode"] for kind, entry in caps.items()} == {
            "claude": True,
            "codex": False,
            "opencode": True,
            "pi": True,
        }

    def test_registry_has_a_spec_per_chat_capable_launcher(self, tmp_path):
        assert build_chat_agents({"shell": object()}) == {}

        specs = build_chat_agents(
            {
                "claude": FakeLauncher(),
                "codex": FakeCodexLauncher(),
                "antigravity": FakeAgyLauncher(),
                "shell": object(),
            },
            test_mode=True,
            command_overrides={
                "claude": "custom --acp",
                "codex": "codex-adapter --x",
                "antigravity": "agy-dev acp",
            },
            antigravity_app_data_dir=tmp_path / "agy",
        )

        assert list(specs) == ["claude", "codex", "antigravity"]
        assert specs["claude"].command() == ["custom", "--acp"]
        assert specs["codex"].command() == ["codex-adapter", "--x"]
        assert specs["antigravity"].command() == ["agy-dev", "acp"]


class TestPinnedInstallOnFirstUse:
    @skip_if_not_linux
    async def test_prepare_leaves_the_install_to_the_session(self, bin_dir, tmp_path):
        node = _install(bin_dir, "node")
        fake_npm(bin_dir)
        adapters = tmp_path / "adapters"
        launcher = FakeCodexLauncher(
            env={"FAKE_NPM_LOG": str(tmp_path / "npm.log"), "FAKE_NPM_BIN_NAME": "codex-acp"}
        )
        spec = CodexChatSpec(launcher, adapters_dir=adapters)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert plan.argv == []
        assert plan.ensure_argv is not None
        assert not adapters.exists()

        argv = plan.ensure_argv()

        entry = adapters / agents.CODEX_ADAPTER.folder_name / "node_modules" / "@agentclientprotocol" / "codex-acp"
        assert argv == [node, str((entry / "dist" / "index.js").resolve())]
        # The next session starts at once.
        assert spec.command() == argv

    @skip_if_not_linux
    async def test_an_installed_adapter_needs_no_install_step(self, bin_dir, tmp_path):
        node = _install(bin_dir, "node")
        adapters = tmp_path / "adapters"
        entry = _installed_adapter(adapters, agents.CODEX_ADAPTER)
        spec = CodexChatSpec(FakeCodexLauncher(), adapters_dir=adapters)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert plan.argv == [node, str(entry)]
        assert plan.ensure_argv is None


class TestCodexConfigIntents:
    @pytest.mark.parametrize(
        ("options", "mode"),
        [
            (CodexOptions(full_auto=True, sandbox="read-only"), "agent-full-access"),
            (CodexOptions(sandbox="danger-full-access", approval="never"), "agent-full-access"),
            (CodexOptions(auto_review=True, sandbox="read-only"), "agent"),
            (
                CodexOptions(auto_review=True, sandbox="danger-full-access", approval="never"),
                "agent",
            ),
            (CodexOptions(sandbox="danger-full-access", approval="on-request"), "workspace-write"),
            (CodexOptions(sandbox="read-only", approval="never"), "read-only"),
            (CodexOptions(sandbox="workspace-write", approval="never"), "workspace-write"),
            (CodexOptions(sandbox="workspace-write", approval="on-request"), "workspace-write"),
            (CodexOptions(sandbox="workspace-write", approval="untrusted"), "workspace-write"),
        ],
        ids=[
            "full-auto-wins",
            "danger-never-ask",
            "auto-review",
            "auto-review-beats-danger-never-ask",
            "danger-still-asks",
            "read-only",
            "never-ask-in-workspace",
            "on-request",
            "untrusted",
        ],
    )
    def test_sandbox_and_approval_pick_the_mode(self, options, mode):
        assert codex_mode(options) == mode

    def test_model_and_reasoning_effort(self):
        intents = codex_config_intents(
            CodexOptions(model="gpt-5.6-terra", approval="on-request", reasoning_effort="xhigh")
        )

        assert intents == [
            ConfigIntent("workspace-write", category="mode", required=True),
            ConfigIntent("gpt-5.6-terra", category="model"),
            ConfigIntent("xhigh", category="thought_level"),
        ]


class TestCodexPrepare:
    async def test_plan_runs_the_host_codex_with_the_mapped_options(
        self, bin_dir, tmp_path, monkeypatch
    ):
        workspace = tmp_path / "project"
        workspace.mkdir()
        codex_home = tmp_path / "codex-home"
        codex_home.mkdir()
        (codex_home / "config.toml").write_text(
            f'[projects.{json.dumps(os.path.realpath(workspace))}]\ntrust_level = "trusted"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "host-codex-home"))
        launcher = FakeCodexLauncher(env={"CODEX_HOME": str(codex_home)})
        spec = CodexChatSpec(launcher, command_override="adapter")
        options = CodexOptions(
            model="gpt-5.6-terra",
            sandbox="read-only",
            approval="on-request",
            reasoning_effort="low",
            initial_prompt="Run the tests",
        )

        plan = await spec.prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == ["adapter"]
        assert plan.cwd == str(workspace)
        assert plan.process_cwd == os.path.expanduser("~")
        assert plan.env["LAUNCHER"] == "1"
        assert plan.env["CODEX_PATH"] == "/opt/codex/bin/codex"
        assert plan.env["PATH"].split(os.pathsep)[0] == "/opt/codex/bin"
        assert plan.env["INITIAL_AGENT_MODE"] == "read-only"
        assert plan.initial_config == [
            ConfigIntent("read-only", category="mode", required=True),
            ConfigIntent("gpt-5.6-terra", category="model"),
            ConfigIntent("low", category="thought_level"),
        ]
        assert plan.initial_prompt == "Run the tests"
        assert set(plan.error_hints) == {"Codex turn failed."}
        assert plan.shared_host is False
        assert isinstance(plan.trust, CodexFolderTrust)
        assert plan.trust.is_trusted() is True
        assert (plan.rich_answers, plan.sdk_allowed_tools) == (False, False)

    async def test_a_chat_is_built_without_the_sign_in_check(self, bin_dir, tmp_path):
        launcher = FakeCodexLauncher()
        spec = CodexChatSpec(launcher, command_override="adapter")

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert launcher.require_auth == [False]
        assert [m.id for m in plan.sign_in] == ["chatgpt", "api_key"]
        if sys.platform == "win32":
            assert plan.sign_in[0].argv == ["/opt/codex/bin/codex", "login", "--device-auth"]
        else:
            # Through the shared app-server while it runs: it never reads a
            # login that ``codex login`` saves next to it.
            assert plan.sign_in[0].argv == [
                sys.executable,
                "-I",
                agents.CODEX_BRIDGE_SCRIPT,
                "/opt/codex/bin/codex",
                "login",
                "--device-auth",
            ]

    async def test_missing_codex_binary_leaves_the_adapter_default(self, bin_dir, tmp_path, monkeypatch):
        _socket_answers(monkeypatch)
        spec = CodexChatSpec(
            FakeCodexLauncher(binary=None),
            command_override="adapter",
            adapters_dir=tmp_path / "adapters",
        )

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert "CODEX_PATH" not in plan.env
        assert plan.shared_host is False

    async def test_host_codex_path_is_kept_and_never_shared(self, bin_dir, tmp_path, monkeypatch):
        monkeypatch.setenv("CODEX_PATH", "/custom/codex")
        probed = _socket_answers(monkeypatch)
        spec = CodexChatSpec(
            FakeCodexLauncher(), command_override="adapter", adapters_dir=tmp_path / "adapters"
        )

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert "CODEX_PATH" not in plan.env
        assert plan.shared_host is False
        assert probed == []

    @skip_if_not_linux
    async def test_a_running_shared_app_server_is_joined_through_the_bridge(
        self, bin_dir, tmp_path, monkeypatch
    ):
        codex = tmp_path / "codex-bin" / "codex"
        codex.parent.mkdir()
        codex.write_text('#!/bin/sh\necho "real codex $*"\n', encoding="utf-8")
        codex.chmod(0o755)
        codex_home = tmp_path / "codex-home"
        probed = _socket_answers(monkeypatch)
        adapters = tmp_path / "adapters"
        launcher = FakeCodexLauncher(binary=str(codex), env={"CODEX_HOME": str(codex_home)})
        spec = CodexChatSpec(launcher, command_override="adapter", adapters_dir=adapters)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())
        again = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert plan.shared_host is True
        assert probed[0] == os.path.join(
            codex_home, "app-server-control", "app-server-control.sock"
        )
        wrapper = Path(plan.env["CODEX_PATH"])
        assert wrapper.parent == adapters
        assert again.env["CODEX_PATH"] == str(wrapper)
        assert os.listdir(adapters) == [wrapper.name]

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [str(wrapper), *args],
                env={"PATH": "/usr/bin:/bin", "CODEX_HOME": str(codex_home)},
                capture_output=True,
                text=True,
                timeout=30,
            )

        assert run("login", "status").stdout == "real codex login status\n"
        # Nothing listens in this test, so the bridge runs a private app-server.
        assert run("app-server").stdout == "real codex app-server\n"

    @pytest.mark.parametrize("case", ["conda-workspace", "no-adapters-dir", "fake-agent"])
    async def test_a_private_app_server_where_sharing_does_not_apply(
        self, bin_dir, tmp_path, monkeypatch, case
    ):
        _socket_answers(monkeypatch)
        adapters = tmp_path / "adapters"
        target = AdHocLaunch(cwd=str(tmp_path))
        if case == "conda-workspace":
            target = WorkspaceConfig(name="ml", path=str(tmp_path), conda_env="ml")
        spec = CodexChatSpec(
            FakeCodexLauncher(),
            command_override=None if case == "fake-agent" else "adapter",
            test_mode=case == "fake-agent",
            adapters_dir=None if case == "no-adapters-dir" else adapters,
        )

        plan = await spec.prepare(target, CodexOptions())

        assert plan.shared_host is False
        assert plan.env["CODEX_PATH"] == "/opt/codex/bin/codex"
        assert not adapters.exists()

    async def test_fake_agent_is_the_codex_flavor_without_a_trust_gate(self, bin_dir, tmp_path):
        spec = CodexChatSpec(FakeCodexLauncher(), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CodexOptions())

        assert plan.argv[-2:] == ["--flavor", "codex"]
        assert os.path.basename(plan.argv[1]) == "fake_agent.py"
        assert plan.trust is None
        assert spec.live_sessions is False
        assert plan.sign_in[0].argv == [*fake_login_argv("codex"), "--device"]


@pytest.fixture
def agy_bin(tmp_path) -> Path:
    """A file where the launcher finds ``agy`` (never run: the probe is faked)."""
    path = tmp_path / "agy-bin" / "agy"
    path.parent.mkdir()
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    return path


def _acp_probe(monkeypatch, *answers: bool | None) -> list[str]:
    """Stands in for ``agy help acp``: gives ``answers`` in turn (the last one
    repeats; None is a probe that could not run) and returns the binaries it
    was asked about."""
    probed: list[str] = []

    def supports(binary: str) -> bool | None:
        probed.append(binary)
        return answers[min(len(probed), len(answers)) - 1]

    monkeypatch.setattr(agents, "_agy_supports_acp", supports)
    return probed


class _ArrivalLock:
    """A lock that counts the threads that reached it, so a test can hold
    the probe until every caller waits on the lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._arrivals = threading.Condition()
        self.arrived = 0

    def __enter__(self) -> None:
        with self._arrivals:
            self.arrived += 1
            self._arrivals.notify_all()
        self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()

    def wait_for_arrivals(self, count: int, timeout: float) -> bool:
        with self._arrivals:
            return self._arrivals.wait_for(lambda: self.arrived >= count, timeout)


def _agy_spec(agy_bin: Path, tmp_path: Path, **kwargs) -> AntigravityChatSpec:
    return AntigravityChatSpec(
        FakeAgyLauncher(str(agy_bin)), app_data_dir=tmp_path / "agy-data", **kwargs
    )


class TestAntigravityCommand:


    def test_an_agy_with_the_acp_server_runs_agy_acp(self, agy_bin, tmp_path, monkeypatch):
        probed = _acp_probe(monkeypatch, True)
        spec = _agy_spec(agy_bin, tmp_path)

        assert spec.command() == [str(agy_bin), "acp"]
        assert spec.available() is True
        assert spec.uses_fake_agent() is False
        assert probed == [str(agy_bin)]

    def test_an_agy_without_the_acp_server_is_unavailable(self, agy_bin, tmp_path, monkeypatch):
        _acp_probe(monkeypatch, False)
        spec = _agy_spec(agy_bin, tmp_path)

        assert spec.command() is None
        assert spec.available() is False

    def test_no_agy_is_unavailable_without_a_probe(self, tmp_path, monkeypatch):
        probed = _acp_probe(monkeypatch, True)
        spec = AntigravityChatSpec(FakeAgyLauncher(binary=None), app_data_dir=tmp_path / "agy-data")

        assert spec.available() is False
        assert probed == []

    def test_the_probe_answer_is_kept_while_the_binary_is_the_same(
        self, agy_bin, tmp_path, monkeypatch
    ):
        now = [1000.0]
        monkeypatch.setattr(agents.time, "monotonic", lambda: now[0])
        probed = _acp_probe(monkeypatch, False, True)
        spec = _agy_spec(agy_bin, tmp_path)
        assert spec.available() is False

        now[0] += 100 * agents.AVAILABILITY_TTL

        assert spec.available() is False
        assert len(probed) == 1

    def test_a_probe_that_could_not_run_is_tried_again_after_the_ttl(
        self, agy_bin, tmp_path, monkeypatch
    ):
        now = [1000.0]
        monkeypatch.setattr(agents.time, "monotonic", lambda: now[0])
        probed = _acp_probe(monkeypatch, None, True)
        spec = _agy_spec(agy_bin, tmp_path)
        assert spec.available() is False

        now[0] += agents.AVAILABILITY_TTL - 1
        assert spec.available() is False
        assert len(probed) == 1

        now[0] += 2
        assert spec.available() is True
        assert len(probed) == 2

    def test_concurrent_checks_share_one_probe(self, agy_bin, tmp_path, monkeypatch):
        callers = 4
        spec = _agy_spec(agy_bin, tmp_path)
        gate = _ArrivalLock()
        spec._probe_lock = gate
        probed: list[str] = []

        def supports(binary: str) -> bool:
            probed.append(binary)
            # Answer only once every caller has missed the cache and waits.
            assert gate.wait_for_arrivals(callers, timeout=10)
            return True

        monkeypatch.setattr(agents, "_agy_supports_acp", supports)

        with ThreadPoolExecutor(callers) as pool:
            answers = list(pool.map(lambda _: spec.available(), range(callers)))

        assert answers == [True] * callers
        assert probed == [str(agy_bin)]

    def test_an_updated_agy_is_probed_again_at_once(self, agy_bin, tmp_path, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(agents.time, "monotonic", lambda: now[0])
        probed = _acp_probe(monkeypatch, False, True)
        spec = _agy_spec(agy_bin, tmp_path)
        assert spec.available() is False

        # ``agy update`` replaced the binary: a new mtime.
        mtime = agy_bin.stat().st_mtime
        os.utime(agy_bin, (mtime + 60, mtime + 60))

        assert spec.available() is True
        assert len(probed) == 2


@skip_if_not_linux
class TestAgyHelpAcpProbe:
    """``agy help acp`` against stand-in scripts, never the real ``agy``."""

    def _stub(self, tmp_path: Path, body: str) -> str:
        path = tmp_path / "agy"
        path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    def test_a_build_with_the_acp_server(self, tmp_path):
        agy = self._stub(tmp_path, 'if [ "$1" = help ] && [ "$2" = acp ]; then exit 0; fi\nexit 1\n')

        assert agents._agy_supports_acp(agy) is True

    def test_a_build_without_it(self, tmp_path):
        agy = self._stub(tmp_path, 'echo "unknown help topic: $2" >&2\nexit 1\n')

        assert agents._agy_supports_acp(agy) is False

    def test_a_binary_that_cannot_run(self, tmp_path):
        # Not an answer: the spec checks again later.
        assert agents._agy_supports_acp(str(tmp_path / "missing-agy")) is None


class TestAntigravityPrepare:
    async def test_plan_runs_agy_acp_in_the_session_folder(self, agy_bin, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        data = tmp_path / "agy-data"
        data.mkdir()
        (data / "settings.json").write_text(
            json.dumps({"trustedWorkspaces": [os.path.realpath(workspace)]}), encoding="utf-8"
        )
        launcher = FakeAgyLauncher(str(agy_bin))
        spec = AntigravityChatSpec(launcher, command_override="agy acp", app_data_dir=data)
        elsewhere = tmp_path / "elsewhere"
        options = AntigravityOptions(
            model="Gemini 3.8 Flash (High)",
            skip_permissions=True,
            add_dirs=("../shared", str(elsewhere), "~/notes"),
        )

        plan = await spec.prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == ["agy", "acp", "--dangerously-skip-permissions"]
        # The chat's key goes in ACP ``authenticate``, never in the env.
        assert launcher.key_envs == [False]
        assert plan.cwd == str(workspace)
        # ``agy acp`` works in its own working directory, whatever session/new says.
        assert plan.process_cwd == str(workspace)
        assert plan.env["LAUNCHER"] == "1"
        assert plan.initial_config == [ConfigIntent("Gemini 3.8 Flash (High)", category="model")]
        assert plan.additional_dirs == [
            os.path.normpath(tmp_path / "work" / "shared"),
            os.path.normpath(elsewhere),
            os.path.normpath(home / "notes"),
        ]
        assert plan.config_resolver is resolve_antigravity_config
        assert plan.presence is spec.presence
        assert isinstance(plan.trust, AntigravityFolderTrust)
        assert plan.trust.is_trusted() is True

    async def test_sandbox_is_an_agy_flag_and_no_model_sends_no_config(self, agy_bin, tmp_path):
        spec = _agy_spec(agy_bin, tmp_path, command_override="agy acp")

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), AntigravityOptions(sandbox=True))

        assert plan.argv == ["agy", "acp", "--sandbox"]
        assert plan.initial_config == []
        assert plan.additional_dirs == []

    async def test_flags_never_pile_up_on_the_probed_command(self, agy_bin, tmp_path, monkeypatch):
        _acp_probe(monkeypatch, True)
        spec = _agy_spec(agy_bin, tmp_path)
        options = AntigravityOptions(skip_permissions=True)

        await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), options)
        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), options)

        assert plan.argv == [str(agy_bin), "acp", "--dangerously-skip-permissions"]
        assert spec.command() == [str(agy_bin), "acp"]

    async def test_no_acp_server_fails_before_the_launcher_runs(self, agy_bin, tmp_path, monkeypatch):
        _acp_probe(monkeypatch, False)
        launcher = FakeAgyLauncher(str(agy_bin))
        spec = AntigravityChatSpec(launcher, app_data_dir=tmp_path / "agy-data")

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), AntigravityOptions())

        assert excinfo.value.kind == "antigravity"
        assert "agy update" in str(excinfo.value)
        # The launcher would have made a worktree for a session that never starts.
        assert launcher.built == []

    async def test_fake_agent_has_no_trust_gate_and_no_presence_lock(self, agy_bin, tmp_path):
        spec = _agy_spec(agy_bin, tmp_path, test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), AntigravityOptions(sandbox=True))

        assert plan.argv[-3:] == ["--flavor", "antigravity", "--sandbox"]
        assert plan.trust is None
        assert plan.presence is None
        assert [m.argv for m in plan.sign_in] == [fake_login_argv("antigravity")]

    async def test_the_card_folders_are_cleaned_where_agy_writes_them(self, agy_bin, tmp_path):
        """In the data folder of this agy, and never for the fake agent, which
        writes none: its folders are those of the user's own agy."""
        folder = tmp_path / "agy-data" / "mcp" / "mobaide_cards_0a1b2c"
        folder.mkdir(parents=True)
        target = AdHocLaunch(cwd=str(tmp_path))
        fake = _agy_spec(agy_bin, tmp_path, test_mode=True)
        real = _agy_spec(agy_bin, tmp_path, command_override="agy acp")
        os.utime(folder, (0, 0))

        fake.sweep_leftovers()
        assert (await fake.prepare(target, AntigravityOptions())).card_cleanup is None
        assert folder.is_dir()

        real.sweep_leftovers()
        assert not folder.exists()
        folder.mkdir()
        cleanup = (await real.prepare(target, AntigravityOptions())).card_cleanup
        assert cleanup is not None
        cleanup(folder.name)
        assert not folder.exists()

    async def test_plan_signs_in_with_the_agy_it_found(self, agy_bin, tmp_path):
        spec = _agy_spec(agy_bin, tmp_path, command_override="agy acp")

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), AntigravityOptions())

        assert [(m.id, m.argv) for m in plan.sign_in] == [
            ("google", [str(agy_bin), "acp", "--login"])
        ]
        assert plan.sign_in[0].reads_code is True


class FakeOpenCodeLauncher:
    """The three ``OpenCodeLauncher`` calls a chat spec makes."""

    def __init__(self, binary: str | None = "/opt/opencode/bin/opencode") -> None:
        self.binary = binary
        self.resolved: list[tuple[object, OpenCodeOptions]] = []

    def resolve_binary(self) -> str:
        if self.binary is None:
            raise OpenCodeBinaryNotFoundError(searched_paths=["PATH:opencode"])
        return self.binary

    def build_env(self, target) -> dict[str, str]:
        return {"PATH": "/usr/bin", "LAUNCHER": "1"}

    async def apply_code_mode(self, env, options) -> None:
        return None

    async def resolve_cwd(self, target, options) -> str:
        self.resolved.append((target, options))
        return target.path if isinstance(target, WorkspaceConfig) else target.cwd


class TestOpenCodePrepare:
    async def test_plan_runs_opencode_acp_from_home_for_the_session_folder(
        self, tmp_path, monkeypatch
    ):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        launcher = FakeOpenCodeLauncher()
        spec = OpenCodeChatSpec(launcher)
        options = OpenCodeOptions(auto_approve=True, initial_prompt="Fix the tests")

        plan = await spec.prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == ["/opt/opencode/bin/opencode", "acp"]
        assert plan.cwd == str(workspace)
        assert plan.process_cwd == str(home)
        assert plan.env["LAUNCHER"] == "1"
        assert plan.initial_prompt == "Fix the tests"
        # ``opencode acp`` has no ``--auto``: the chat session answers for it.
        assert plan.auto_approve is True
        assert "--auto" not in plan.argv
        # OpenCode asks for no folder trust and has no account to sign in to.
        assert plan.trust is None
        assert plan.sign_in == []
        assert plan.sign_in_hint == agents.OPENCODE_SIGN_IN_HINT
        assert launcher.resolved == [(AdHocLaunch(cwd=str(workspace)), options)]

    async def test_default_options_ask_before_each_permission(self, tmp_path, monkeypatch):
        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)
        spec = OpenCodeChatSpec(FakeOpenCodeLauncher())

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), OpenCodeOptions())

        assert plan.auto_approve is False
        assert plan.initial_prompt is None

    async def test_no_opencode_fails_before_a_worktree_can_be_made(self, tmp_path, monkeypatch):
        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)
        launcher = FakeOpenCodeLauncher(binary=None)
        spec = OpenCodeChatSpec(launcher)

        assert spec.available() is False
        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(
                WorkspaceConfig(name="p", path=str(tmp_path)), OpenCodeOptions(worktree=True)
            )

        assert excinfo.value.kind == "opencode"
        assert "opencode.ai" in str(excinfo.value)
        # ``resolve_cwd`` would have made a worktree for a session that never starts.
        assert launcher.resolved == []

    async def test_test_mode_runs_the_fake_agent_without_the_cli(self, tmp_path, monkeypatch):
        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)
        monkeypatch.delenv(agents.REAL_IN_TEST_ENV, raising=False)
        spec = OpenCodeChatSpec(FakeOpenCodeLauncher(binary=None), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), OpenCodeOptions())

        assert plan.argv[-2:] == ["--flavor", "opencode"]
        assert spec.uses_fake_agent() is True

    def test_registry_and_capabilities_carry_opencode(self, monkeypatch):
        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)
        found = build_chat_agents(
            {"opencode": FakeOpenCodeLauncher()},
            command_overrides={"opencode": "opencode-dev acp"},
        )
        missing = build_chat_agents({"opencode": FakeOpenCodeLauncher(binary=None)})

        assert found["opencode"].command() == ["opencode-dev", "acp"]
        # Stored sessions can be continued; a session open in the terminal UI
        # too is not kept in sync live.
        assert build_chat_capabilities(found) == {
            "opencode": {
                "resume": True, "live": False, "code_mode": True, "rich_answers": True,
            }
        }
        assert build_chat_capabilities(missing) == {}


class TestCopilotCommand:
    def test_copilot_runs_its_own_acp_server(self):
        spec = CopilotChatSpec(FakeCopilotLauncher())

        assert spec.command() == ["/opt/copilot/bin/copilot", "--acp"]
        assert spec.available() is True
        assert spec.uses_fake_agent() is False

    def test_no_copilot_is_unavailable(self):
        spec = CopilotChatSpec(FakeCopilotLauncher(binary=None))

        assert spec.command() is None
        assert spec.available() is False

    def test_the_registry_gives_copilot_its_command_override(self):
        specs = build_chat_agents(
            {"copilot": FakeCopilotLauncher(binary=None), "shell": object()},
            command_overrides={"copilot": "copilot-dev --acp"},
        )

        assert list(specs) == ["copilot"]
        assert specs["copilot"].kind == "copilot"
        assert specs["copilot"].command() == ["copilot-dev", "--acp"]


class TestCopilotPrepare:
    async def test_plan_runs_in_home_and_opens_the_session_folder(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        copilot_home = tmp_path / "copilot-home"
        copilot_home.mkdir()
        (copilot_home / "config.json").write_text(
            "// This file is managed automatically.\n"
            + json.dumps({"trustedFolders": [os.path.realpath(workspace)]}),
            encoding="utf-8",
        )
        launcher = FakeCopilotLauncher(env={"COPILOT_HOME": str(copilot_home)})
        spec = CopilotChatSpec(launcher)
        options = CopilotOptions(allow_all=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == ["/opt/copilot/bin/copilot", "--acp"]
        # The folder goes to Copilot in ``session/new``; the server runs in home.
        assert plan.cwd == str(workspace)
        assert plan.process_cwd == str(home)
        assert plan.env["LAUNCHER"] == "1"
        # ``allow_all`` is a config option of the session, never a launch flag.
        assert plan.initial_config == [ConfigIntent("on", option_id="allow_all")]
        assert plan.initial_prompt is None
        # The trust record is the one of the Copilot the launch env points to.
        assert isinstance(plan.trust, CopilotFolderTrust)
        assert plan.trust.is_trusted() is True
        assert [(m.id, m.argv) for m in plan.sign_in] == [
            ("github", ["/opt/copilot/bin/copilot", "login", "--device-code"])
        ]
        assert plan.sign_in[0].env["COPILOT_HOME"] == str(copilot_home)

    async def test_a_folder_copilot_does_not_trust_yet_gets_the_trust_gate(self, tmp_path):
        """``copilot --acp`` loads a folder's hooks and MCP servers without its
        own trust question, so the chat must ask first."""
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        launcher = FakeCopilotLauncher(env={"COPILOT_HOME": str(tmp_path / "copilot-home")})

        plan = await CopilotChatSpec(launcher).prepare(
            AdHocLaunch(cwd=str(workspace)), CopilotOptions()
        )

        assert isinstance(plan.trust, CopilotFolderTrust)
        assert plan.trust.is_trusted() is False
        assert plan.initial_config == []
        assert plan.initial_prompt is None

    async def test_no_copilot_fails_before_the_launcher_runs(self, tmp_path):
        launcher = FakeCopilotLauncher(binary=None)
        spec = CopilotChatSpec(launcher)

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CopilotOptions(worktree=True))

        assert excinfo.value.kind == "copilot"
        assert "npm install -g @github/copilot" in str(excinfo.value)
        # The launcher would have made a worktree for a session that never starts.
        assert launcher.resolved == []

    async def test_fake_agent_has_no_trust_gate_and_a_fake_device_login(self, tmp_path):
        spec = CopilotChatSpec(FakeCopilotLauncher(binary=None), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CopilotOptions(allow_all=True))

        assert plan.argv[-2:] == ["--flavor", "copilot"]
        assert plan.trust is None
        assert plan.initial_config == [ConfigIntent("on", option_id="allow_all")]
        assert [m.argv for m in plan.sign_in] == [[*fake_login_argv("copilot"), "--device"]]

    async def test_sandbox_adds_the_launch_flag_to_the_acp_server(self, tmp_path):
        spec = CopilotChatSpec(FakeCopilotLauncher())

        sandboxed = await spec.prepare(
            AdHocLaunch(cwd=str(tmp_path)), CopilotOptions(allow_all=True, sandbox=True)
        )
        plain = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CopilotOptions())

        assert sandboxed.argv == ["/opt/copilot/bin/copilot", "--acp", "--sandbox"]
        # The sandbox is a launch flag; ``allow_all`` stays a session config option.
        assert sandboxed.initial_config == [ConfigIntent("on", option_id="allow_all")]
        assert plain.argv == ["/opt/copilot/bin/copilot", "--acp"]
        # The stored-session list runs without the flag.
        assert (await spec.catalog_plan()).argv == ["/opt/copilot/bin/copilot", "--acp"]

    async def test_a_fusion_tier_adds_its_flags_only_to_the_chat_it_was_picked_for(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
        monkeypatch.setattr(cli_launcher, "cli_version", lambda _bin, _env=None: (1, 0, 124))
        spec = CopilotChatSpec(CopilotLauncher())
        target = AdHocLaunch(cwd=str(tmp_path))

        fusion = await spec.prepare(target, CopilotOptions(sandbox=True, fusion_tier="high"))
        plain = await spec.prepare(target, CopilotOptions())

        assert fusion.argv == [
            "copilot", "--acp", "--sandbox", "--model", "fusion", "--fusion-tier", "high",
        ]
        assert plain.argv == ["copilot", "--acp"]
        assert (await spec.catalog_plan()).argv == ["copilot", "--acp"]

    async def test_a_fusion_tier_on_an_old_copilot_fails_before_the_worktree(
        self, tmp_path, monkeypatch
    ):
        """The refused chat never starts, so nothing would clean up a worktree
        made for it."""

        class NoWorktrees:
            async def create_worktree(self, *_args, **_kwargs):
                raise AssertionError("made a worktree for a chat that never starts")

        monkeypatch.setattr(cli_launcher, "cli_version", lambda _bin, _env=None: (1, 0, 123))
        (tmp_path / ".git").mkdir()
        spec = CopilotChatSpec(CopilotLauncher(worktree_mgr=NoWorktrees()))

        with pytest.raises(ValueError, match="1.0.124 or later. This PC has 1.0.123"):
            await spec.prepare(
                WorkspaceConfig(name="app", path=str(tmp_path)),
                CopilotOptions(worktree=True, fusion_tier="standard"),
            )

    async def test_only_a_chat_a_user_starts_auto_approves_read_only_commands(self, tmp_path):
        """An Auto Scan chat runs unattended on untrusted issue text, so
        Copilot must keep asking there before ``cat`` or ``env``."""
        spec = CopilotChatSpec(FakeCopilotLauncher())
        target = AdHocLaunch(cwd=str(tmp_path))

        user = await spec.prepare(target, CopilotOptions())
        scan = await spec.prepare(target, CopilotOptions(auto_scan=True))
        user_again = await spec.prepare(target, CopilotOptions())

        user_meta = dict(user.client_meta["github.com/copilot"])
        assert user_meta.pop("approveReadOnlyShellCommands") is True
        # Both keep the events that background work depends on.
        assert user_meta["events"]
        assert scan.client_meta == {"github.com/copilot": user_meta}
        assert user_again.client_meta == user.client_meta

    @pytest.mark.parametrize(
        "make_spec",
        [
            pytest.param(
                lambda: CopilotChatSpec(FakeCopilotLauncher(), command_override="copilot-dev --acp"),
                id="command-override",
            ),
            pytest.param(
                lambda: CopilotChatSpec(FakeCopilotLauncher(binary=None), test_mode=True),
                id="fake-agent",
            ),
        ],
    )
    async def test_launch_flags_never_reach_a_fixed_command(
        self, tmp_path, monkeypatch, make_spec
    ):
        # The version of the installed Copilot says nothing about this command.
        monkeypatch.setattr(cli_launcher, "cli_version", lambda _bin, _env=None: (1, 0, 0))
        spec = make_spec()
        fixed = spec.command()

        plan = await spec.prepare(
            AdHocLaunch(cwd=str(tmp_path)), CopilotOptions(sandbox=True, fusion_tier="high")
        )

        assert plan.argv == fixed

    async def test_the_rule_for_the_card_tool_names_it_alone_and_not_for_an_operators_command(
        self, tmp_path
    ):
        """Copilot then runs that one tool without asking. The plan only holds
        the rule: the chat adds it when it lends the tool."""
        target = AdHocLaunch(cwd=str(tmp_path))

        own = await CopilotChatSpec(FakeCopilotLauncher()).prepare(target, CopilotOptions())
        operators = await CopilotChatSpec(
            FakeCopilotLauncher(), command_override="copilot-dev --acp"
        ).prepare(target, CopilotOptions())

        assert own.argv == ["/opt/copilot/bin/copilot", "--acp"]
        assert own.card_args is not None
        assert own.card_args("mobaide_cards_0a1b2c") == ["--allow-tool=mobaide_cards_0a1b2c(show_card)"]
        assert operators.card_args is None

    async def test_catalog_plan_finds_the_node_next_to_an_npm_copilot(self, bin_dir):
        """An npm install of Copilot is a Node script whose ``node`` sits next
        to it; without that folder on ``PATH`` the stored sessions do not list."""
        spec = CopilotChatSpec(FakeCopilotLauncher())

        plan = await spec.catalog_plan()

        assert plan.argv == ["/opt/copilot/bin/copilot", "--acp"]
        assert plan.env["PATH"].split(os.pathsep) == ["/opt/copilot/bin", str(bin_dir)]
        assert plan.cwd == os.path.expanduser("~")


class TestCursorCommand:
    def test_cursor_runs_its_own_acp_server(self):
        spec = CursorChatSpec(FakeCursorLauncher())

        assert spec.command() == ["/opt/cursor/bin/cursor-agent", "acp"]
        assert spec.available() is True
        assert spec.uses_fake_agent() is False

    def test_no_cursor_is_unavailable(self):
        spec = CursorChatSpec(FakeCursorLauncher(binary=None))

        assert spec.command() is None
        assert spec.available() is False

    def test_the_env_override_wins_over_the_installed_cursor(self, monkeypatch):
        monkeypatch.setenv(agents.CURSOR_ACP_COMMAND_ENV, "cursor-nightly acp")

        assert CursorChatSpec(FakeCursorLauncher()).command() == ["cursor-nightly", "acp"]

    def test_test_mode_runs_the_fake_agent_in_its_cursor_flavor(self):
        spec = CursorChatSpec(FakeCursorLauncher(), test_mode=True)

        assert spec.command() == fake_agent_argv("cursor")
        assert spec.uses_fake_agent() is True

    def test_the_registry_gives_cursor_its_command_override(self):
        specs = build_chat_agents(
            {"cursor": FakeCursorLauncher(binary=None), "shell": object()},
            command_overrides={"cursor": "cursor-dev acp"},
        )

        assert list(specs) == ["cursor"]
        assert specs["cursor"].kind == "cursor"
        assert specs["cursor"].display_name == "Cursor"
        assert specs["cursor"].command() == ["cursor-dev", "acp"]


class TestCursorPrepare:
    async def test_plan_runs_the_server_in_the_session_folder(self, tmp_path):
        """Cursor reads a folder's rules, hooks and MCP servers from its own
        working directory, not from ``session/new``."""
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        data_dir = tmp_path / "cursor-data"
        launcher = FakeCursorLauncher(env={"CURSOR_DATA_DIR": str(data_dir)})
        spec = CursorChatSpec(launcher)
        options = CursorOptions()

        plan = await spec.prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == ["/opt/cursor/bin/cursor-agent", "acp"]
        assert plan.cwd == str(workspace)
        assert plan.process_cwd == str(workspace)
        assert plan.env["LAUNCHER"] == "1"
        assert plan.initial_config == []
        assert plan.initial_prompt is None
        assert plan.auto_approve is False
        assert plan.client_meta == {"parameterizedModelPicker": True}
        # Cursor writes a tool title in Markdown: `pytest -q`, Edit `app.py`.
        assert plan.markdown_titles is True
        assert [(target.cwd, opts) for target, opts in launcher.resolved] == [
            (str(workspace), options)
        ]

    async def test_force_is_a_flag_of_the_program_before_its_acp_command(self, tmp_path):
        spec = CursorChatSpec(FakeCursorLauncher())

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CursorOptions(force=True))

        assert plan.argv == ["/opt/cursor/bin/cursor-agent", "--force", "acp"]
        # Cursor's own flag does the work: the chat accepts nothing for the user.
        assert plan.auto_approve is False

    async def test_force_with_an_operator_command_makes_the_chat_accept_the_requests(
        self, tmp_path
    ):
        """A command the operator set has no place for Cursor's flag."""
        spec = CursorChatSpec(FakeCursorLauncher(), command_override="cursor-dev acp")

        forced = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CursorOptions(force=True))
        asking = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CursorOptions())

        assert forced.argv == ["cursor-dev", "acp"]
        assert forced.auto_approve is True
        assert asking.argv == ["cursor-dev", "acp"]
        assert asking.auto_approve is False

    async def test_the_trust_record_is_the_one_of_the_cursor_the_launch_env_points_to(
        self, tmp_path
    ):
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        data_dir = tmp_path / "cursor-data"
        launcher = FakeCursorLauncher(env={"CURSOR_DATA_DIR": str(data_dir)})

        plan = await CursorChatSpec(launcher).prepare(
            AdHocLaunch(cwd=str(workspace)), CursorOptions()
        )

        # ``cursor-agent acp`` does not ask Cursor's trust question itself.
        assert isinstance(plan.trust, CursorFolderTrust)
        assert plan.trust.is_trusted() is False
        assert plan.trust.grant() is True
        (state_dir,) = (data_dir / "projects").iterdir()
        assert (state_dir / ".workspace-trusted").is_file()
        assert plan.trust.is_trusted() is True

    async def test_sign_in_is_the_login_of_the_same_cursor(self, tmp_path):
        launcher = FakeCursorLauncher(env={"CURSOR_DATA_DIR": str(tmp_path / "data")})

        plan = await CursorChatSpec(launcher).prepare(
            AdHocLaunch(cwd=str(tmp_path)), CursorOptions()
        )

        assert [(m.id, m.argv) for m in plan.sign_in] == [
            ("cursor", ["/opt/cursor/bin/cursor-agent", "login"])
        ]
        assert plan.sign_in[0].env["CURSOR_DATA_DIR"] == str(tmp_path / "data")
        assert plan.sign_in[0].env["NO_OPEN_BROWSER"] == "1"

    async def test_no_cursor_fails_before_the_launcher_runs(self, tmp_path):
        launcher = FakeCursorLauncher(binary=None)
        spec = CursorChatSpec(launcher)

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CursorOptions(worktree=True))

        assert excinfo.value.kind == "cursor"
        assert "curl https://cursor.com/install -fsS | bash" in str(excinfo.value)
        # The launcher would have made a worktree for a session that never starts.
        assert launcher.resolved == []

    async def test_fake_agent_has_no_trust_gate_and_a_fake_login(self, tmp_path):
        spec = CursorChatSpec(FakeCursorLauncher(binary=None), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CursorOptions())

        assert plan.argv == fake_agent_argv("cursor")
        assert plan.process_cwd == str(tmp_path)
        assert plan.trust is None
        assert plan.auto_approve is False
        assert plan.client_meta == {"parameterizedModelPicker": True}
        assert [m.argv for m in plan.sign_in] == [[*fake_login_argv("cursor"), "--device"]]
        assert plan.sign_in[0].env["NO_OPEN_BROWSER"] == "1"

    async def test_force_with_the_fake_agent_makes_the_chat_accept_the_requests(self, tmp_path):
        spec = CursorChatSpec(FakeCursorLauncher(), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), CursorOptions(force=True))

        assert plan.argv == fake_agent_argv("cursor")
        assert plan.auto_approve is True

    async def test_catalog_plan_runs_in_the_home_folder(self):
        spec = CursorChatSpec(FakeCursorLauncher())

        plan = await spec.catalog_plan()

        assert plan.argv == ["/opt/cursor/bin/cursor-agent", "acp"]
        assert plan.cwd == os.path.expanduser("~")
        assert plan.process_cwd == os.path.expanduser("~")

    async def test_catalog_plan_without_cursor_names_the_install_command(self):
        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await CursorChatSpec(FakeCursorLauncher(binary=None)).catalog_plan()

        assert excinfo.value.kind == "cursor"
        assert "cursor.com/install" in str(excinfo.value)


class TestJunieCommand:
    def test_junie_runs_its_own_acp_server(self):
        spec = JunieChatSpec(FakeJunieLauncher())

        assert spec.command() == ["/opt/junie/bin/junie", "--acp=true"]
        assert spec.available() is True
        assert spec.uses_fake_agent() is False

    def test_no_junie_is_unavailable(self):
        spec = JunieChatSpec(FakeJunieLauncher(binary=None))

        assert spec.command() is None
        assert spec.available() is False

    def test_test_mode_runs_the_fake_agent_in_its_junie_flavor(self):
        spec = JunieChatSpec(FakeJunieLauncher(), test_mode=True)

        assert spec.command() == fake_agent_argv("junie")
        assert spec.uses_fake_agent() is True

    async def test_the_registry_keeps_the_trusted_folders_in_the_state_folder(self, tmp_path):
        """The uninstall removes ``junie-trusted-folders.json`` from the prefix."""
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        specs = build_chat_agents(
            {"junie": FakeJunieLauncher(binary=None), "shell": object()},
            command_overrides={"junie": "junie-dev --acp=true"},
            state_dir=tmp_path / "prefix",
        )
        (tmp_path / "prefix").mkdir()

        assert list(specs) == ["junie"]
        assert specs["junie"].command() == ["junie-dev", "--acp=true"]
        plan = await specs["junie"].prepare(AdHocLaunch(cwd=str(workspace)), JunieOptions())
        assert plan.trust is not None and plan.trust.grant() is True
        assert [p.name for p in (tmp_path / "prefix").iterdir()] == ["junie-trusted-folders.json"]

    async def test_without_a_state_folder_trust_lasts_for_the_session(self, tmp_path):
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        specs = build_chat_agents({"junie": FakeJunieLauncher()})

        plan = await specs["junie"].prepare(AdHocLaunch(cwd=str(workspace)), JunieOptions())

        assert plan.trust is not None and plan.trust.grant() is False


class TestJuniePrepare:
    async def test_plan_runs_in_home_and_opens_the_session_folder(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        launcher = FakeJunieLauncher()
        options = JunieOptions()

        plan = await JunieChatSpec(launcher).prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == ["/opt/junie/bin/junie", "--acp=true"]
        # The folder goes to Junie in ``session/new``; the server runs in home.
        assert plan.cwd == str(workspace)
        assert plan.process_cwd == str(home)
        assert plan.env["LAUNCHER"] == "1"
        assert plan.initial_config == []
        assert plan.auto_approve is False
        # Junie signs in only on its own welcome screen in the terminal UI.
        assert plan.sign_in == []
        assert plan.sign_in_hint is not None
        assert set(plan.error_hints) == {"model_not_available"}
        assert [(target.cwd, opts) for target, opts in launcher.resolved] == [
            (str(workspace), options)
        ]

    async def test_plan_mode_is_junie_s_mode_option_and_must_be_set(self, tmp_path):
        """``--plan`` applies only to the terminal UI; the chat sets the mode,
        and never starts without it."""
        plan = await JunieChatSpec(FakeJunieLauncher()).prepare(
            AdHocLaunch(cwd=str(tmp_path)), JunieOptions(plan_mode=True)
        )

        assert plan.argv == ["/opt/junie/bin/junie", "--acp=true"]
        assert plan.initial_config == [ConfigIntent("plan", option_id="mode", required=True)]

    async def test_brave_is_a_flag_of_this_process_only(self, tmp_path):
        """Junie's ``brave_mode`` option would change its saved setting for
        every later session."""
        plan = await JunieChatSpec(FakeJunieLauncher()).prepare(
            AdHocLaunch(cwd=str(tmp_path)), JunieOptions(brave=True)
        )

        assert plan.argv == ["/opt/junie/bin/junie", "--acp=true", "--brave"]
        assert plan.initial_config == []
        # Junie's own flag does the work: the chat accepts nothing for the user.
        assert plan.auto_approve is False

    async def test_brave_with_an_operator_command_makes_the_chat_accept_the_requests(
        self, tmp_path
    ):
        """A command the operator set has no place for Junie's flag."""
        spec = JunieChatSpec(FakeJunieLauncher(), command_override="junie-dev --acp=true")

        brave = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), JunieOptions(brave=True))
        asking = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), JunieOptions())

        assert brave.argv == ["junie-dev", "--acp=true"]
        assert brave.auto_approve is True
        # Except "Implement this plan?", which stays the user's own choice.
        assert brave.decision_tool_prefixes == (JUNIE_PLAN_REVIEW_PREFIX,)
        assert asking.argv == ["junie-dev", "--acp=true"]
        assert asking.auto_approve is False

    async def test_brave_with_the_fake_agent_has_no_trust_gate_and_accepts_the_requests(
        self, tmp_path
    ):
        spec = JunieChatSpec(FakeJunieLauncher(binary=None), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), JunieOptions(brave=True))

        assert plan.argv == fake_agent_argv("junie")
        assert plan.trust is None
        assert plan.auto_approve is True

    async def test_the_trust_markers_are_the_ones_of_the_junie_the_launch_env_points_to(
        self, tmp_path
    ):
        """Over ACP Junie loads a folder's MCP servers and skills without its
        own trust question, so the chat asks first."""
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        trusted = tmp_path / "work" / "trusted"
        trusted.mkdir()
        junie_dir = tmp_path / "junie-home"
        (junie_dir / "trust").mkdir(parents=True)
        (junie_dir / "trust" / "marker.json").write_text(
            json.dumps({"path": os.path.realpath(trusted), "kind": "EXACT_PROJECT"}),
            encoding="utf-8",
        )
        spec = JunieChatSpec(FakeJunieLauncher(env={"JUNIE_HOME": str(junie_dir)}))

        asked = await spec.prepare(AdHocLaunch(cwd=str(workspace)), JunieOptions())
        known = await spec.prepare(AdHocLaunch(cwd=str(trusted)), JunieOptions())

        assert isinstance(asked.trust, JunieFolderTrust)
        assert asked.trust.is_trusted() is False
        assert isinstance(known.trust, JunieFolderTrust)
        assert known.trust.is_trusted() is True

    async def test_stored_cards_are_read_from_the_junie_the_launch_env_points_to(self, tmp_path):
        record = tmp_path / "junie-home" / "sessions" / "session-1" / "events.jsonl"
        record.parent.mkdir(parents=True)
        event = {
            "kind": "McpBlockUpdatedEvent",
            "stepId": "c1",
            "toolName": "mobaide_cards_0a1b2c/show_card",
            "input": json.dumps(CARD_FORM),
            "agent": {"kind": "MainAgent"},
        }
        record.write_text(json.dumps({"event": {"agentEvent": event}}) + "\n", encoding="utf-8")
        spec = JunieChatSpec(FakeJunieLauncher(env={"JUNIE_HOME": str(tmp_path / "junie-home")}))

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), JunieOptions())

        assert (spec.rich_answers, plan.card_form) == (True, card_forms.JUNIE)
        assert plan.stored_cards is not None
        assert plan.stored_cards("session-1") == {"c1": card_forms.CardCall("mobaide_cards_0a1b2c", CARD_FORM)}
        assert plan.stored_cards("session-2") == {}

    async def test_no_junie_fails_before_the_launcher_runs(self, tmp_path):
        launcher = FakeJunieLauncher(binary=None)

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await JunieChatSpec(launcher).prepare(
                AdHocLaunch(cwd=str(tmp_path)), JunieOptions(worktree=True)
            )

        assert excinfo.value.kind == "junie"
        assert "junie.jetbrains.com/install.sh" in str(excinfo.value)
        # The launcher would have made a worktree for a session that never starts.
        assert launcher.resolved == []


def _agy_setup(*, available_models: bool = True) -> dict:
    """The ``session/new`` result of ``agy acp`` 1.5: ``model`` and
    ``thought_level`` options, and one ``availableModels`` entry per model and
    thinking level."""
    result: dict = {
        "sessionId": "conv-1",
        "configOptions": [
            {
                "id": "model",
                "name": "Model",
                "category": "model",
                "type": "select",
                "currentValue": "gemini-3.8-flash",
                "options": [
                    {"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"},
                    {"value": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)"},
                ],
            },
            {
                "id": "thought_level",
                "name": "Thinking Level",
                "category": "thought_level",
                "type": "select",
                "currentValue": "high",
                "options": [
                    {"value": "low", "name": "Low"},
                    {"value": "medium", "name": "Medium"},
                    {"value": "high", "name": "High"},
                ],
            },
            {
                "id": "mode",
                "name": "Mode",
                "category": "mode",
                "type": "select",
                "currentValue": "default",
                "options": [{"value": "default", "name": "Default"}, {"value": "plan", "name": "Plan"}],
            },
        ],
    }
    if available_models:
        result["models"] = {
            "availableModels": [
                {"modelId": "gemini-3.8-flash-high", "name": "Gemini 3.8 Flash (High)"},
                {"modelId": "gemini-3.8-flash-low", "name": "Gemini 3.8 Flash (Low)"},
                {"modelId": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)"},
            ],
            "currentModelId": "gemini-3.8-flash-high",
        }
    return result


def _model(value: str, required: bool = False) -> ConfigIntent:
    return ConfigIntent(value, category="model", required=required)


def _level(value: str) -> ConfigIntent:
    return ConfigIntent(value, category="thought_level")


def _padded_flash_high(length: int) -> str:
    """``Gemini 3.8 Flash   …   (High)``, exactly ``length`` characters."""
    name = "Gemini 3.8 Flash".ljust(length - len("(High)")) + "(High)"
    assert len(name) == length
    return name


class TestAntigravityConfig:
    def test_the_model_name_is_the_only_intent(self):
        options = AntigravityOptions(model="Gemini 3.8 Flash (High)", skip_permissions=True)

        assert antigravity_config_intents(options) == [_model("Gemini 3.8 Flash (High)")]
        assert antigravity_config_intents(AntigravityOptions(sandbox=True)) == []

    @pytest.mark.parametrize(
        ("saved", "intents"),
        [
            ("gemini-3.8-flash-high\tGemini 3.8 Flash (High)", [_model("Gemini 3.8 Flash (High)")]),
            ("orphan-id\t", []),
        ],
        ids=["id-and-name", "id-without-a-name"],
    )
    def test_a_saved_agy_models_line_sends_only_the_name(self, saved, intents):
        """A choice saved from an older agent may hold a whole ``agy models``
        line: the model id, a tab and the name."""
        assert antigravity_config_intents(AntigravityOptions(model=saved)) == intents

    @pytest.mark.parametrize(
        ("wanted", "resolved"),
        [
            ("Gemini 3.8 Flash (High)", [_model("gemini-3.8-flash"), _level("high")]),
            ("gemini 3.8 flash (low)", [_model("gemini-3.8-flash"), _level("low")]),
            ("gemini-3.8-flash-low", [_model("gemini-3.8-flash"), _level("low")]),
            ("Claude Sonnet 4.6 (Thinking)", [_model("claude-sonnet-4-6")]),
            ("gemini-3.8-flash", [_model("gemini-3.8-flash")]),
            ("Gemini 3.8 Flash", [_model("gemini-3.8-flash")]),
            ("Gemini 9 Ultra (High)", [_model("Gemini 9 Ultra (High)")]),
        ],
        ids=[
            "name-with-level",
            "name-any-case",
            "model-id-with-level",
            "parentheses-in-a-model-name",
            "option-value",
            "option-name",
            "unknown-stays",
        ],
    )
    def test_a_model_name_becomes_the_session_options(self, wanted, resolved):
        assert resolve_antigravity_config(_agy_setup(), [_model(wanted)]) == resolved

    @pytest.mark.parametrize(
        ("wanted", "resolved"),
        [
            ("Gemini 3.8 Flash (Medium)", [_model("gemini-3.8-flash"), _level("medium")]),
            ("gemini 3.8 flash (medium)", [_model("gemini-3.8-flash"), _level("medium")]),
            ("Claude Sonnet 4.6 (Thinking)", [_model("claude-sonnet-4-6")]),
        ],
        ids=["name-with-level", "name-any-case", "parentheses-in-a-model-name"],
    )
    def test_without_the_models_list_the_parentheses_name_the_level(self, wanted, resolved):
        setup = _agy_setup(available_models=False)

        assert resolve_antigravity_config(setup, [_model(wanted)]) == resolved

    def test_required_stays_on_the_model(self):
        resolved = resolve_antigravity_config(
            _agy_setup(), [_model("Gemini 3.8 Flash (High)", required=True)]
        )

        assert resolved == [_model("gemini-3.8-flash", required=True), _level("high")]

    def test_other_intents_pass_through_in_order(self):
        intents = [
            ConfigIntent("plan", category="mode", required=True),
            # A Restart keeps the option values in use, by option id.
            ConfigIntent("gemini-3.8-flash-high", option_id="model", category="model"),
            ConfigIntent("low", option_id="thought_level"),
            _model("Gemini 3.8 Flash (High)"),
        ]

        assert resolve_antigravity_config(_agy_setup(), intents) == [
            *intents[:3],
            _model("gemini-3.8-flash"),
            _level("high"),
        ]

    @pytest.mark.parametrize(
        "result",
        [
            {},
            {"configOptions": "junk"},
            {"configOptions": [{"category": "mode", "options": []}]},
            # The session drops an option without a name: it cannot set it.
            {
                "configOptions": [
                    {
                        "id": "model",
                        "category": "model",
                        "type": "select",
                        "currentValue": "gemini-3.8-flash",
                        "options": [{"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"}],
                    }
                ]
            },
        ],
        ids=["nothing", "not-a-list", "no-model-option", "model-option-without-a-name"],
    )
    def test_a_session_without_a_model_option_keeps_the_intents(self, result):
        intents = [_model("Gemini 3.8 Flash (High)")]

        assert resolve_antigravity_config(result, intents) == intents

    @pytest.mark.parametrize(
        ("wanted", "resolved"),
        [
            ("Gemini 3.8 Flash (Low)", [_model("gemini-3.8-flash"), _level("low")]),
            ("Claude Sonnet 4.6 (Thinking)", [_model("claude-sonnet-4-6")]),
        ],
        ids=["name-with-level", "parentheses-in-a-model-name"],
    )
    def test_grouped_model_values_are_matched(self, wanted, resolved):
        setup = _agy_setup(available_models=False)
        setup["configOptions"][0]["options"] = [
            {"name": "Google", "options": [{"value": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"}]},
            {
                "name": "Anthropic",
                "options": [{"value": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6 (Thinking)"}],
            },
        ]

        assert resolve_antigravity_config(setup, [_model(wanted)]) == resolved

    def test_the_name_is_matched_in_the_model_option_the_session_sets(self):
        """The session applies a model intent to the first model option, so
        only that option's values can resolve the name."""
        setup = _agy_setup(available_models=False)
        setup["configOptions"].append(
            {
                "id": "subagent_model",
                "name": "Subagent model",
                "category": "model",
                "type": "select",
                "currentValue": "sub-flash",
                "options": [
                    {"value": "sub-flash", "name": "Gemini 3.8 Flash"},
                    {"value": "sub-only", "name": "Subagent Only"},
                ],
            }
        )

        assert resolve_antigravity_config(setup, [_model("Gemini 3.8 Flash (High)")]) == [
            _model("gemini-3.8-flash"),
            _level("high"),
        ]
        assert resolve_antigravity_config(setup, [_model("Subagent Only")]) == [
            _model("Subagent Only")
        ]


    def test_a_name_longer_than_the_cap_is_kept_as_sent(self):
        wanted = _padded_flash_high(agents.MODEL_NAME_MAX + 1)

        assert resolve_antigravity_config(_agy_setup(), [_model(wanted)]) == [_model(wanted)]

    @pytest.mark.timeout(10)
    @pytest.mark.parametrize(
        "wanted",
        ["a(" * 50_000 + "b)", "(" * 100_000 + ")"],
        ids=["nested-parentheses", "open-parentheses"],
    )
    def test_a_huge_client_name_is_answered_at_once_and_unchanged(self, wanted):
        assert resolve_antigravity_config(_agy_setup(), [_model(wanted)]) == [_model(wanted)]


class TestSplitLevel:
    @pytest.mark.parametrize(
        ("name", "split"),
        [
            ("Gemini 3.8 Flash (High)", ("Gemini 3.8 Flash", "High")),
            ("Gemini 3.8 Flash(Low)", ("Gemini 3.8 Flash", "Low")),
            ("Gemini 3.8 Flash ( Medium )", ("Gemini 3.8 Flash", "Medium")),
            ("Claude (Preview) 5 (High)", ("Claude (Preview) 5", "High")),
            ("Gemini 3.8 Flash", None),
            ("Gemini 3.8 Flash High)", None),
            ("(High)", None),
            ("  (High)", None),
            ("Gemini ()", None),
            ("Gemini (  )", None),
            ("Gemini (a) b)", None),
            (")", None),
        ],
        ids=[
            "name-and-level",
            "no-space-before-the-level",
            "spaces-in-the-parentheses",
            "parentheses-earlier-in-the-name",
            "no-level",
            "no-open-parenthesis",
            "no-name",
            "blank-name",
            "empty-level",
            "blank-level",
            "close-parenthesis-in-the-level",
            "only-a-close-parenthesis",
        ],
    )
    def test_the_last_parentheses_name_the_level(self, name, split):
        assert agents._split_level(name) == split

    @pytest.mark.timeout(10)
    def test_a_long_name_is_split_in_one_pass(self):
        base = "a(" * 50_000 + "a"

        assert agents._split_level(base + " (High)") == (base, "High")
        assert agents._split_level("(" * 100_000 + ")") is None


class TestSignInMethods:
    def test_claude_logs_in_from_home_and_reads_the_pasted_code(self):
        methods = claude_sign_in_methods("/opt/claude/bin/claude", {"PATH": "/usr/bin"})

        assert [m.id for m in methods] == ["claude_ai", "console"]
        for method in methods:
            assert method.cwd == os.path.expanduser("~")
            assert method.env == {"PATH": "/usr/bin"}
            assert method.reads_code is True
            assert method.user_code_pattern is None
            assert method.submit_secret is None

    def test_the_fake_claude_login_is_the_fake_agent(self):
        methods = claude_sign_in_methods(None, {}, fake=True)

        assert [m.argv for m in methods] == [fake_login_argv(), fake_login_argv()]

    @pytest.mark.parametrize(
        "build",
        [
            claude_sign_in_methods,
            codex_sign_in_methods,
            antigravity_sign_in_methods,
            copilot_sign_in_methods,
            cursor_sign_in_methods,
            pi_sign_in_methods,
        ],
    )
    def test_no_binary_means_no_sign_in(self, build):
        assert build(None, {"PATH": "/usr/bin"}) == []

    def test_codex_shows_a_one_time_code_and_takes_an_api_key(self):
        device, key = codex_sign_in_methods("/opt/codex/bin/codex", {"CODEX_HOME": "/c"})

        assert device.argv == ["/opt/codex/bin/codex", "login", "--device-auth"]
        assert device.user_code_pattern == CODEX_USER_CODE_PATTERN
        assert device.reads_code is False
        assert key.argv is None
        assert key.submit_secret is not None
        assert key.input_label == "OpenAI API key"

    @pytest.mark.parametrize(
        ("text", "code"),
        [
            ("Enter this one-time code\n   ABCD-12345\n", "ABCD-12345"),
            ("code: X1Y2-Z3W4\n", "X1Y2-Z3W4"),
            ("https://auth.openai.com/codex/device\n", None),
            ("abcd-12345\n", None),
        ],
    )
    def test_the_codex_one_time_code_pattern(self, text, code):
        match = re.search(CODEX_USER_CODE_PATTERN, text)

        assert (match.group(0) if match else None) == code

    async def test_the_codex_api_key_goes_to_codex_login_on_stdin(self, monkeypatch):
        runs: list[tuple[list[str], bytes, dict[str, str]]] = []

        def run(argv, *, input, env, **_kw):
            runs.append((argv, input, env))
            return subprocess.CompletedProcess(argv, 0, b"Successfully logged in", b"")

        monkeypatch.setattr(codex_auth.subprocess, "run", run)
        _, key = codex_sign_in_methods("/opt/codex/bin/codex", {"CODEX_HOME": "/c"})
        assert key.submit_secret is not None

        ok, _detail = await key.submit_secret("sk-test")

        assert ok is True
        assert runs == [
            (["/opt/codex/bin/codex", "login", "--with-api-key"], b"sk-test\n", {"CODEX_HOME": "/c"})
        ]

    async def test_the_fake_codex_key_login_refuses_bad_and_ends_the_signed_out_state(
        self, tmp_path, monkeypatch
    ):
        marker = tmp_path / "signed-out"
        marker.write_text("", encoding="utf-8")
        monkeypatch.setenv(agents.FAKE_SIGNED_OUT_ENV, str(marker))
        _, key = codex_sign_in_methods(None, {}, fake=True)
        assert key.submit_secret is not None

        assert (await key.submit_secret("bad"))[0] is False
        assert marker.exists()
        assert await key.submit_secret("sk-test") == (True, "")
        assert not marker.exists()

    async def test_the_antigravity_key_method_turns_on_its_switch_and_google_turns_it_off(
        self, tmp_path
    ):
        store = AntigravityKeyStore(
            tmp_path / "state", tmp_path / "state" / "agent_settings.json", check=fake_check_gemini_key
        )
        google, key = antigravity_sign_in_methods(
            None, {"PATH": "/usr/bin"}, fake=True, key_store=store, use="auto_scan"
        )
        assert (key.id, key.auth_method) == ("gemini-api-key", "gemini-api-key")
        assert key.submit_secret is not None and google.on_success is not None

        assert (await key.submit_secret("bad"))[0] is False
        assert store.key() is None
        assert await key.submit_secret("AIzaSyTestKey0123456789abcdefghijklmnop") == (True, "")
        assert store.use_for() == ("auto_scan",)
        store.set_use_for(["auto_scan", "terminal"])

        google.on_success()

        assert store.use_for() == ("terminal",)
        assert store.key_saved

        # Auto Scan always asks, so its card shows the warning first.
        assert key.use_saved is not None and key.use_saved(False) is False
        (_, chat_key) = antigravity_sign_in_methods(
            None, {"PATH": "/usr/bin"}, fake=True, key_store=store, use="chat"
        )
        assert chat_key.use_saved is not None
        # A session that has not sent the saved key uses it, with no paste.
        assert chat_key.use_saved(False) is True
        assert store.use_for() == ("chat", "terminal")
        # Another session on the same switch has not sent it either.
        assert chat_key.use_saved(False) is True
        # This session sent it and still shows the card: that key failed.
        assert chat_key.use_saved(True) is False

    def test_antigravity_logs_in_through_agy_acp(self):
        (method,) = antigravity_sign_in_methods("/opt/agy/bin/agy", {"PATH": "/usr/bin"})

        assert method.id == "google"
        assert method.argv == ["/opt/agy/bin/agy", "acp", "--login"]
        assert method.reads_code is True
        assert method.input_label == "Code or address from the sign-in page"

    def test_copilot_shows_a_one_time_code_and_reads_nothing(self):
        (method,) = copilot_sign_in_methods("/opt/copilot/bin/copilot", {"COPILOT_HOME": "/c"})

        assert method.id == "github"
        assert method.argv == ["/opt/copilot/bin/copilot", "login", "--device-code"]
        assert method.env == {"COPILOT_HOME": "/c"}
        assert method.cwd == os.path.expanduser("~")
        assert method.user_code_pattern == COPILOT_USER_CODE_PATTERN
        assert method.reads_code is False
        assert method.submit_secret is None

    @pytest.mark.parametrize(
        ("text", "code"),
        [
            (
                "To authenticate, visit https://github.com/login/device and enter code 1A2B-3C4D\n"
                "Waiting for authorization...\n",
                "1A2B-3C4D",
            ),
            ("To authenticate, visit https://github.com/login/device and enter code\n", None),
            ("enter code ABCD-12345\n", None),
            ("enter code abcd-1234\n", None),
        ],
        ids=["the-login-line", "code-not-printed-yet", "too-long", "lower-case"],
    )
    def test_the_copilot_one_time_code_pattern(self, text, code):
        match = re.search(COPILOT_USER_CODE_PATTERN, text)

        assert (match.group(0) if match else None) == code

    def test_cursor_prints_a_sign_in_page_and_opens_no_browser_on_the_pc(self):
        (method,) = cursor_sign_in_methods(
            "/opt/cursor/bin/cursor-agent", {"CURSOR_DATA_DIR": "/c"}
        )

        assert method.id == "cursor"
        assert method.name == "Cursor account"
        assert method.argv == ["/opt/cursor/bin/cursor-agent", "login"]
        assert method.env == {"CURSOR_DATA_DIR": "/c", "NO_OPEN_BROWSER": "1"}
        assert method.cwd == os.path.expanduser("~")
        # The page needs no code, and the login finishes alone.
        assert method.user_code_pattern is None
        assert method.reads_code is False
        assert method.submit_secret is None

    def test_cursor_does_not_change_the_env_it_was_given(self):
        env = {"PATH": "/usr/bin"}

        cursor_sign_in_methods("/opt/cursor/bin/cursor-agent", env)

        assert env == {"PATH": "/usr/bin"}

    def test_the_fake_cursor_login_needs_no_binary(self):
        (method,) = cursor_sign_in_methods(None, {"PATH": "/usr/bin"}, fake=True)

        assert method.argv == [*fake_login_argv("cursor"), "--device"]
        assert method.env["NO_OPEN_BROWSER"] == "1"

    def test_pi_signs_in_to_claude_with_a_pasted_code_and_to_the_others_with_a_one_time_code(self):
        """The account logins that need only a browser on any device."""
        accounts = {
            m.id: m
            for m in pi_sign_in_methods("/opt/pi/bin/pi", {"PI_CODING_AGENT_DIR": "/p"})
            if m.submit_secret is None
        }

        assert list(accounts) == ["openai-codex", "anthropic", "github-copilot", "radius"]
        claude = accounts["anthropic"]
        assert claude.user_code_pattern is None
        assert claude.reads_code is True
        for provider in ("openai-codex", "github-copilot", "radius"):
            assert accounts[provider].user_code_pattern == CODEX_USER_CODE_PATTERN
            assert accounts[provider].reads_code is False
        # Only Copilot asks something the PC agent answers for the user.
        assert [m.id for m in accounts.values() if m.skip_question] == ["github-copilot"]
        for provider, method in accounts.items():
            assert method.argv == ["/opt/pi/bin/pi", "auth", "login", provider, "--no-browser"]
            # The login writes to the Pi the session starts.
            assert method.env == {"PI_CODING_AGENT_DIR": "/p"}
            assert method.cwd == os.path.expanduser("~")

    async def test_pi_saves_an_api_key_typed_at_its_prompt_never_in_argv_or_env(
        self, monkeypatch
    ):
        runs: list[tuple[list[str], str, dict[str, object]]] = []

        async def run(argv, secret, **kw):
            runs.append((argv, secret, kw))
            return True, ""

        monkeypatch.setattr(agents, "run_secret_login", run)
        methods = pi_sign_in_methods("/opt/pi/bin/pi", {"PI_CODING_AGENT_DIR": "/p"})
        keys = {m.id: m for m in methods if m.submit_secret is not None}
        assert list(keys) == ["openrouter-key", "google-key", "openai-key", "anthropic-key"]
        for method in keys.values():
            assert method.argv is None
            assert method.input_label

        for method_id, provider in [
            ("openrouter-key", "openrouter"),
            ("google-key", "google"),
            ("openai-key", "openai"),
            ("anthropic-key", "anthropic"),
        ]:
            runs.clear()
            assert await keys[method_id].submit_secret("sk-test") == (True, "")
            ((argv, secret, kw),) = runs
            assert argv == ["/opt/pi/bin/pi", "auth", "login", provider, "--api-key"]
            assert secret == "sk-test"
            assert kw["env"] == {"PI_CODING_AGENT_DIR": "/p"}
            assert kw["cwd"] == os.path.expanduser("~")
            assert "sk-test" not in kw["env"].values()

    async def test_the_fake_pi_login_is_the_fake_agent(self, tmp_path, monkeypatch):
        methods = pi_sign_in_methods(None, {}, fake=True)
        keys = [m for m in methods if m.submit_secret is not None]

        assert {m.id: m.argv for m in methods if m.argv is not None} == {
            "openai-codex": [*fake_login_argv("pi"), "--device"],
            "anthropic": fake_login_argv("pi"),
            "github-copilot": [*fake_login_argv("pi"), "--device", "--host-question"],
            "radius": [*fake_login_argv("pi"), "--device"],
        }
        marker = tmp_path / "signed-out"
        marker.write_text("", encoding="utf-8")
        monkeypatch.setenv(agents.FAKE_SIGNED_OUT_ENV, str(marker))
        assert len(keys) == 4
        assert (await keys[0].submit_secret("bad"))[0] is False
        assert marker.exists()
        assert await keys[0].submit_secret("sk-test") == (True, "")
        assert not marker.exists()


class TestPiCommand:
    def test_pi_runs_behind_the_bridge_of_the_agent(self):
        """Pi has no ACP server: the bridge runs isolated, by file path."""
        spec = PiChatSpec(FakePiLauncher())

        assert spec.command() == [*PI_BRIDGE_ARGV, "/opt/pi/bin/pi"]
        assert os.path.isabs(spec.command()[2])
        assert spec.available() is True
        assert spec.uses_fake_agent() is False

    async def test_the_bridge_ends_pi_before_the_agent_kills_them_both(self, tmp_path):
        spec = PiChatSpec(FakePiLauncher())

        chat = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions())
        catalog = await spec.catalog_plan()

        for plan in (chat, catalog):
            grace = float(plan.argv[plan.argv.index(pi_bridge.STOP_GRACE_OPTION) + 1])
            assert plan.min_close_grace > grace + 2 * pi_bridge.SIGNAL_GRACE

    def test_no_pi_is_unavailable(self):
        spec = PiChatSpec(FakePiLauncher(binary=None))

        assert spec.command() is None
        assert spec.available() is False

    def test_the_registry_gives_pi_its_command_override(self):
        specs = build_chat_agents(
            {"pi": FakePiLauncher(binary=None), "shell": object()},
            command_overrides={"pi": "custom-pi-server --stdio"},
        )

        assert list(specs) == ["pi"]
        assert specs["pi"].kind == "pi"
        assert specs["pi"].command() == ["custom-pi-server", "--stdio"]


def _pi_resources(workspace: Path) -> None:
    """What makes Pi ask its trust question for a folder."""
    (workspace / ".pi").mkdir()
    (workspace / ".pi" / "settings.json").write_text("{}", encoding="utf-8")


class TestPiPrepare:
    async def test_plan_runs_in_home_and_opens_the_session_folder(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        _pi_resources(workspace)
        pi_dir = tmp_path / "pi-agent"
        pi_dir.mkdir()
        (pi_dir / "trust.json").write_text(
            json.dumps({os.path.realpath(workspace): True}), encoding="utf-8"
        )
        launcher = FakePiLauncher(env={"PI_CODING_AGENT_DIR": str(pi_dir)})
        options = PiOptions(worktree=True, branch_name="feature/x")

        plan = await PiChatSpec(launcher).prepare(AdHocLaunch(cwd=str(workspace)), options)

        assert plan.argv == [*PI_BRIDGE_ARGV, "/opt/pi/bin/pi"]
        # The folder goes to the bridge in ``session/new``; the bridge runs in home.
        assert plan.cwd == str(workspace)
        assert plan.process_cwd == str(home)
        assert plan.env["LAUNCHER"] == "1"
        assert launcher.resolved == [(AdHocLaunch(cwd=str(workspace)), options)]
        # Pi takes no launch option: nothing to set, nothing to send.
        assert plan.initial_config == []
        assert plan.initial_prompt is None
        assert plan.auto_approve is False
        # The trust record is the one of the Pi the launch env points to.
        assert isinstance(plan.trust, PiFolderTrust)
        assert plan.trust.is_trusted() is True
        assert [(m.id, m.argv) for m in plan.sign_in] == [
            ("openai-codex", ["/opt/pi/bin/pi", "auth", "login", "openai-codex", "--no-browser"]),
            ("anthropic", ["/opt/pi/bin/pi", "auth", "login", "anthropic", "--no-browser"]),
            ("github-copilot", ["/opt/pi/bin/pi", "auth", "login", "github-copilot", "--no-browser"]),
            ("radius", ["/opt/pi/bin/pi", "auth", "login", "radius", "--no-browser"]),
            ("openrouter-key", None),
            ("google-key", None),
            ("openai-key", None),
            ("anthropic-key", None),
        ]
        assert plan.sign_in[0].env["PI_CODING_AGENT_DIR"] == str(pi_dir)
        assert plan.sign_in_prompt == agents.PI_SIGN_IN_PROMPT

    async def test_a_folder_with_resources_pi_has_no_decision_for_gets_the_trust_gate(
        self, tmp_path
    ):
        """Without a terminal Pi skips a folder's own resources instead of
        asking, so the chat must ask first."""
        workspace = tmp_path / "work" / "app"
        workspace.mkdir(parents=True)
        _pi_resources(workspace)
        launcher = FakePiLauncher(env={"PI_CODING_AGENT_DIR": str(tmp_path / "pi-agent")})

        plan = await PiChatSpec(launcher).prepare(AdHocLaunch(cwd=str(workspace)), PiOptions())

        assert isinstance(plan.trust, PiFolderTrust)
        assert plan.trust.is_trusted() is False

    async def test_no_pi_fails_before_the_launcher_runs(self, tmp_path):
        launcher = FakePiLauncher(binary=None)
        spec = PiChatSpec(launcher)

        with pytest.raises(ChatAgentUnavailableError) as excinfo:
            await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions(worktree=True))

        assert excinfo.value.kind == "pi"
        assert "https://pi.dev/docs/latest/quickstart" in str(excinfo.value)
        # The launcher would have made a worktree for a session that never starts.
        assert launcher.resolved == []

    async def test_fake_agent_has_no_trust_gate_and_fake_logins(self, tmp_path):
        spec = PiChatSpec(FakePiLauncher(binary=None), test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions())

        assert plan.argv[-2:] == ["--flavor", "pi"]
        assert plan.trust is None
        assert [m.argv for m in plan.sign_in] == [
            [*fake_login_argv("pi"), "--device"],
            fake_login_argv("pi"),
            [*fake_login_argv("pi"), "--device", "--host-question"],
            [*fake_login_argv("pi"), "--device"],
            None,
            None,
            None,
            None,
        ]

    async def test_catalog_plan_finds_the_node_next_to_an_npm_pi(self, bin_dir):
        """An npm install of Pi is a Node script whose ``node`` sits next to
        it; without that folder on ``PATH`` the bridge reports no version."""
        spec = PiChatSpec(FakePiLauncher())

        plan = await spec.catalog_plan()

        assert plan.argv == [*PI_BRIDGE_ARGV, "/opt/pi/bin/pi"]
        assert plan.env["PATH"].split(os.pathsep) == ["/opt/pi/bin", str(bin_dir)]
        assert plan.cwd == os.path.expanduser("~")


class TestCodeModePrepare:
    @pytest.mark.parametrize(
        ("options", "sdk_options"),
        [
            (
                ClaudeOptions(code_mode=True, model="smart"),
                {"settings": {"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}}},
            ),
            (
                ClaudeOptions(code_mode=True, debug=True),
                {
                    "debug": True,
                    "settings": {"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}},
                },
            ),
            (ClaudeOptions(model="smart"), {}),
        ],
        ids=["code-mode", "code-mode-and-debug", "off"],
    )
    async def test_claude_chat_turns_code_mode_on_in_the_launch_settings(
        self, bin_dir, options, sdk_options
    ):
        """Through the Agent SDK, Claude Code reads the switch only from the
        launch's own settings: the env the launcher builds must not carry it,
        and only a Code Mode chat checks the CLI's version (the chat floor)."""
        launcher = FakeLauncher()
        spec = ClaudeChatSpec(launcher, command_override="adapter")
        target = AdHocLaunch(cwd="/work")

        plan = await spec.prepare(target, options)

        [(_target, built, _session_id)] = launcher.built
        assert built.code_mode is False
        assert built.model == options.model
        assert "CLAUDE_CODE_EXPERIMENTAL_CODE_MODE" not in plan.env
        assert plan.claude_sdk_options == sdk_options
        assert plan.hooks_fail_open is options.code_mode
        assert launcher.code_mode_checks == ([(target, True)] if options.code_mode else [])

    async def test_claude_chat_on_an_older_claude_fails_before_the_worktree(self, bin_dir):
        launcher = FakeLauncher(code_mode_error=ValueError("Code Mode needs Claude Code 2.1.332"))
        spec = ClaudeChatSpec(launcher, command_override="adapter")

        with pytest.raises(ValueError, match="2.1.332"):
            await spec.prepare(
                AdHocLaunch(cwd="/work"), ClaudeOptions(code_mode=True, worktree=True)
            )

        assert launcher.built == []

    async def test_fake_claude_chat_checks_no_claude_version_for_code_mode(self, bin_dir):
        """The fake agent runs no Claude Code: no version may refuse it, and
        no stored session of it has a mode to keep."""
        launcher = FakeLauncher(
            code_mode_error=AssertionError("must not be asked"), chat_code_mode=True
        )
        spec = ClaudeChatSpec(launcher, test_mode=True)

        plan = await spec.prepare(AdHocLaunch(cwd="/work"), ClaudeOptions(code_mode=True))

        assert plan.claude_sdk_options == {
            "settings": {"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}}
        }
        assert plan.load_settings == {}
        assert launcher.code_mode_checks == []
        assert launcher.chat_code_mode_asked == []

    @pytest.mark.parametrize("code_mode", [False, True], ids=["toggle-off", "toggle-on"])
    @pytest.mark.parametrize("known", [False, True], ids=["old-or-unreadable", "known-new"])
    async def test_claude_chat_load_keeps_code_mode_only_on_a_known_new_claude(
        self, bin_dir, code_mode, known
    ):
        """Claude Code drops Code Mode for good from a stored session loaded
        without it, and never adds it to one that started without it: on a
        Claude Code known to run it in a chat, every load sends it, whatever
        the toggle. An older or unreadable one gets nothing it may not know."""
        launcher = FakeLauncher(chat_code_mode=known)
        spec = ClaudeChatSpec(launcher, command_override="adapter")
        target = AdHocLaunch(cwd="/work")

        plan = await spec.prepare(target, ClaudeOptions(code_mode=code_mode))

        assert launcher.chat_code_mode_asked == [target]
        assert plan.load_settings == (
            {"env": {"CLAUDE_CODE_EXPERIMENTAL_CODE_MODE": "1"}} if known else {}
        )
        assert plan.hooks_fail_open is (code_mode or known)
        assert (plan.after_fork is not None) is known
        # A new conversation still follows the toggle alone.
        assert ("settings" in plan.claude_sdk_options) is code_mode

    async def test_opencode_chat_turns_code_mode_off_like_the_terminal(
        self, tmp_path, monkeypatch
    ):
        from mobaide.core import opencode_launcher
        from mobaide.core.opencode_launcher import OpenCodeLauncher

        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)
        monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
        monkeypatch.setattr(opencode_launcher, "cli_version", lambda _bin, _env=None: (2, 1, 0))
        spec = OpenCodeChatSpec(OpenCodeLauncher())

        off = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), OpenCodeOptions(code_mode=False))
        on = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), OpenCodeOptions())

        assert json.loads(off.env["OPENCODE_CONFIG_CONTENT"]) == {
            "permissions": [{"action": "execute", "resource": "*", "effect": "deny"}]
        }
        assert "OPENCODE_CONFIG_CONTENT" not in on.env

    async def test_pi_chat_bridge_starts_pi_with_the_codemode_tool(self, tmp_path):
        """The bridge passes the options after ``--`` on to every ``pi``
        session it starts, so Code Mode reaches the chat too."""
        spec = PiChatSpec(FakePiLauncher())

        on = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions(code_mode=True))
        off = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions())

        bridge = [*PI_BRIDGE_ARGV, "/opt/pi/bin/pi"]
        assert on.argv == [*bridge, "--", "--tools", "+codemode"]
        assert off.argv == bridge

    async def test_pi_chat_with_a_command_override_gets_no_extra_arguments(self, tmp_path):
        """An override is a whole command of the user's own, not Pi's path."""
        spec = PiChatSpec(FakePiLauncher(), command_override="custom-pi-server --stdio")

        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions(code_mode=True))

        assert plan.argv == ["custom-pi-server", "--stdio"]

    async def test_pi_chat_checks_the_pi_version_only_for_code_mode(self, tmp_path):
        launcher = FakePiLauncher(env={"FROM_LAUNCHER": "1"})
        spec = PiChatSpec(launcher)

        await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions())
        assert launcher.version_checks == []

        await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions(code_mode=True))
        # The launch env, so an npm Pi finds its ``node``.
        [env] = launcher.version_checks
        assert env["FROM_LAUNCHER"] == "1"

    async def test_pi_chat_on_an_older_pi_fails_before_the_worktree(self, tmp_path):
        launcher = FakePiLauncher(version_error="Code Mode needs Pi 1.1.0 or later.")
        spec = PiChatSpec(launcher)

        with pytest.raises(ValueError, match="Pi 1.1.0"):
            await spec.prepare(
                AdHocLaunch(cwd=str(tmp_path)), PiOptions(code_mode=True, worktree=True)
            )

        assert launcher.resolved == []

    @pytest.mark.parametrize("fixed", ["override", "fake-agent"])
    async def test_pi_chat_with_a_fixed_command_checks_no_pi_version(self, tmp_path, fixed):
        """The fixed command is not the Pi this launcher found."""
        launcher = FakePiLauncher(version_error="must not be asked")
        spec = (
            PiChatSpec(launcher, command_override="custom-pi-server --stdio")
            if fixed == "override"
            else PiChatSpec(launcher, test_mode=True)
        )

        await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), PiOptions(code_mode=True))

        assert launcher.version_checks == []


def _reports_version(path: Path, text: str) -> str:
    """A CLI that answers ``--version`` with ``text``."""
    path.write_text(f'#!/bin/sh\necho "{text}"\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@skip_if_not_linux
class TestCardStart:
    """How one start of an OpenCode, a Pi or a Copilot chat gets the card tool.
    It depends on the version of the CLI, which an update changes between two
    starts."""

    SERVER = {"name": "mobaide_cards_0a1b2c", "command": "/opt/python", "args": ["-I"], "env": []}
    INLINE = {
        "mcp": {
            "servers": {
                "mobaide_cards_0a1b2c": {
                    "type": "local", "command": ["/opt/python", "-I"], "codemode": False,
                }
            }
        }
    }

    @pytest.fixture(autouse=True)
    def _no_opencode_override(self, monkeypatch):
        monkeypatch.delenv(agents.OPENCODE_ACP_COMMAND_ENV, raising=False)

    @staticmethod
    async def _plan(spec: OpenCodeChatSpec | PiChatSpec | CopilotChatSpec, tmp_path: Path):
        options = {"opencode": OpenCodeOptions, "pi": PiOptions, "copilot": CopilotOptions}[spec.kind]()
        plan = await spec.prepare(AdHocLaunch(cwd=str(tmp_path)), options)
        assert spec.rich_answers is True
        return plan

    @pytest.mark.parametrize("version", ["2.0.25", "2.3.2"], ids=["minimum", "newer"])
    async def test_opencode_2_gets_the_server_in_its_inline_config_alone(self, tmp_path, version):
        """A server of ``session/new`` would run inside a Code Mode script."""
        cli = _reports_version(tmp_path / "opencode", version)
        plan = await self._plan(OpenCodeChatSpec(FakeOpenCodeLauncher(cli)), tmp_path)

        start = plan.card_start(self.SERVER, plan.env)

        assert start is not None and start.named is False
        assert json.loads(start.env.pop("OPENCODE_CONFIG_CONTENT")) == self.INLINE
        assert start.env == plan.env

    async def test_opencode_1_gets_the_server_with_the_session(self, tmp_path):
        cli = _reports_version(tmp_path / "opencode", "1.19.6")
        plan = await self._plan(OpenCodeChatSpec(FakeOpenCodeLauncher(cli)), tmp_path)

        start = plan.card_start(self.SERVER, plan.env)

        assert start is not None
        assert (start.named, start.env) == (True, plan.env)

    @pytest.mark.parametrize(
        ("version", "own"),
        [
            ("2.0.0", None),
            ("2.0.24", None),
            # Neither says whether it is an OpenCode 1 or 2.
            ("0.0.0-next-15847", None),
            ("no version", None),
            ("2.3.2", '{"mcp": []}'),
        ],
        ids=["first-opencode-2", "last-too-old", "preview-build", "unreadable", "own-config-unusable"],
    )
    async def test_an_opencode_that_cannot_take_the_server_starts_without_cards(
        self, tmp_path, version, own
    ):
        cli = _reports_version(tmp_path / "opencode", version)
        plan = await self._plan(OpenCodeChatSpec(FakeOpenCodeLauncher(cli)), tmp_path)
        env = plan.env if own is None else {**plan.env, "OPENCODE_CONFIG_CONTENT": own}

        assert plan.card_start(self.SERVER, env) is None

    async def test_an_update_between_two_starts_counts(self, tmp_path):
        cli = tmp_path / "opencode"
        plan = await self._plan(
            OpenCodeChatSpec(FakeOpenCodeLauncher(_reports_version(cli, "2.0.24"))), tmp_path
        )
        assert plan.card_start(self.SERVER, plan.env) is None
        changed = cli.stat().st_mtime_ns

        # npm can keep the time of the file it replaces.
        _reports_version(cli, "2.0.25")
        os.utime(cli, ns=(changed, changed))

        assert plan.card_start(self.SERVER, plan.env) is not None

    @pytest.mark.parametrize(
        ("version", "lent"),
        [("0.98.9", False), ("0.99.0", True), ("1.5.2", True), ("no version", False)],
        ids=["last-too-old", "minimum", "newer", "unreadable"],
    )
    async def test_pi_gets_the_server_with_the_session_from_0_99_on(self, tmp_path, version, lent):
        """The bridge takes it from there: Pi's variables stay as they are."""
        cli = _reports_version(tmp_path / "pi", version)
        plan = await self._plan(PiChatSpec(FakePiLauncher(cli)), tmp_path)

        start = plan.card_start(self.SERVER, plan.env)

        assert (start is not None) is lent
        if start is not None:
            assert (start.named, start.env) == (True, plan.env)

    @pytest.mark.parametrize(
        ("version", "lent"),
        [("1.0.114", False), ("1.0.115", True), ("1.0.129", True), ("no version", True)],
        ids=["last-too-old", "minimum", "newer", "unreadable"],
    )
    async def test_a_copilot_that_drops_a_stdio_server_starts_without_cards(
        self, tmp_path, version, lent
    ):
        """The chat must not say that the agent has the tool."""
        cli = _reports_version(tmp_path / "copilot", version)
        launcher = FakeCopilotLauncher(cli, env={"COPILOT_HOME": str(tmp_path)})
        plan = await self._plan(CopilotChatSpec(launcher), tmp_path)

        start = plan.card_start(self.SERVER, plan.env)

        assert (start is not None) is lent
        if start is not None:
            assert (start.named, start.env) == (True, plan.env)

    @pytest.mark.parametrize("kind", ["opencode", "pi"])
    async def test_an_operators_command_starts_without_cards(self, tmp_path, kind):
        """The CLI the launcher finds says nothing about that command."""
        cli = _reports_version(tmp_path / kind, "9.0.0")
        spec = (
            OpenCodeChatSpec(FakeOpenCodeLauncher(cli), command_override="opencode-dev acp")
            if kind == "opencode"
            else PiChatSpec(FakePiLauncher(cli), command_override="pi-server")
        )
        plan = await self._plan(spec, tmp_path)

        assert plan.card_start(self.SERVER, plan.env) is None

    async def test_a_cli_that_is_gone_at_a_restart_starts_without_cards(self, tmp_path):
        """The start itself then says what is missing."""
        launcher = FakeOpenCodeLauncher(_reports_version(tmp_path / "opencode", "2.3.2"))
        plan = await self._plan(OpenCodeChatSpec(launcher), tmp_path)
        launcher.binary = None

        assert plan.card_start(self.SERVER, plan.env) is None

    @pytest.mark.parametrize("code_mode", [True, False], ids=["code-mode-on", "code-mode-off"])
    async def test_the_server_joins_the_code_mode_switch_of_an_opencode_chat(
        self, tmp_path, monkeypatch, code_mode
    ):
        from mobaide.core import opencode_launcher
        from mobaide.core.opencode_launcher import OpenCodeLauncher

        monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
        cli = _reports_version(tmp_path / "opencode", "2.3.2")
        monkeypatch.setattr(opencode_launcher, "_resolve_opencode_binary", lambda *_a, **_k: cli)
        options = OpenCodeOptions(code_mode=code_mode)
        plan = await OpenCodeChatSpec(OpenCodeLauncher()).prepare(AdHocLaunch(cwd=str(tmp_path)), options)

        start = plan.card_start(self.SERVER, plan.env)

        assert start is not None
        denied = [{"action": "execute", "resource": "*", "effect": "deny"}]
        assert json.loads(start.env["OPENCODE_CONFIG_CONTENT"]) == {
            **self.INLINE, **({} if code_mode else {"permissions": denied}),
        }


class TestChatFirstMessage:
    """An Auto Scan chat hands the issue to the agent as its first message."""

    @pytest.mark.parametrize(
        ("make_spec", "make_options"),
        [
            pytest.param(
                lambda tmp_path, agy_bin: AntigravityChatSpec(
                    FakeAgyLauncher(str(agy_bin)), command_override="agy acp",
                    app_data_dir=tmp_path / "agy-data",
                ),
                AntigravityOptions, id="antigravity",
            ),
            pytest.param(
                lambda tmp_path, _bin: CopilotChatSpec(
                    FakeCopilotLauncher(env={"COPILOT_HOME": str(tmp_path / "copilot-home")})
                ),
                CopilotOptions, id="copilot",
            ),
            pytest.param(
                lambda tmp_path, _bin: CursorChatSpec(
                    FakeCursorLauncher(env={"CURSOR_DATA_DIR": str(tmp_path / "cursor-data")})
                ),
                CursorOptions, id="cursor",
            ),
            pytest.param(
                lambda tmp_path, _bin: JunieChatSpec(
                    FakeJunieLauncher(env={"JUNIE_HOME": str(tmp_path / "junie-home")})
                ),
                JunieOptions, id="junie",
            ),
            pytest.param(
                lambda tmp_path, _bin: PiChatSpec(
                    FakePiLauncher(env={"PI_CODING_AGENT_DIR": str(tmp_path / "pi-agent")})
                ),
                PiOptions, id="pi",
            ),
        ],
    )
    async def test_the_initial_prompt_reaches_the_plan(
        self, tmp_path, monkeypatch, agy_bin, make_spec, make_options
    ):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        workspace = tmp_path / "work" / "gh-7"
        workspace.mkdir(parents=True)
        spec = make_spec(tmp_path, agy_bin)

        plan = await spec.prepare(
            AdHocLaunch(cwd=str(workspace)), make_options(initial_prompt="Fix issue #7")
        )

        assert plan.initial_prompt == "Fix issue #7"


@requires_git
class TestChatInANewWorktree:
    @pytest.mark.parametrize("kind", ["claude", "antigravity", "copilot", "cursor", "junie", "pi"])
    async def test_trust_in_the_workspace_covers_its_new_worktree(self, bin_dir, tmp_path, kind):
        """Every agent whose chat asks for folder trust asks once per
        repository, not again for each worktree."""
        state = tmp_path / "state"
        state.mkdir()
        spec, options = {
            "claude": lambda: (
                ClaudeChatSpec(
                    FakeLauncher(env={"CLAUDE_CONFIG_DIR": str(state)}), command_override="adapter"
                ),
                ClaudeOptions(),
            ),
            "antigravity": lambda: (
                AntigravityChatSpec(
                    FakeAgyLauncher(), command_override="agy acp", app_data_dir=state
                ),
                AntigravityOptions(),
            ),
            "copilot": lambda: (
                CopilotChatSpec(FakeCopilotLauncher(env={"COPILOT_HOME": str(state)})),
                CopilotOptions(),
            ),
            "cursor": lambda: (
                CursorChatSpec(FakeCursorLauncher(env={"CURSOR_DATA_DIR": str(state)})),
                CursorOptions(),
            ),
            "junie": lambda: (
                JunieChatSpec(
                    FakeJunieLauncher(env={"JUNIE_HOME": str(state)}),
                    trust_record=state / "junie-trusted-folders.json",
                ),
                JunieOptions(),
            ),
            "pi": lambda: (
                PiChatSpec(FakePiLauncher(env={"PI_CODING_AGENT_DIR": str(state)})),
                PiOptions(),
            ),
        }[kind]()
        workspace = tmp_path / "work" / "app"
        init_repo(str(workspace))
        # Pi asks only about a folder with files it would load.
        (workspace / ".pi").mkdir()
        (workspace / ".pi" / "settings.json").write_text("{}", encoding="utf-8")
        run_git_sync(str(workspace), "add", "-A")
        run_git_sync(str(workspace), "commit", "-q", "-m", "pi")
        worktree = tmp_path / "worktrees" / "app" / "fix"
        run_git_sync(str(workspace), "worktree", "add", "-q", "-b", "fix", str(worktree))

        async def trust_of(folder: Path):
            plan = await spec.prepare(AdHocLaunch(cwd=str(folder)), options)
            assert plan.trust is not None
            return plan.trust

        assert (await trust_of(worktree)).is_trusted() is False
        assert (await trust_of(workspace)).grant() is True
        assert (await trust_of(worktree)).is_trusted() is True
