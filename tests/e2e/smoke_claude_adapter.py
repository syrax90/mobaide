"""Open a Claude chat session through the real, pinned ACP adapter, with the
hook settings that every Mobaide chat sends.

Not a pytest module: it needs Node.js and npm, downloads the adapter, and uses
the Claude Code that ``MOBAIDE_CLAUDE_BIN`` names. No login is needed:
``session/new`` sends nothing to the API.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from mobaide.acp.agents import ClaudeChatSpec
from mobaide.acp.install import INSTALL_POOL
from mobaide.acp.rpc import ERR_METHOD_NOT_FOUND, AcpConnection, AcpRpcError
from mobaide.core.claude_launcher import ClaudeLauncher, ClaudeOptions
from mobaide.core.cli_launcher import AdHocLaunch
from mobaide.core.hook_settings import chat_hook_settings

STEP_TIMEOUT = 120.0
# Nothing listens there: no hook runs before the first prompt.
HOOK_PORT = 9


async def _refuse(method: str, _params: Any) -> Any:
    raise AcpRpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method}")


async def smoke(work_dir: Path) -> None:
    project = work_dir / "my project"
    project.mkdir()
    launcher = ClaudeLauncher(hook_port=HOOK_PORT, hook_token="smoke")
    spec = ClaudeChatSpec(launcher, adapters_dir=work_dir / "acp-adapters")
    spec.check_ready()
    plan = await spec.prepare(AdHocLaunch(cwd=str(project)), ClaudeOptions())
    argv = plan.argv
    if plan.ensure_argv is not None:
        argv = await asyncio.get_running_loop().run_in_executor(INSTALL_POOL, plan.ensure_argv)
    print("resolved Claude Code:  ", launcher.resolve_binary())
    print("CLAUDE_CODE_EXECUTABLE:", plan.env.get("CLAUDE_CODE_EXECUTABLE"))
    print("adapter:               ", argv)

    conn = AcpConnection(
        argv,
        cwd=plan.process_cwd,
        env=plan.env,
        on_notification=lambda _method, _params: None,
        on_request=_refuse,
        name="claude-smoke",
    )
    await conn.start()
    try:
        await conn.request(
            "initialize", {"protocolVersion": 1, "clientCapabilities": {}}, STEP_TIMEOUT
        )
        options = {**plan.claude_sdk_options, "settings": chat_hook_settings("smoke", HOOK_PORT)}
        result = await conn.request(
            "session/new",
            {"cwd": plan.cwd, "mcpServers": [], "_meta": {"claudeCode": {"options": options}}},
            STEP_TIMEOUT,
        )
    except AcpRpcError as exc:
        sys.exit(f"the adapter answered with an error: {exc.to_wire()}\n{conn.stderr_tail()}")
    finally:
        await conn.close()
    session_id = result.get("sessionId") if isinstance(result, dict) else None
    if not session_id:
        sys.exit(f"session/new returned no sessionId: {result!r}")
    print("sessionId:             ", session_id)


def main() -> None:
    if not os.environ.get("MOBAIDE_CLAUDE_BIN"):
        sys.exit("set MOBAIDE_CLAUDE_BIN to the Claude Code to test")
    # Windows can hold a file of the closed adapter for a moment.
    with tempfile.TemporaryDirectory(prefix="mobaide smoke ", ignore_cleanup_errors=True) as tmp:
        asyncio.run(smoke(Path(tmp).resolve()))


if __name__ == "__main__":
    main()
