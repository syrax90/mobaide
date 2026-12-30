from __future__ import annotations

import asyncio
import os
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from mobaide.core.antigravity_launcher import AntigravityOptions
from mobaide.core.claude_launcher import AdHocLaunch, ClaudeLauncher, ClaudeOptions, LaunchSpec
from mobaide.core.codex_launcher import CodexOptions
from mobaide.core.copilot_launcher import CopilotOptions
from mobaide.core.cursor_launcher import CursorOptions
from mobaide.core import hook_settings
from mobaide.core.junie_launcher import JunieLauncher, JunieOptions
from mobaide.core.models import SessionConfig, SessionKind, SessionState
from mobaide.core.opencode_launcher import OpenCodeOptions
from mobaide.core.pi_launcher import PiOptions
from mobaide.core.pty_backend import FakePtyBackend
from mobaide.core.session_manager import MaxSessionsError, SessionManager
from mobaide.linear.worktree import WorktreeResult
from tests.conftest import IS_WINDOWS, default_shell


def _make_config(session_id: str) -> SessionConfig:
    return SessionConfig(
        session_id=session_id,
        command=default_shell(),
        rows=24,
        cols=80,
        scrollback_size=50,
    )


class TestSessionConfigRepr:
    def test_repr_hides_the_launch_env(self) -> None:
        """``create_session`` logs its config; the launch env holds the
        user's secrets."""
        config = SessionConfig(
            session_id="s1",
            command=["claude"],
            env={"ANTHROPIC_API_KEY": "sk-ant-secret"},
        )

        text = repr(config)

        assert "session_id='s1'" in text
        assert "sk-ant-secret" not in text


@pytest.mark.timeout(20)
class TestSessionManager:
    async def test_create_and_list(self) -> None:
        mgr = SessionManager(max_sessions=4)
        try:
            session = await mgr.create_session(_make_config("s1"))
            assert session.state == SessionState.RUNNING

            infos = mgr.list_sessions()
            assert len(infos) == 1
            assert infos[0].session_id == "s1"
        finally:
            await mgr.shutdown()

    async def test_max_sessions_enforcement(self) -> None:
        mgr = SessionManager(max_sessions=2)
        try:
            await mgr.create_session(_make_config("s1"))
            await mgr.create_session(_make_config("s2"))

            with pytest.raises(MaxSessionsError):
                await mgr.create_session(_make_config("s3"))
        finally:
            await mgr.shutdown()

    async def test_duplicate_session_id_rejected(self) -> None:
        mgr = SessionManager()
        try:
            await mgr.create_session(_make_config("dup"))

            with pytest.raises(ValueError, match="already exists"):
                await mgr.create_session(_make_config("dup"))
        finally:
            await mgr.shutdown()

    async def test_stop_session_removes_from_list(self) -> None:
        mgr = SessionManager()
        try:
            await mgr.create_session(_make_config("s1"))
            assert len(mgr.list_sessions()) == 1

            await mgr.stop_session("s1")
            assert len(mgr.list_sessions()) == 0
        finally:
            await mgr.shutdown()

    async def test_stop_all(self) -> None:
        mgr = SessionManager()
        try:
            await mgr.create_session(_make_config("s1"))
            await mgr.create_session(_make_config("s2"))
            assert len(mgr.list_sessions()) == 2

            await mgr.stop_all()
            assert len(mgr.list_sessions()) == 0
        finally:
            await mgr.shutdown()

    async def test_liveness_monitor_detects_crash(self) -> None:
        """Spawn a short-lived process and verify liveness monitor cleans it up."""
        mgr = SessionManager()
        try:
            if IS_WINDOWS:
                cmd = ["cmd.exe", "/c", "echo bye"]
            else:
                cmd = ["/bin/bash", "-c", "echo bye"]

            config = SessionConfig(
                session_id="crash-test",
                command=cmd,
                rows=24,
                cols=80,
                scrollback_size=50,
            )
            await mgr.create_session(config)

            # Start liveness monitor with short interval
            await mgr.start_liveness_monitor(interval=0.5)

            # Wait for the process to die and liveness to detect it
            deadline = asyncio.get_event_loop().time() + 8.0
            while asyncio.get_event_loop().time() < deadline:
                infos = mgr.list_sessions()
                if not infos:
                    break
                await asyncio.sleep(0.3)

            # Session should have been cleaned up
            assert len(mgr.list_sessions()) == 0
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestWorkspaceAwareLaunchBranching:
    """``create_session`` splits on ``claude_options`` when
    ``workspace_name`` is set. With claude_options → ``_apply_workspace_launch``
    overwrites command/cwd/env. Without claude_options → ``_resolve_workspace_cwd``
    only sets cwd, leaving the caller-supplied shell argv intact.
    """

    async def test_claude_options_present_invokes_launcher(self, tmp_path) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        launcher = MagicMock()
        launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=["claude", "--effort", "max"],
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )

        mgr = SessionManager(workspaces_store=store, launcher=launcher, backend_factory=FakePtyBackend)
        try:
            config = SessionConfig(
                session_id="claude-sess",
                command=default_shell(),
                rows=24,
                cols=80,
                scrollback_size=50,
                project_name="proj",
                claude_options=ClaudeOptions(),
            )
            await mgr.create_session(config)
            launcher.build.assert_awaited_once()
            assert config.command == ["claude", "--effort", "max"]
            assert config.env == {"X": "Y"}
        finally:
            await mgr.shutdown()

    async def test_no_claude_options_only_resolves_cwd(self, tmp_path) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        launcher = MagicMock()
        launcher.build = AsyncMock()

        mgr = SessionManager(workspaces_store=store, launcher=launcher)
        try:
            shell_argv = default_shell()
            config = SessionConfig(
                session_id="shell-sess",
                command=shell_argv,
                rows=24,
                cols=80,
                scrollback_size=50,
                project_name="proj",
                claude_options=None,
                kind=SessionKind.SHELL,
            )
            await mgr.create_session(config)
            launcher.build.assert_not_awaited()
            assert config.command == shell_argv
            assert config.cwd == str(tmp_path)
            assert mgr.list_sessions()[0].kind == SessionKind.SHELL
        finally:
            await mgr.shutdown()

    async def test_no_claude_options_unknown_workspace_raises_keyerror(self) -> None:
        store = MagicMock()
        store.get = MagicMock(return_value=None)
        mgr = SessionManager(workspaces_store=store, launcher=MagicMock())
        try:
            config = SessionConfig(
                session_id="missing",
                command=default_shell(),
                rows=24,
                cols=80,
                scrollback_size=50,
                project_name="ghost",
                claude_options=None,
            )
            with pytest.raises(KeyError, match="ghost"):
                await mgr.create_session(config)
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestCodexLaunchBranching:
    """``create_session`` routes a ``codex_options`` session to the Codex
    launcher (not the Claude one), for both workspace and ad-hoc targets, and
    raises a clear error when no Codex launcher is wired.
    """

    async def test_workspace_codex_options_invokes_codex_launcher(self, tmp_path) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        codex_launcher = MagicMock()
        # The returned argv must be a real spawnable command so the PTY start
        # succeeds on a host without ``codex`` installed; the dispatch (which
        # launcher / which options) is what this test pins, not the argv — that
        # is covered by ``test_codex_launcher``.
        codex_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            codex_launcher=codex_launcher,
        )
        try:
            config = SessionConfig(
                session_id="codex-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                codex_options=CodexOptions(),
                kind=SessionKind.CODEX,
            )
            await mgr.create_session(config)

            codex_launcher.build.assert_awaited_once()
            claude_launcher.build.assert_not_awaited()
            assert config.env == {"X": "Y"}
            # The Codex launcher received the workspace target + a CodexOptions.
            call = codex_launcher.build.await_args
            assert call.args[0] is workspace
            assert isinstance(call.args[1], CodexOptions)
            assert mgr.list_sessions()[0].kind == SessionKind.CODEX
        finally:
            await mgr.shutdown()

    async def test_adhoc_codex_dispatch_uses_adhoc_target_and_skips_store(
        self, tmp_path,
    ) -> None:
        store = MagicMock()
        store.get = MagicMock()
        codex_launcher = MagicMock()
        codex_launcher.build = AsyncMock(
            return_value=LaunchSpec(argv=default_shell(), cwd=str(tmp_path), env={}),
        )

        mgr = SessionManager(
            workspaces_store=store,
            launcher=MagicMock(),
            codex_launcher=codex_launcher,
        )
        try:
            config = SessionConfig(
                session_id="adhoc-codex",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                codex_options=CodexOptions(),
                kind=SessionKind.CODEX,
            )
            await mgr.create_session(config)

            codex_launcher.build.assert_awaited_once()
            store.get.assert_not_called()
            assert isinstance(codex_launcher.build.await_args.args[0], AdHocLaunch)
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestAntigravityLaunchBranching:
    """``create_session`` routes an ``antigravity_options`` session to the
    Antigravity launcher (not the Claude or Codex one), for both workspace and
    ad-hoc targets, and raises a clear error when no Antigravity launcher is
    wired.
    """

    async def test_workspace_antigravity_options_invokes_antigravity_launcher(
        self, tmp_path,
    ) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        antigravity_launcher = MagicMock()
        # The returned argv must be a real spawnable command so the PTY start
        # succeeds on a host without ``agy`` installed; the dispatch (which
        # launcher / which options) is what this test pins, not the argv — that
        # is covered by ``test_antigravity_launcher``.
        antigravity_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            antigravity_launcher=antigravity_launcher,
        )
        try:
            config = SessionConfig(
                session_id="antigravity-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                antigravity_options=AntigravityOptions(),
                kind=SessionKind.ANTIGRAVITY,
            )
            await mgr.create_session(config)

            antigravity_launcher.build.assert_awaited_once()
            claude_launcher.build.assert_not_awaited()
            assert config.env == {"X": "Y"}
            # The Antigravity launcher received the workspace target + an
            # AntigravityOptions.
            call = antigravity_launcher.build.await_args
            assert call.args[0] is workspace
            assert isinstance(call.args[1], AntigravityOptions)
            assert mgr.list_sessions()[0].kind == SessionKind.ANTIGRAVITY
        finally:
            await mgr.shutdown()

    async def test_adhoc_antigravity_dispatch_uses_adhoc_target_and_skips_store(
        self, tmp_path,
    ) -> None:
        store = MagicMock()
        store.get = MagicMock()
        antigravity_launcher = MagicMock()
        antigravity_launcher.build = AsyncMock(
            return_value=LaunchSpec(argv=default_shell(), cwd=str(tmp_path), env={}),
        )

        mgr = SessionManager(
            workspaces_store=store,
            launcher=MagicMock(),
            antigravity_launcher=antigravity_launcher,
        )
        try:
            config = SessionConfig(
                session_id="adhoc-antigravity",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                antigravity_options=AntigravityOptions(),
                kind=SessionKind.ANTIGRAVITY,
            )
            await mgr.create_session(config)

            antigravity_launcher.build.assert_awaited_once()
            store.get.assert_not_called()
            assert isinstance(
                antigravity_launcher.build.await_args.args[0], AdHocLaunch,
            )
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestOpenCodeLaunchBranching:
    """``create_session`` routes an ``opencode_options`` session to the
    OpenCode launcher (not a sibling's), and raises a clear error when no
    OpenCode launcher is wired.
    """

    async def test_workspace_opencode_options_invokes_opencode_launcher(
        self, tmp_path,
    ) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        antigravity_launcher = MagicMock()
        antigravity_launcher.build = AsyncMock()
        opencode_launcher = MagicMock()
        # A real spawnable command, so the PTY start succeeds on a host
        # without ``opencode``; the argv itself is covered by
        # ``test_opencode_launcher``.
        opencode_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )
        options = OpenCodeOptions(auto_approve=True)

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            antigravity_launcher=antigravity_launcher,
            opencode_launcher=opencode_launcher,
        )
        try:
            config = SessionConfig(
                session_id="opencode-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                opencode_options=options,
                kind=SessionKind.OPENCODE,
            )
            await mgr.create_session(config)

            opencode_launcher.build.assert_awaited_once()
            claude_launcher.build.assert_not_awaited()
            antigravity_launcher.build.assert_not_awaited()
            call = opencode_launcher.build.await_args
            assert call.args[0] is workspace
            assert call.args[1] is options
            assert config.env == {"X": "Y"}
            assert mgr.list_sessions()[0].kind == SessionKind.OPENCODE
        finally:
            await mgr.shutdown()

    async def test_no_opencode_launcher_fails_instead_of_running_another_cli(
        self, tmp_path,
    ) -> None:
        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        mgr = SessionManager(workspaces_store=MagicMock(), launcher=claude_launcher)
        try:
            config = SessionConfig(
                session_id="opencode-unwired",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                opencode_options=OpenCodeOptions(),
                kind=SessionKind.OPENCODE,
            )
            with pytest.raises(ValueError, match="OpenCode launcher"):
                await mgr.create_session(config)

            claude_launcher.build.assert_not_awaited()
            assert mgr.list_sessions() == []
        finally:
            await mgr.shutdown()

    async def test_connect_is_a_terminal_session_even_when_the_chat_view_is_asked_for(
        self, tmp_path,
    ) -> None:
        """``opencode auth login`` is an interactive terminal program: sent to
        the chat (ACP) path it would start an agent session instead of the
        sign-in."""

        class _ChatSpec:
            display_name = "OpenCode"
            prepared = 0

            async def prepare(self, target, options):
                type(self).prepared += 1
                raise AssertionError("a sign-in must not take the chat path")

        opencode_launcher = MagicMock()
        opencode_launcher.build = AsyncMock(
            return_value=LaunchSpec(argv=["does-not-run"], cwd=str(tmp_path), env={}),
        )
        options = OpenCodeOptions(connect=True)
        mgr = SessionManager(
            opencode_launcher=opencode_launcher,
            chat_agents={"opencode": _ChatSpec()},
            backend_factory=FakePtyBackend,
        )
        try:
            session = await mgr.create_session(
                SessionConfig(
                    session_id="opencode-connect",
                    command=[],
                    cwd=str(tmp_path),
                    opencode_options=options,
                    kind=SessionKind.OPENCODE,
                    ui="chat",
                )
            )

            assert _ChatSpec.prepared == 0
            assert getattr(session, "is_chat", False) is not True
            opencode_launcher.build.assert_awaited_once()
            assert opencode_launcher.build.await_args.args[1] is options
            (info,) = mgr.list_sessions()
            assert (info.kind, info.ui) == (SessionKind.OPENCODE, "terminal")
            # Its own exit is the end of the sign-in, not a crash.
            assert session._config.exits_when_done is True
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestCopilotLaunchBranching:
    """``create_session`` routes a ``copilot_options`` session to the Copilot
    launcher (not the Claude one), and raises a clear error when no Copilot
    launcher is wired.
    """

    async def test_workspace_copilot_options_invokes_copilot_launcher(
        self, tmp_path,
    ) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        copilot_launcher = MagicMock()
        # A real spawnable command, so the PTY start succeeds on a host
        # without ``copilot``; the argv is covered by ``test_copilot_launcher``.
        copilot_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )
        options = CopilotOptions(allow_all=True)

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            copilot_launcher=copilot_launcher,
        )
        try:
            config = SessionConfig(
                session_id="copilot-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                copilot_options=options,
                kind=SessionKind.COPILOT,
            )
            await mgr.create_session(config)

            copilot_launcher.build.assert_awaited_once()
            claude_launcher.build.assert_not_awaited()
            assert config.env == {"X": "Y"}
            call = copilot_launcher.build.await_args
            assert call.args[0] is workspace
            assert call.args[1] is options
            assert mgr.list_sessions()[0].kind == SessionKind.COPILOT
        finally:
            await mgr.shutdown()

    async def test_copilot_session_without_a_copilot_launcher_is_refused(
        self, tmp_path,
    ) -> None:
        """Without the check the session would start the caller's fallback
        command (a plain shell) under the Copilot kind."""
        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        mgr = SessionManager(launcher=claude_launcher)
        try:
            config = SessionConfig(
                session_id="copilot-unwired",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                copilot_options=CopilotOptions(),
                kind=SessionKind.COPILOT,
            )
            with pytest.raises(ValueError, match="Copilot launcher"):
                await mgr.create_session(config)

            claude_launcher.build.assert_not_awaited()
            assert mgr.list_sessions() == []
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestCursorLaunchBranching:
    """``create_session`` routes a ``cursor_options`` session to the Cursor
    launcher (not the Claude one), and raises a clear error when no Cursor
    launcher is wired.
    """

    async def test_workspace_cursor_options_invokes_cursor_launcher(
        self, tmp_path,
    ) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        copilot_launcher = MagicMock()
        copilot_launcher.build = AsyncMock()
        cursor_launcher = MagicMock()
        # A real spawnable command, so the PTY start succeeds on a host
        # without ``cursor-agent``; the argv is covered by ``test_cursor_launcher``.
        cursor_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )
        options = CursorOptions(force=True)

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            copilot_launcher=copilot_launcher,
            cursor_launcher=cursor_launcher,
        )
        try:
            config = SessionConfig(
                session_id="cursor-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                cursor_options=options,
                kind=SessionKind.CURSOR,
            )
            await mgr.create_session(config)

            cursor_launcher.build.assert_awaited_once()
            claude_launcher.build.assert_not_awaited()
            copilot_launcher.build.assert_not_awaited()
            assert config.env == {"X": "Y"}
            call = cursor_launcher.build.await_args
            assert call.args[0] is workspace
            assert call.args[1] is options
            assert mgr.list_sessions()[0].kind == SessionKind.CURSOR
        finally:
            await mgr.shutdown()

    async def test_cursor_session_without_a_cursor_launcher_is_refused(
        self, tmp_path,
    ) -> None:
        """Without the check the session would start the caller's fallback
        command (a plain shell) under the Cursor kind."""
        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        mgr = SessionManager(launcher=claude_launcher)
        try:
            config = SessionConfig(
                session_id="cursor-unwired",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                cursor_options=CursorOptions(),
                kind=SessionKind.CURSOR,
            )
            with pytest.raises(ValueError, match="Cursor launcher"):
                await mgr.create_session(config)

            claude_launcher.build.assert_not_awaited()
            assert mgr.list_sessions() == []
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestJunieLaunchBranching:
    """``create_session`` routes a ``junie_options`` session to the Junie
    launcher (not the Claude one), and raises a clear error when no Junie
    launcher is wired.
    """

    @pytest.mark.parametrize("hook_driven", [True, False], ids=["hooked", "hookless"])
    async def test_workspace_junie_options_invokes_junie_launcher(
        self, tmp_path, hook_driven,
    ) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        cursor_launcher = MagicMock()
        cursor_launcher.build = AsyncMock()
        junie_launcher = MagicMock()
        # A real spawnable command, so the PTY start succeeds on a host
        # without ``junie``; the argv is covered by ``test_junie_launcher``.
        junie_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
                hook_driven=hook_driven,
            ),
        )
        options = JunieOptions(plan_mode=True, brave=True)

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            cursor_launcher=cursor_launcher,
            junie_launcher=junie_launcher,
        )
        try:
            config = SessionConfig(
                session_id="junie-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                junie_options=options,
                kind=SessionKind.JUNIE,
            )
            await mgr.create_session(config)

            claude_launcher.build.assert_not_awaited()
            cursor_launcher.build.assert_not_awaited()
            assert config.env == {"X": "Y"}
            # Only the launch knows whether Junie got hooks; a session that
            # guessed by kind would miss or double its alerts.
            assert config.hook_driven is hook_driven
            call = junie_launcher.build.await_args
            assert call.args[0] is workspace
            assert call.args[1] is options
            assert mgr.list_sessions()[0].kind == SessionKind.JUNIE
        finally:
            await mgr.shutdown()

    async def test_junie_session_without_a_junie_launcher_is_refused(
        self, tmp_path,
    ) -> None:
        """Without the check the session would start the caller's fallback
        command (a plain shell) under the Junie kind."""
        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        mgr = SessionManager(launcher=claude_launcher)
        try:
            config = SessionConfig(
                session_id="junie-unwired",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                junie_options=JunieOptions(),
                kind=SessionKind.JUNIE,
            )
            with pytest.raises(ValueError, match="Junie launcher"):
                await mgr.create_session(config)

            claude_launcher.build.assert_not_awaited()
            assert mgr.list_sessions() == []
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestAdHocClaudeLaunchBranching:
    """``create_session`` dispatches to ``_apply_adhoc_launch`` when
    ``workspace_name is None`` AND ``claude_options is not None``. The
    launcher receives an :class:`AdHocLaunch` target, and the workspaces
    store must never be consulted — a custom-path session is by
    definition not a workspace."""

    async def test_adhoc_dispatch_invokes_launcher_with_adhoc_target(
        self, tmp_path,
    ) -> None:
        """Happy path: ``workspace_name=None`` plus ``claude_options`` routes
        through ``_apply_adhoc_launch``. The target passed to ``launcher.build``
        is an :class:`AdHocLaunch` carrying ``config.cwd``; ``config.command``,
        ``config.cwd``, and ``config.env`` are overwritten by ``LaunchSpec``."""
        store = MagicMock()
        store.get = MagicMock()

        launcher = MagicMock()
        launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=["claude", "--effort", "max"],
                cwd=str(tmp_path),
                env={"FOO": "bar"},
            ),
        )

        mgr = SessionManager(workspaces_store=store, launcher=launcher, backend_factory=FakePtyBackend)
        try:
            config = SessionConfig(
                session_id="adhoc-sess",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24,
                cols=80,
                scrollback_size=50,
                project_name=None,
                claude_options=ClaudeOptions(),
            )
            await mgr.create_session(config)

            launcher.build.assert_awaited_once()
            call = launcher.build.await_args
            assert call is not None
            target = call.args[0]
            assert isinstance(target, AdHocLaunch)
            assert target.cwd == str(tmp_path)

            assert config.command == ["claude", "--effort", "max"]
            assert config.cwd == str(tmp_path)
            assert config.env == {"FOO": "bar"}

            store.get.assert_not_called()
        finally:
            await mgr.shutdown()

    async def test_adhoc_dispatch_without_cwd_raises_value_error(self) -> None:
        """Defense-in-depth: router/relay pre-validate ``cwd``, but if a
        future caller still slips through with ``cwd=None`` and
        ``claude_options`` set, the manager must reject it with a
        :class:`ValueError` (mapped to 400) — not crash inside
        ``AdHocLaunch(cwd=None)``."""
        launcher = MagicMock()
        launcher.build = AsyncMock()
        mgr = SessionManager(launcher=launcher)
        try:
            config = SessionConfig(
                session_id="adhoc-no-cwd",
                command=default_shell(),
                cwd=None,
                rows=24, cols=80, scrollback_size=50,
                project_name=None,
                claude_options=ClaudeOptions(),
            )
            with pytest.raises(ValueError, match="cwd"):
                await mgr.create_session(config)
            launcher.build.assert_not_awaited()
        finally:
            await mgr.shutdown()

    async def test_no_workspace_no_claude_options_skips_both_branches(
        self, tmp_path,
    ) -> None:
        """When both ``workspace_name`` and ``claude_options`` are ``None``,
        the dispatch matrix falls through to the raw Terminal path — no
        launcher build, no workspace lookup, ``config.command/cwd/env``
        survive as caller-supplied. Pins the dispatch matrix's else-arm
        so a future refactor that adds an accidental side-effect on the
        bare-cwd Terminal path is caught."""
        store = MagicMock()
        store.get = MagicMock()
        launcher = MagicMock()
        launcher.build = AsyncMock()

        mgr = SessionManager(workspaces_store=store, launcher=launcher)
        try:
            shell_argv = default_shell()
            config = SessionConfig(
                session_id="raw-term",
                command=shell_argv,
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                project_name=None,
                claude_options=None,
                kind=SessionKind.SHELL,
            )
            await mgr.create_session(config)
            launcher.build.assert_not_awaited()
            store.get.assert_not_called()
            assert config.command == shell_argv
            assert config.cwd == str(tmp_path)
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestTerminalWorktreeResolution:
    """Terminal mode (``claude_options=None`` + ``workspace_name`` set) creates a
    real git worktree when ``config.worktree`` is requested, mirroring
    ``ClaudeLauncher``'s Standard-mode guards while keeping the session
    ``SessionKind.SHELL``. ``safe_path_exists`` runs the real ``Path.exists``,
    so the git-workspace cases materialise a ``.git`` entry under ``tmp_path``;
    the ``WorktreeManager`` is an ``AsyncMock`` so no real ``git`` runs.
    """

    @staticmethod
    def _store_for(workspace_name: str, workspace_path: str) -> MagicMock:
        workspace = MagicMock()
        workspace.name = workspace_name
        workspace.path = workspace_path
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)
        return store

    @staticmethod
    def _shell_config(session_id: str, workspace_name: str, **kwargs) -> SessionConfig:
        return SessionConfig(
            session_id=session_id,
            command=default_shell(),
            rows=24,
            cols=80,
            scrollback_size=50,
            project_name=workspace_name,
            claude_options=None,
            kind=SessionKind.SHELL,
            **kwargs,
        )

    async def test_worktree_on_git_workspace_resolves_cwd_to_worktree(
        self, tmp_path,
    ) -> None:
        """``worktree=True`` over a git workspace resolves ``config.cwd`` to the
        worktree path the manager returns — not the workspace root — and the
        session stays ``SHELL``. The launcher is never consulted."""
        (tmp_path / ".git").mkdir()
        store = self._store_for("proj", str(tmp_path))

        # The resolved cwd must be a real directory: create_session spawns a
        # PTY into config.cwd, so a non-existent worktree path would fail in
        # the backend rather than at cwd resolution.
        worktree_dir = tmp_path / "wt" / "feature-x"
        worktree_dir.mkdir(parents=True)
        worktree_path = str(worktree_dir)
        worktree_mgr = AsyncMock()
        worktree_mgr.create_worktree.return_value = WorktreeResult(
            path=worktree_path, is_new=True, branch="feature/x",
        )

        launcher = MagicMock()
        launcher.build = AsyncMock()

        mgr = SessionManager(
            workspaces_store=store, launcher=launcher, worktree_mgr=worktree_mgr,
        )
        try:
            config = self._shell_config(
                "wt-on", "proj", worktree=True, branch_name="feature/x",
            )
            await mgr.create_session(config)

            worktree_mgr.create_worktree.assert_awaited_once()
            call = worktree_mgr.create_worktree.await_args
            # create_standard_worktree(mgr, workspace_root, branch) ->
            # mgr.create_worktree(slug, workspace_root, branch_name=branch)
            assert call.args[0] == "feature-x"  # convert_to_worktree_slug("", "feature/x")
            assert call.args[1] == str(tmp_path)
            assert call.kwargs["branch_name"] == "feature/x"

            launcher.build.assert_not_awaited()
            assert config.cwd == worktree_path
            assert mgr.list_sessions()[0].kind == SessionKind.SHELL
        finally:
            await mgr.shutdown()

    @pytest.mark.parametrize(
        ("lookup", "expected"),
        [
            pytest.param("feature/x", "feature/x", id="linked_worktree"),
            pytest.param(RuntimeError("git worktree list failed"), None, id="lookup_fails"),
        ],
    )
    async def test_worktree_session_reports_the_branch_checked_out_there(
        self, tmp_path, lookup, expected,
    ) -> None:
        """``worktree_branch`` is what makes clients offer the worktree removal
        on stop. A failed lookup must not fail the launch; it only drops the
        offer."""
        (tmp_path / ".git").mkdir()
        store = self._store_for("proj", str(tmp_path))
        worktree_dir = tmp_path / "wt" / "feature-x"
        worktree_dir.mkdir(parents=True)
        worktree_mgr = AsyncMock()
        worktree_mgr.create_worktree.return_value = WorktreeResult(
            path=str(worktree_dir), is_new=True, branch="feature/x",
        )
        if isinstance(lookup, Exception):
            worktree_mgr.linked_worktree_branch.side_effect = lookup
        else:
            worktree_mgr.linked_worktree_branch.return_value = lookup

        mgr = SessionManager(
            workspaces_store=store, launcher=MagicMock(), worktree_mgr=worktree_mgr,
        )
        try:
            await mgr.create_session(self._shell_config(
                "wt-branch", "proj", worktree=True, branch_name="feature/x",
            ))

            assert worktree_mgr.linked_worktree_branch.await_args.args == (
                str(tmp_path), str(worktree_dir),
            )
            assert mgr.list_sessions()[0].worktree_branch == expected
        finally:
            await mgr.shutdown()

    async def test_worktree_on_git_workspace_blank_branch_uses_terminal_prefix(
        self, tmp_path,
    ) -> None:
        """A blank/``None`` ``branch_name`` falls back to a unique
        ``terminal-session-<hex>`` branch (the SHELL path passes
        ``fallback_prefix="terminal-session"``), never the Claude default."""
        (tmp_path / ".git").mkdir()
        store = self._store_for("proj", str(tmp_path))

        worktree_dir = tmp_path / "wt"
        worktree_dir.mkdir()
        worktree_mgr = AsyncMock()
        worktree_mgr.create_worktree.return_value = WorktreeResult(
            path=str(worktree_dir), is_new=True, branch="terminal-session-abc",
        )

        mgr = SessionManager(
            workspaces_store=store, launcher=MagicMock(), worktree_mgr=worktree_mgr,
        )
        try:
            config = self._shell_config(
                "wt-blank", "proj", worktree=True, branch_name=None,
            )
            await mgr.create_session(config)

            call = worktree_mgr.create_worktree.await_args
            branch = call.kwargs["branch_name"]
            assert branch.startswith("terminal-session-")
            assert branch != "terminal-session-"  # a hex suffix was appended
            assert config.cwd == str(worktree_dir)
        finally:
            await mgr.shutdown()

    async def test_worktree_on_non_git_workspace_falls_back_to_workspace_root(
        self, tmp_path,
    ) -> None:
        """``worktree=True`` for a workspace with no ``.git`` is downgraded to the
        workspace root (stale-client guard) and the ``WorktreeManager`` is never
        invoked."""
        # No ``.git`` is created under tmp_path -> safe_path_exists is False.
        store = self._store_for("proj", str(tmp_path))

        worktree_mgr = AsyncMock()

        mgr = SessionManager(
            workspaces_store=store, launcher=MagicMock(), worktree_mgr=worktree_mgr,
        )
        try:
            config = self._shell_config("wt-nongit", "proj", worktree=True)
            await mgr.create_session(config)

            assert config.cwd == str(tmp_path)
            worktree_mgr.create_worktree.assert_not_awaited()
        finally:
            await mgr.shutdown()

    async def test_worktree_false_resolves_workspace_root_without_manager(
        self, tmp_path,
    ) -> None:
        """Regression companion to ``test_no_claude_options_only_resolves_cwd``:
        with ``worktree`` defaulted ``False``, even a git workspace resolves to
        the workspace root and never touches the (here ``None``) manager."""
        (tmp_path / ".git").mkdir()
        store = self._store_for("proj", str(tmp_path))

        mgr = SessionManager(
            workspaces_store=store, launcher=MagicMock(), worktree_mgr=None,
        )
        try:
            config = self._shell_config("wt-off", "proj")  # worktree defaults False
            await mgr.create_session(config)
            assert config.cwd == str(tmp_path)
        finally:
            await mgr.shutdown()


class _DeadBackend:
    """Minimal :class:`PtyBackend` stub reporting a dead process.

    ``_check_liveness`` consults ``is_alive()`` and ``get_pid()`` on the
    backend and closes it when it drops the crashed session, so this stub is
    enough to drive the RUNNING → CRASHED transition without spawning a real
    process.
    """

    def is_alive(self) -> bool:
        return False

    def get_pid(self) -> int | None:
        return 4242

    def close(self) -> None:
        return None


def _crashable_session(session_id: str) -> TerminalSession:
    from mobaide.core.session import TerminalSession

    session = TerminalSession(_make_config(session_id), backend=_DeadBackend())
    session._state = SessionState.RUNNING
    return session


class TestLivenessExitReason:
    """When ``_check_liveness`` flips a dead session to CRASHED it must
    stamp ``_exit_reason`` so the wire snapshot for an unexpected death is
    non-null — without clobbering a reason a SessionEnd hook already set.
    """

    async def test_crash_sets_process_exited_reason(self) -> None:
        mgr = SessionManager()
        session = _crashable_session("s1")
        mgr._sessions["s1"] = session
        try:
            await mgr._check_liveness()
            assert session.state == SessionState.CRASHED
            assert session._exit_reason == "process_exited"
        finally:
            await mgr.shutdown()

    async def test_crash_does_not_overwrite_hook_supplied_reason(self) -> None:
        mgr = SessionManager()
        session = _crashable_session("s1")
        session._exit_reason = "clear"  # e.g. a SessionEnd hook landed first
        mgr._sessions["s1"] = session
        try:
            await mgr._check_liveness()
            assert session.state == SessionState.CRASHED
            assert session._exit_reason == "clear"
        finally:
            await mgr.shutdown()


class _FakeChatSession:
    """Stands in for ``ChatSession``: registers without spawning an adapter."""

    is_chat = True
    created = 0

    def __init__(
        self, config, plan, *, agent_title, load_session_id=None, attention_dedupe=None,
        fork_opener=None, records=None, restored=None, continue_allowed=None,
        cards_allowed=None,
    ) -> None:
        type(self).created += 1
        self.session_id = config.session_id
        self._kind = config.kind
        self.acp_session_id = load_session_id
        self.attention_dedupe = attention_dedupe
        self.fork_opener = fork_opener
        self.cards_allowed = cards_allowed

    def to_info(self):
        return MagicMock(kind=self._kind)

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None


class _SlowChatSpec:
    """A chat agent whose ``prepare`` yields, as the real ones do."""

    display_name = "Claude Code"

    def check_ready(self) -> None:
        return None

    async def prepare(self, target, options):
        from mobaide.acp.agents import ChatLaunchPlan

        await asyncio.sleep(0.01)
        return ChatLaunchPlan(argv=["fake-acp"], env={}, cwd=str(target.cwd))


@pytest.mark.timeout(20)
class TestChatResumeReuse:
    async def test_concurrent_resumes_of_one_stored_session_share_one_session(
        self, tmp_path, monkeypatch
    ) -> None:
        """Both resumes pass the early lookup while ``prepare`` awaits; the
        recheck under the lock hands the second the first one's session."""
        import mobaide.acp.session as acp_session

        _FakeChatSession.created = 0
        monkeypatch.setattr(acp_session, "ChatSession", _FakeChatSession)
        mgr = SessionManager(chat_agents={"claude": _SlowChatSpec()})

        def config(session_id: str) -> SessionConfig:
            return SessionConfig(
                session_id=session_id,
                command=[],
                cwd=str(tmp_path),
                ui="chat",
                chat_resume_id="stored-1",
            )

        try:
            first, second = await asyncio.gather(
                mgr.create_session(config("chat-a")),
                mgr.create_session(config("chat-b")),
            )

            assert first is second
            assert _FakeChatSession.created == 1
            assert len(mgr._sessions) == 1
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestSharedTurnDedupe:
    async def test_terminal_and_chat_sessions_share_one_dedupe(
        self, tmp_path, monkeypatch
    ) -> None:
        """A chat and a terminal showing one live Codex thread can only pair
        their alerts through the same instance."""
        import mobaide.acp.session as acp_session

        monkeypatch.setattr(acp_session, "ChatSession", _FakeChatSession)
        mgr = SessionManager(
            chat_agents={"claude": _SlowChatSpec()}, backend_factory=FakePtyBackend
        )
        try:
            terminal = await mgr.create_session(
                SessionConfig(
                    session_id="term",
                    command=["does-not-run"],
                    cwd=str(tmp_path),
                    kind=SessionKind.SHELL,
                )
            )
            chat = await mgr.create_session(
                SessionConfig(session_id="chat", command=[], cwd=str(tmp_path), ui="chat")
            )

            assert terminal._attention_dedupe is not None
            assert chat.attention_dedupe is terminal._attention_dedupe
        finally:
            await mgr.shutdown()


class _PlanRecordingChatSession(_FakeChatSession):
    plans: list = []

    def __init__(self, config, plan, **kwargs) -> None:
        super().__init__(config, plan, **kwargs)
        type(self).plans.append(plan)


class _GatedChatSpec:
    """A chat agent that asks before it opens a folder it does not trust."""

    display_name = "GitHub Copilot"

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.targets: list = []
        self._env = env or {}

    def check_ready(self) -> None:
        return None

    async def prepare(self, target, options):
        from mobaide.acp.agents import ChatLaunchPlan

        self.targets.append(target)
        return ChatLaunchPlan(
            argv=["fake-acp"], env=dict(self._env), cwd=str(target.path), trust=object(),  # type: ignore[arg-type]
        )


@pytest.mark.timeout(20)
class TestAgentSideChatLaunch:
    @pytest.mark.parametrize("trust_folder", [True, False], ids=["scan-worktree", "default"])
    async def test_the_launch_target_replaces_the_store_and_only_the_flag_skips_the_ask(
        self, tmp_path, monkeypatch, trust_folder
    ) -> None:
        """Auto Scan opens a chat in the worktree it made, which the store
        does not know; any other chat still asks before an untrusted folder."""
        import mobaide.acp.session as acp_session
        from mobaide.core.workspaces_config import WorkspaceConfig

        _PlanRecordingChatSession.plans = []
        monkeypatch.setattr(acp_session, "ChatSession", _PlanRecordingChatSession)
        spec = _GatedChatSpec()
        mgr = SessionManager(chat_agents={"copilot": spec})
        worktree = WorkspaceConfig(name="app", path=str(tmp_path / "wt" / "gh-7"))
        try:
            await mgr.create_session(
                SessionConfig(
                    session_id="scan-chat",
                    command=[],
                    cwd=worktree.path,
                    kind=SessionKind.COPILOT,
                    ui="chat",
                    copilot_options=CopilotOptions(initial_prompt="Fix #7"),
                    chat_launch_target=worktree,
                    trust_folder=trust_folder,
                )
            )

            assert spec.targets == [worktree]
            [plan] = _PlanRecordingChatSession.plans
            assert (plan.trust is None) is trust_folder
        finally:
            await mgr.shutdown()

    @pytest.mark.parametrize(
        ("append", "expected"),
        [
            ("/opt/gh/bin", f"/usr/bin{os.pathsep}/opt/gh/bin"),
            ("/usr/bin", "/usr/bin"),
            (None, "/usr/bin"),
        ],
        ids=["gh-folder-last", "already-on-path", "none"],
    )
    async def test_the_path_folder_goes_last_on_the_chat_agent_path(
        self, tmp_path, monkeypatch, append, expected
    ) -> None:
        """Auto Scan's ``gh`` must reach the chat agent without changing
        which ``python3``, ``node`` or ``git`` it resolves."""
        import mobaide.acp.session as acp_session
        from mobaide.core.workspaces_config import WorkspaceConfig

        _PlanRecordingChatSession.plans = []
        monkeypatch.setattr(acp_session, "ChatSession", _PlanRecordingChatSession)
        spec = _GatedChatSpec(env={"PATH": "/usr/bin"})
        mgr = SessionManager(chat_agents={"copilot": spec})
        try:
            await mgr.create_session(
                SessionConfig(
                    session_id="scan-chat",
                    command=[],
                    cwd=str(tmp_path),
                    kind=SessionKind.COPILOT,
                    ui="chat",
                    copilot_options=CopilotOptions(initial_prompt="Fix #7"),
                    chat_launch_target=WorkspaceConfig(name="app", path=str(tmp_path)),
                    chat_path_append=append,
                )
            )

            [plan] = _PlanRecordingChatSession.plans
            assert plan.env["PATH"] == expected
        finally:
            await mgr.shutdown()


class _ForkRecordingChatSession(_FakeChatSession):
    made: list = []

    def __init__(self, config, plan, **kwargs) -> None:
        super().__init__(config, plan, **kwargs)
        self.config, self.plan = config, plan
        type(self).made.append(self)

    def to_info(self):
        return MagicMock(session_id=self.session_id, kind=self._kind)


class _WorktreeChatSpec:
    """A chat agent that makes a new worktree when its options ask for one."""

    display_name = "Claude Code"

    def __init__(self, worktree: str) -> None:
        self.worktree = worktree
        self.launches: list = []

    def check_ready(self) -> None:
        return None

    async def prepare(self, target, options):
        from mobaide.acp.agents import ChatLaunchPlan, ConfigIntent

        self.launches.append((target, options))
        cwd = self.worktree if getattr(options, "worktree", False) else target.path
        return ChatLaunchPlan(
            argv=["fake-acp"], env={}, cwd=cwd, trust=object(),  # type: ignore[arg-type]
            initial_config=[ConfigIntent("smart", option_id="model")],
        )


@pytest.mark.timeout(20)
class TestRichAnswersOptIn:
    @pytest.mark.parametrize(
        ("asked", "supported", "lent"),
        [(True, True, True), (True, False, False), (False, True, False)],
        ids=["on", "agent without support", "not asked"],
    )
    async def test_the_plan_lends_the_tool_only_when_asked_of_an_agent_with_support(
        self, tmp_path, monkeypatch, asked, supported, lent
    ) -> None:
        import mobaide.acp.session as acp_session

        _ForkRecordingChatSession.made = []
        monkeypatch.setattr(acp_session, "ChatSession", _ForkRecordingChatSession)
        spec = _SlowChatSpec()
        spec.rich_answers = supported  # type: ignore[attr-defined]
        mgr = SessionManager(chat_agents={"claude": spec})
        try:
            await mgr.create_session(
                SessionConfig(session_id="chat", command=[], cwd=str(tmp_path), ui="chat", rich_answers=asked)
            )

            [session] = _ForkRecordingChatSession.made
            assert session.plan.rich_answers is lent
        finally:
            await mgr.shutdown()

    async def test_a_chat_session_reads_the_relay_switch_of_its_manager(self, tmp_path, monkeypatch) -> None:
        import mobaide.acp.session as acp_session

        _ForkRecordingChatSession.made = []
        monkeypatch.setattr(acp_session, "ChatSession", _ForkRecordingChatSession)
        mgr = SessionManager(chat_agents={"claude": _SlowChatSpec()})
        try:
            await mgr.create_session(SessionConfig(session_id="chat", command=[], cwd=str(tmp_path), ui="chat"))
            [session] = _ForkRecordingChatSession.made

            assert session.cards_allowed() is True
            mgr.rich_answers_allowed = False
            assert session.cards_allowed() is False
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestChatFork:
    async def test_a_fork_opens_in_the_worktree_of_its_chat_with_the_settings_in_use(
        self, tmp_path, monkeypatch
    ) -> None:
        """The fork goes on where its chat works (that worktree, never a new
        one), on the forked conversation and with the chat's current config
        in place of the launch choices; the folder needs no trust prompt."""
        import mobaide.acp.session as acp_session
        from mobaide.acp.agents import ConfigIntent
        from mobaide.core.workspaces_config import WorkspaceConfig

        _ForkRecordingChatSession.made = []
        monkeypatch.setattr(acp_session, "ChatSession", _ForkRecordingChatSession)
        worktree = str(tmp_path / "wt" / "feature-x")
        spec = _WorktreeChatSpec(worktree)
        mgr = SessionManager(
            chat_agents={"claude": spec},
            session_dto_factory=lambda info: {"session_id": info.session_id},
        )
        in_use = [ConfigIntent("fast", option_id="model", category="model")]
        try:
            await mgr.create_session(
                SessionConfig(
                    session_id="source",
                    command=[],
                    cwd=str(tmp_path),
                    kind=SessionKind.CLAUDE,
                    ui="chat",
                    claude_options=ClaudeOptions(worktree=True, branch_name="feature/x"),
                    chat_launch_target=WorkspaceConfig(name="app", path=str(tmp_path)),
                    worktree_branch="feature/x",
                )
            )
            [source] = _ForkRecordingChatSession.made

            row = await source.fork_opener("fork-1", "sha256:abc", in_use)

            [_, fork] = _ForkRecordingChatSession.made
            assert row == {"session_id": fork.session_id}
            assert fork.session_id != "source"
            assert {s.session_id for s in mgr.list_sessions()} == {"source", fork.session_id}
            target, options = spec.launches[1]
            assert target.path == worktree
            assert options.worktree is False
            assert fork.config.cwd == worktree
            assert fork.acp_session_id == "fork-1"
            assert fork.config.chat_fork_answer == "sha256:abc"
            assert fork.config.chat_title_prefix == "Fork: "
            assert fork.config.kind == SessionKind.CLAUDE
            assert fork.config.worktree_branch == "feature/x"
            assert fork.plan.initial_config == in_use
            assert fork.plan.trust is None
            assert source.plan.trust is not None
        finally:
            await mgr.shutdown()

    async def test_a_fork_keeps_the_rich_answers_choice(self, tmp_path, monkeypatch) -> None:
        import mobaide.acp.session as acp_session
        from mobaide.core.workspaces_config import WorkspaceConfig

        _ForkRecordingChatSession.made = []
        monkeypatch.setattr(acp_session, "ChatSession", _ForkRecordingChatSession)
        spec = _WorktreeChatSpec(str(tmp_path / "wt"))
        spec.rich_answers = True  # type: ignore[attr-defined]
        mgr = SessionManager(
            chat_agents={"claude": spec},
            session_dto_factory=lambda info: {"session_id": info.session_id},
        )
        try:
            await mgr.create_session(
                SessionConfig(
                    session_id="source",
                    command=[],
                    cwd=str(tmp_path),
                    kind=SessionKind.CLAUDE,
                    ui="chat",
                    chat_launch_target=WorkspaceConfig(name="app", path=str(tmp_path)),
                    rich_answers=True,
                )
            )
            [source] = _ForkRecordingChatSession.made

            await source.fork_opener("fork-1", "sha256:abc", [])

            [_, fork] = _ForkRecordingChatSession.made
            assert source.plan.rich_answers is True
            assert (fork.config.rich_answers, fork.plan.rich_answers) == (True, True)
        finally:
            await mgr.shutdown()



class TestLivenessFinishedCommand:
    """A session whose command is meant to end (a sign-in) leaves the list
    like one the user stopped: no crash, the removed hook runs, and the
    clients get a session list without its row."""

    async def test_a_finished_sign_in_is_removed_and_announced(self) -> None:
        published: list[list[str]] = []

        class _Bus:
            def publish(self, topic, payload):
                if topic == "sessions.changed":
                    published.append([s["session_id"] for s in payload["sessions"]])

        removed: list[str] = []
        mgr = SessionManager(event_bus=_Bus(), on_session_removed=removed.append)
        session = _crashable_session("signin")
        session._config.exits_when_done = True
        mgr._sessions["signin"] = session
        try:
            # The process is gone, but the reader has not read the last
            # output yet: the monitor must leave the ending to the reader.
            await mgr._check_liveness()

            assert session.state == SessionState.RUNNING
            assert [info.session_id for info in mgr.list_sessions()] == ["signin"]
            assert (removed, published) == ([], [])

            session._state = SessionState.STOPPED  # the reader finished
            await mgr._check_liveness()

            assert session._exit_reason is None
            assert removed == ["signin"]
            assert published == [[]]
        finally:
            await mgr.shutdown()

    async def test_a_crashed_session_is_still_cleaned_up_without_an_announcement(self) -> None:
        removed: list[str] = []
        mgr = SessionManager(on_session_removed=removed.append)
        mgr._sessions["s1"] = _crashable_session("s1")
        try:
            await mgr._check_liveness()
            await mgr._check_liveness()

            assert mgr.list_sessions() == []
            assert removed == []
        finally:
            await mgr.shutdown()


@pytest.mark.timeout(20)
class TestPiLaunchBranching:
    """``create_session`` routes a ``pi_options`` session to the Pi launcher
    (not the Claude one), and raises a clear error when no Pi launcher is
    wired.
    """

    async def test_workspace_pi_options_invokes_pi_launcher(
        self, tmp_path,
    ) -> None:
        workspace = MagicMock()
        workspace.name = "proj"
        workspace.path = str(tmp_path)
        store = MagicMock()
        store.get = MagicMock(return_value=workspace)

        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        pi_launcher = MagicMock()
        # A real spawnable command, so the PTY start succeeds on a host
        # without ``pi``; the argv is covered by ``test_pi_launcher``.
        pi_launcher.build = AsyncMock(
            return_value=LaunchSpec(
                argv=default_shell(),
                cwd=str(tmp_path),
                env={"X": "Y"},
            ),
        )
        options = PiOptions(worktree=True)

        mgr = SessionManager(
            workspaces_store=store,
            launcher=claude_launcher,
            pi_launcher=pi_launcher,
        )
        try:
            config = SessionConfig(
                session_id="pi-sess",
                command=default_shell(),
                rows=24, cols=80, scrollback_size=50,
                project_name="proj",
                pi_options=options,
                kind=SessionKind.PI,
            )
            await mgr.create_session(config)

            pi_launcher.build.assert_awaited_once()
            claude_launcher.build.assert_not_awaited()
            assert config.env == {"X": "Y"}
            call = pi_launcher.build.await_args
            assert call.args[0] is workspace
            assert call.args[1] is options
            assert mgr.list_sessions()[0].kind == SessionKind.PI
        finally:
            await mgr.shutdown()

    async def test_pi_session_without_a_pi_launcher_is_refused(
        self, tmp_path,
    ) -> None:
        """Without the check the session would start the caller's fallback
        command (a plain shell) under the Pi kind."""
        claude_launcher = MagicMock()
        claude_launcher.build = AsyncMock()
        mgr = SessionManager(launcher=claude_launcher)
        try:
            config = SessionConfig(
                session_id="pi-unwired",
                command=default_shell(),
                cwd=str(tmp_path),
                rows=24, cols=80, scrollback_size=50,
                pi_options=PiOptions(),
                kind=SessionKind.PI,
            )
            with pytest.raises(ValueError, match="Pi launcher"):
                await mgr.create_session(config)

            claude_launcher.build.assert_not_awaited()
            assert mgr.list_sessions() == []
        finally:
            await mgr.shutdown()


class TestJunieHookConfigCleanup:
    """Junie fires ``SessionEnd`` on ``/restart`` too, and the shim then
    relaunches it with the same ``--config-location``, so the manager, not
    that hook, deletes the file when the session goes. A Claude session's file
    at the same path is the hook router's to delete."""

    @pytest.fixture(autouse=True)
    def _hooks_tmp(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(hook_settings.tempfile, "gettempdir", lambda: str(tmp_path))

    @staticmethod
    def _manager() -> SessionManager:
        return SessionManager(
            junie_launcher=JunieLauncher(hook_port=9100, hook_token="tok"),
            backend_factory=FakePtyBackend,
        )

    @pytest.mark.parametrize(
        ("kind", "removed"),
        [(SessionKind.JUNIE, True), (SessionKind.CLAUDE, False)],
        ids=["junie", "claude"],
    )
    async def test_stopping_a_session(self, kind, removed) -> None:
        path = hook_settings.write_junie_session_hooks("s1", 9100)
        mgr = self._manager()
        try:
            config = _make_config("s1")
            config.kind = kind
            await mgr.create_session(config)

            await mgr.stop_session("s1")

            assert path.exists() is not removed
        finally:
            await mgr.shutdown()

    async def test_a_crashed_junie_session_is_cleaned_up(self) -> None:
        from mobaide.core.session import TerminalSession

        path = hook_settings.write_junie_session_hooks("s1", 9100)
        mgr = self._manager()
        config = _make_config("s1")
        config.kind = SessionKind.JUNIE
        session = TerminalSession(config, backend=_DeadBackend())
        session._state = SessionState.RUNNING
        mgr._sessions["s1"] = session
        try:
            await mgr._check_liveness()
            await mgr._check_liveness()

            assert mgr.list_sessions() == []
            assert not path.exists()
        finally:
            await mgr.shutdown()



class _RecordingBus:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic, payload) -> None:
        self.published.append((topic, payload))


class TestLivenessProcessExitAttention:
    """The liveness poller is the other place a dead child is noticed. Its
    ``ended`` must reach the clients, and the fanout publishes it only while
    the session is still listed."""

    @pytest.mark.parametrize(
        ("kind", "alerts"),
        [
            (SessionKind.CODEX, True),
            (SessionKind.ANTIGRAVITY, True),
            (SessionKind.CLAUDE, False),
            (SessionKind.SHELL, False),
        ],
        ids=["codex", "antigravity", "claude", "shell"],
    )
    async def test_a_dead_cli_alerts_before_its_row_goes(self, kind, alerts) -> None:
        from mobaide.agent.ws.event_fanout import SessionEventFanout
        from mobaide.core.session import TerminalSession

        bus = _RecordingBus()
        mgr = SessionManager()
        config = _make_config("s1")
        config.kind = kind
        session = TerminalSession(config, backend=_DeadBackend())
        session._state = SessionState.RUNNING
        mgr._sessions["s1"] = session
        fanout = SessionEventFanout(session, get_sessions=mgr.list_sessions, event_bus=bus)
        sub = fanout.subscribe()
        fanout.start()
        try:
            await mgr._check_liveness()

            expected = ["error", "attention"] if alerts else ["error"]
            received = [
                (await asyncio.wait_for(sub.get(), timeout=2.0)).event_type
                for _ in expected
            ]
            await asyncio.sleep(0)
            assert received == expected
            ended = [
                (p["session"]["attention"], p["session"]["exit_reason"])
                for topic, p in bus.published
                if topic == "session.attention"
            ]
            assert ended == ([("ended", "process_exited")] if alerts else [])

            # The reader reaching EOF after the poller adds nothing.
            session.mark_process_exited()
            assert session.event_queue.empty()

            await mgr._check_liveness()
            assert mgr.list_sessions() == []
        finally:
            fanout.stop()
            await asyncio.gather(fanout._task, return_exceptions=True)
            await mgr.shutdown()


class _ExitingBackend:
    """A terminal child that exits on cue, read on the thread path.

    ``exit(read_ends=False)`` is a child that leaves a process holding the PTY
    slave (a grandchild on Linux): the child is gone, but the read on the
    master stays blocked until ``end_read()``.
    """

    def __init__(self) -> None:
        self._alive = False
        self._read_ends = threading.Event()
        self.reading = threading.Event()
        self.closed = threading.Event()
        self.signals: list[bool] = []

    def spawn(self, cmd, cwd, env, rows, cols) -> None:
        self._alive = True

    def read(self, size: int = 4096) -> bytes:
        self.reading.set()
        self._read_ends.wait()
        return b""

    def write(self, data: bytes) -> None:
        return None

    def resize(self, rows: int, cols: int) -> None:
        return None

    def is_alive(self) -> bool:
        return self._alive

    def get_pid(self) -> int | None:
        return 4242

    def wait_exit(self, timeout: float) -> int | None:
        return None if self._alive else 0

    def line_clear_keys(self) -> bytes | None:
        return None

    def terminate(self, force: bool = False, *, hangup: bool = False) -> None:
        self.signals.append(force)
        self._alive = False
        self._read_ends.set()

    def close(self) -> None:
        self.closed.set()

    def exit(self, *, read_ends: bool) -> None:
        self._alive = False
        if read_ends:
            self._read_ends.set()

    def end_read(self) -> None:
        self._read_ends.set()


async def _wait_for_event(sub: asyncio.Queue, event_type: str) -> None:
    async with asyncio.timeout(2):
        while (await sub.get()).event_type != event_type:
            pass


def _drain_bus(bus: asyncio.Queue) -> list:
    events = []
    while not bus.empty():
        events.append(bus.get_nowait())
    return events


@pytest.mark.timeout(20)
class TestCrashedSessionRelease:
    """A terminal session whose process exits on its own keeps its crashed row
    on every client, but the agent frees its PTY and its event fanout once the
    liveness monitor drops it, whichever side saw the exit first."""

    @pytest.mark.parametrize(
        "reader_sees_exit", [True, False], ids=["reader-eof", "liveness-monitor"],
    )
    async def test_the_pty_and_fanout_go_and_the_crashed_row_stays(
        self, test_mode_agent_config, reader_sees_exit,
    ) -> None:
        from mobaide.agent.app import create_app

        app = create_app(config=test_mode_agent_config)
        mgr = app.state.session_manager
        backend = _ExitingBackend()
        mgr._backend_factory = lambda: backend
        bus = app.state.event_bus.subscribe()
        config = _make_config("s1")
        config.kind = SessionKind.CODEX
        config.startup_stall_seconds = 0.0
        try:
            await mgr.create_session(config)
            fanout = app.state.fanouts["s1"]
            sub = fanout.subscribe()
            assert await asyncio.to_thread(backend.reading.wait, 2.0)

            backend.exit(read_ends=reader_sees_exit)
            if reader_sees_exit:
                await _wait_for_event(sub, "attention")
            await mgr._check_liveness()
            if not reader_sees_exit:
                await _wait_for_event(sub, "attention")
            await asyncio.sleep(0)

            # The first pass keeps the row, so the crash and its ``ended``
            # reach the clients before anything is freed.
            assert [info.session_id for info in mgr.list_sessions()] == ["s1"]
            published = _drain_bus(bus)
            ended = [
                (e.payload["session"]["attention"], e.payload["session"]["exit_reason"])
                for e in published
                if e.type == "session.attention"
            ]
            assert ended == [("ended", "process_exited")]
            lists = [
                {s["session_id"]: s["state"] for s in e.payload["sessions"]}
                for e in published
                if e.type == "sessions.changed"
            ]
            assert lists[-1] == {"s1": "crashed"}
            assert app.state.fanouts["s1"] is fanout
            assert not backend.closed.is_set()

            await mgr._check_liveness()

            assert mgr.list_sessions() == []
            assert "s1" not in app.state.fanouts
            await asyncio.wait({fanout._task}, timeout=2.0)
            assert fanout._task.done()
            # No list without the row: the clients keep the crashed row.
            assert [e.type for e in _drain_bus(bus) if e.type == "sessions.changed"] == []
            if reader_sees_exit:
                assert backend.closed.is_set()
            else:
                # A read is still blocked on the master. Closing under it could
                # read the next PTY that reuses the fd number.
                assert not backend.closed.is_set()
                backend.end_read()
                assert await asyncio.to_thread(backend.closed.wait, 2.0)
            # A release signals nothing: what outlived the child keeps running.
            assert backend.signals == []
        finally:
            backend.end_read()
            for leftover in list(app.state.fanouts.values()):
                leftover.stop()
            await mgr.shutdown()



class _HookWritingClaudeLauncher(ClaudeLauncher):
    """A Claude launcher whose build writes the real per-session hook file
    (the part a failed start strands) and returns a plain shell argv, so the
    test needs no ``claude`` binary. ``discard_session_hooks`` is the real
    one."""

    def __init__(self, on_build=None) -> None:
        super().__init__(hook_port=9100, hook_token="tok")
        self.builds = 0
        self._on_build = on_build

    async def build(self, target, options, session_id=None) -> LaunchSpec:
        self.builds += 1
        hook_settings.write_session_hooks(session_id, 9100, "tok")
        if self._on_build is not None:
            await self._on_build()
        return LaunchSpec(argv=default_shell(), cwd=target.cwd, env={})


class _HookWritingJunieLauncher(JunieLauncher):
    def __init__(self, on_build=None) -> None:
        super().__init__(hook_port=9100, hook_token="tok")
        self.builds = 0
        self._on_build = on_build

    async def build(self, target, options, session_id=None) -> LaunchSpec:
        self.builds += 1
        hook_settings.write_junie_session_hooks(session_id, 9100)
        if self._on_build is not None:
            await self._on_build()
        return LaunchSpec(argv=default_shell(), cwd=target.cwd, env={}, hook_driven=True)


class _UnstartableBackend:
    """A PTY whose process cannot start, as for a workspace folder that was
    moved away."""

    def spawn(self, cmd, cwd, env, rows, cols) -> None:
        raise FileNotFoundError(2, "No such file or directory", cwd)

    def close(self) -> None:
        return None


@pytest.mark.timeout(20)
class TestFailedStartHookCleanup:
    """A Claude or Junie launch writes a per-session hook settings file (the
    Claude one holds the hook token). Its ``SessionEnd`` hook never fires for
    a session that never started, so a refused or failed start must remove
    the file itself, but never the file of a live session with the same id."""

    @pytest.fixture(autouse=True)
    def _hooks_tmp(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(hook_settings.tempfile, "gettempdir", lambda: str(tmp_path))

    @staticmethod
    def _manager(kind: SessionKind, launcher, **kwargs) -> SessionManager:
        if kind == SessionKind.CLAUDE:
            return SessionManager(launcher=launcher, **kwargs)
        return SessionManager(junie_launcher=launcher, **kwargs)

    @staticmethod
    def _launcher(kind: SessionKind, on_build=None):
        if kind == SessionKind.CLAUDE:
            return _HookWritingClaudeLauncher(on_build)
        return _HookWritingJunieLauncher(on_build)

    @staticmethod
    def _config(session_id: str, kind: SessionKind, cwd) -> SessionConfig:
        config = SessionConfig(
            session_id=session_id,
            command=default_shell(),
            cwd=str(cwd),
            rows=24, cols=80, scrollback_size=50,
            kind=kind,
        )
        if kind == SessionKind.CLAUDE:
            config.claude_options = ClaudeOptions()
        else:
            config.junie_options = JunieOptions()
        return config

    @pytest.mark.parametrize("kind", [SessionKind.CLAUDE, SessionKind.JUNIE], ids=["claude", "junie"])
    async def test_a_process_that_cannot_start_leaves_no_hook_file(
        self, kind, tmp_path,
    ) -> None:
        launcher = self._launcher(kind)
        mgr = self._manager(kind, launcher, backend_factory=_UnstartableBackend)
        try:
            with pytest.raises(FileNotFoundError):
                await mgr.create_session(self._config("s1", kind, tmp_path))

            assert launcher.builds == 1
            assert not hook_settings._settings_path(9100, "s1").exists()
            assert mgr.list_sessions() == []
        finally:
            await mgr.shutdown()

    @pytest.mark.parametrize("kind", [SessionKind.CLAUDE, SessionKind.JUNIE], ids=["claude", "junie"])
    async def test_a_full_agent_refuses_before_the_launch_writes_anything(
        self, kind, tmp_path,
    ) -> None:
        launcher = self._launcher(kind)
        mgr = self._manager(kind, launcher, max_sessions=1, backend_factory=FakePtyBackend)
        try:
            await mgr.create_session(_make_config("shell"))

            with pytest.raises(MaxSessionsError, match=r"limit \(1\)"):
                await mgr.create_session(self._config("s1", kind, tmp_path))

            assert launcher.builds == 0
            assert not hook_settings._settings_path(9100, "s1").exists()
            assert [info.session_id for info in mgr.list_sessions()] == ["shell"]
        finally:
            await mgr.shutdown()

    @pytest.mark.parametrize("kind", [SessionKind.CLAUDE, SessionKind.JUNIE], ids=["claude", "junie"])
    async def test_a_slot_taken_during_the_launch_still_removes_the_hook_file(
        self, kind, tmp_path,
    ) -> None:
        mgr: SessionManager | None = None

        async def take_the_last_slot() -> None:
            await mgr.create_session(_make_config("other"))

        launcher = self._launcher(kind, take_the_last_slot)
        mgr = self._manager(kind, launcher, max_sessions=1, backend_factory=FakePtyBackend)
        try:
            with pytest.raises(MaxSessionsError):
                await mgr.create_session(self._config("s1", kind, tmp_path))

            assert launcher.builds == 1
            assert not hook_settings._settings_path(9100, "s1").exists()
            assert [info.session_id for info in mgr.list_sessions()] == ["other"]
        finally:
            await mgr.shutdown()

    @pytest.mark.parametrize("kind", [SessionKind.CLAUDE, SessionKind.JUNIE], ids=["claude", "junie"])
    async def test_a_duplicate_id_keeps_the_live_sessions_hook_file(
        self, kind, tmp_path,
    ) -> None:
        launcher = self._launcher(kind)
        mgr = self._manager(kind, launcher, backend_factory=FakePtyBackend)
        try:
            await mgr.create_session(self._config("s1", kind, tmp_path))

            with pytest.raises(ValueError, match="already exists"):
                await mgr.create_session(self._config("s1", kind, tmp_path))

            assert launcher.builds == 2
            assert hook_settings._settings_path(9100, "s1").exists()
            assert [info.session_id for info in mgr.list_sessions()] == ["s1"]
        finally:
            await mgr.shutdown()
