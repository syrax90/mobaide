"""A Claude chat on Windows with the ``claude.cmd`` shim of an npm install.

The agent's unit tests run on Linux with a patched platform, so they cannot
prove the Windows path rules. This test resolves the shim and builds the chat
launch plan on the real Windows file system.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

from mobaide.acp.agents import ClaudeChatSpec
from mobaide.core.claude_launcher import ClaudeLauncher, ClaudeOptions
from mobaide.core.cli_launcher import AdHocLaunch

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="npm makes claude.cmd on Windows only"),
    pytest.mark.timeout(60),
]


@pytest.mark.parametrize("shim_dir", ["", r"node_modules\.bin"], ids=["global", "project-local"])
def test_chat_gives_the_adapter_the_exe_behind_the_npm_shim(tmp_path, monkeypatch, shim_dir):
    monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
    prefix = tmp_path / "npm prefix"
    exe = prefix / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ\x90\x00")
    shim = prefix / shim_dir / "claude.cmd"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text("@echo 2.1.300 (Claude Code)\r\n", encoding="ascii", newline="")
    # Windows ignores the case of a file name.
    launcher = ClaudeLauncher(claude_bin_override=str(shim.with_name("Claude.CMD")))
    spec = ClaudeChatSpec(launcher, command_override="adapter")

    plan = asyncio.run(spec.prepare(AdHocLaunch(cwd=str(tmp_path)), ClaudeOptions()))

    assert os.path.samefile(plan.env["CLAUDE_CODE_EXECUTABLE"], exe)
    assert os.path.samefile(plan.env["PATH"].split(os.pathsep)[0], shim.parent)
