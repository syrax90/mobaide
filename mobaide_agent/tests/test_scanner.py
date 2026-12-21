"""Tests for AutoScanInstance — focused on the structured-event model
and the run-now wakeup mechanism introduced for CLA-22.

Mocks the Linear client, worktree manager, and session manager.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from typing import cast

from mobaide.core import WorkspacesStore, SessionManager
from mobaide.core.workspaces_config import AutoScanFilter, WorkspaceConfig
from mobaide.linear.config import AutoScanConfig
from mobaide.linear.models import (
    IssueLabel,
    IssueState,
    LinearIssue,
)
from mobaide.linear.scanner import AutoScanInstance
from mobaide.linear.sources import ScanIssue

from .git_repo_support import init_repo, requires_git, run_git_sync


def _make_config(tmp_path, *, auto_remove_worktrees: bool = True) -> AutoScanConfig:
    return AutoScanConfig(
        worktrees_dir=str(tmp_path / "worktrees"),
        worktree_base="mobaide_worktree",
        scan_interval_seconds=1,
        branch_prefix="feature/mobaide",
        main_branch="main",
        auto_scan_prompt=None,
        auto_remove_worktrees=auto_remove_worktrees,
        state_dir=str(tmp_path / "state"),
    )


def _make_workspace_config(
    tmp_path, *, auto_scan_filter: AutoScanFilter | None = None,
) -> WorkspaceConfig:
    # POSIX form matches the canonical path that flows through the real
    # ``WorkspacesStore`` after workspace-path reconciliation — keeps the
    # synthetic fixture in sync with production, so string-equality
    # comparisons (e.g. ``scanner._cleanup_completed_worktrees`` filter
    # against ``ActiveWorkItem.project_root`` which is normalized on load)
    # match as they would at runtime.
    return WorkspaceConfig(
        name="test-workspace",
        path=Path(tmp_path / "repo").as_posix(),
        linear_api_key="lin_api_test",
        auto_scan_filter=auto_scan_filter or AutoScanFilter(),
    )


class _FakeWorkspacesStore:
    """In-memory stand-in that exposes only ``get`` to the scanner.

    The scanner uses ``workspaces_store.get(name)`` once per cycle to refresh
    its filter snapshot. Tests mutate ``self.config`` to simulate a UI-level
    filter edit without rebuilding the whole instance.
    """

    def __init__(self, config: WorkspaceConfig | None) -> None:
        self.config = config

    def get(self, name: str) -> WorkspaceConfig | None:
        if self.config is None or self.config.name != name:
            return None
        return self.config


def _make_issue(
    issue_id: str = "uuid-1",
    identifier: str = "CLA-8",
    title: str = "Test issue",
) -> LinearIssue:
    return LinearIssue(
        id=issue_id,
        identifier=identifier,
        title=title,
        description=None,
        state=IssueState(id="state-proposals", name="Proposals"),
        labels=[IssueLabel(id="label-auto", name="AutoPipeline")],
        team_states=[
            IssueState(id="state-proposals", name="Proposals"),
            IssueState(id="state-inprogress", name="In Progress"),
        ],
    )


def _make_instance(
    tmp_path, *,
    client=None, worktree_mgr=None, session_manager=None,
    launcher=None, config=None, workspace_config=None,
    workspaces_store=None, client_options=None,
) -> AutoScanInstance:
    workspace_config = workspace_config or _make_workspace_config(tmp_path)
    store = workspaces_store or _FakeWorkspacesStore(workspace_config)
    return AutoScanInstance(
        workspace_name="test-workspace",
        workspace_config=workspace_config,
        config=config or _make_config(tmp_path),
        session_manager=session_manager or AsyncMock(spec=SessionManager),
        launcher=launcher or AsyncMock(),
        client=client or AsyncMock(),
        worktree_mgr=worktree_mgr or AsyncMock(),
        workspaces_store=cast("WorkspacesStore", store),
        client_options=client_options,
    )


class TestEmitAndRingBuffer:
    def test_emit_assigns_monotonic_seq(self, tmp_path):
        inst = _make_instance(tmp_path)
        a = inst._emit("log", {"line": "a"})
        b = inst._emit("log", {"line": "b"})
        c = inst._emit("log", {"line": "c"})
        assert (a.seq, b.seq, c.seq) == (1, 2, 3)
        assert a.ts and b.ts and c.ts

    def test_ring_buffer_caps_at_max(self, tmp_path):
        inst = _make_instance(tmp_path)
        inst._max_recent_events = 500
        for i in range(600):
            inst._emit("log", {"line": str(i)})
        assert len(inst._recent_events) == 500
        assert inst._recent_events[-1].seq == 600
        assert inst._recent_events[0].seq == 101

    def test_subscribe_delivers_event(self, tmp_path):
        inst = _make_instance(tmp_path)
        q = inst.subscribe_events()
        inst._emit("log", {"line": "hi"})
        evt = q.get_nowait()
        assert evt.type == "log"
        assert evt.payload == {"line": "hi"}


class TestRunNow:
    @pytest.mark.asyncio
    async def test_request_immediate_scan_wakes_loop(self, tmp_path):
        """A long sleep should be cut short when request_immediate_scan() is called."""
        inst = _make_instance(tmp_path)
        # Build a fresh config with a long interval (AutoScanConfig is frozen).
        inst._config = inst._config.model_copy(update={"scan_interval_seconds": 30})

        scan_calls = 0

        async def fake_scan_once():
            nonlocal scan_calls
            scan_calls += 1
            if scan_calls >= 2:
                # stop the loop after we've observed the wake
                raise asyncio.CancelledError()

        inst._scan_once = fake_scan_once  # type: ignore[assignment]

        loop_task = asyncio.create_task(inst._poll_loop())
        # Give the loop time to run scan_once #1 and enter wait_for sleep
        await asyncio.sleep(0.05)
        assert scan_calls == 1
        inst.request_immediate_scan()
        # Wake should arrive nearly immediately
        try:
            await asyncio.wait_for(loop_task, timeout=1.0)
        except asyncio.CancelledError:
            pass
        assert scan_calls == 2


    def test_request_immediate_scan_reanchors_next_scan_and_wakes_loop(self, tmp_path):
        """request_immediate_scan() now only signals the wake event and
        reanchors next_scan_at — the old in-memory dedup set was removed
        so the bug where manually-reset issues were silently skipped no
        longer exists."""
        inst = _make_instance(tmp_path)
        assert not inst._run_now_event.is_set()

        inst.request_immediate_scan()

        assert inst._run_now_event.is_set()
        assert inst._next_scan_at is not None

    @pytest.mark.asyncio
    async def test_reprocesses_same_issue_across_scans_without_run_now(self, tmp_path):
        """Bug fix: an issue that Linear still reports as matching must be
        processed on every scan cycle — there is no local dedup layer.

        Previously, ``_processed_items`` filtered the issue out forever
        until ``request_immediate_scan()`` cleared the set, so a user
        resetting the issue back to Proposals + AutoPipeline in Linear
        saw the scanner silently skip it."""
        client = AsyncMock()
        issue = _make_issue(issue_id="uuid-reprocess", identifier="CLA-99")
        client.get_auto_scan_issues.return_value = [issue]
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True
        client.get_issue_state.return_value = None

        sess_mgr = AsyncMock()
        session_obj = MagicMock()
        session_obj.pid = 999
        sess_mgr.create_session.return_value = session_obj

        # Each call to launcher.build returns a fresh spec so subsequent
        # _scan_once cycles don't clobber each other's cwd state.
        launcher = AsyncMock()
        launcher.build.side_effect = [
            MagicMock(argv=["claude"], env={}, cwd=str(tmp_path / "wt")),
            MagicMock(argv=["claude"], env={}, cwd=str(tmp_path / "wt")),
        ]

        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=launcher,
        )

        await inst._scan_once()
        assert client.update_issue_state.call_count == 1

        # Second scan, no Run-Now: because the Linear query still returns
        # the issue, it must be processed AGAIN (the bug would have
        # skipped it silently).
        await inst._scan_once()
        assert client.update_issue_state.call_count == 2


def _launcher_with_worktree(path: str) -> AsyncMock:
    """Launcher stub that mirrors the new scanner → launcher contract.

    The launcher now owns worktree creation, so the scanner only sees
    ``spec.cwd`` — wired to the caller-supplied ``path`` here.
    """
    launcher = AsyncMock()
    spec = MagicMock()
    spec.argv = ["claude"]
    spec.env = {}
    spec.cwd = path
    launcher.build.return_value = spec
    return launcher


class TestProcessIssueEmitsPerStepEvents:
    @pytest.mark.asyncio
    async def test_emits_state_label_worktree_session_in_order(self, tmp_path):
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        session_obj = MagicMock()
        session_obj.pid = 12345
        sess_mgr.create_session.return_value = session_obj

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue()))

        steps = [
            (e.payload["step"], e.payload["status"])
            for e in inst._recent_events
            if e.type == "issue"
        ]
        expected_order = [
            ("state_update", "started"),
            ("state_update", "ok"),
            ("label_removal", "started"),
            ("label_removal", "ok"),
            ("worktree_create", "started"),
            ("worktree_create", "ok"),
            ("session_spawn", "started"),
            ("session_spawn", "ok"),
        ]
        assert steps == expected_order

        types = [e.type for e in inst._recent_events]
        assert "worktree" in types
        assert "session" in types

    @pytest.mark.asyncio
    async def test_emits_worktree_failed_when_launcher_raises(self, tmp_path):
        """When the launcher raises ``WorktreeCreationError``, the scanner
        must emit ``worktree_create/failed`` (not ``/ok``), skip the session
        spawn for this issue, and let the poll loop continue."""
        from mobaide.linear.worktree import WorktreeCreationError

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()

        launcher = AsyncMock()
        launcher.build.side_effect = WorktreeCreationError(
            branch="feature/mobaide/cla-8-test-issue", path="/x", stderr="boom",
        )

        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue()))

        steps = [
            (e.payload["step"], e.payload["status"])
            for e in inst._recent_events
            if e.type == "issue"
        ]
        assert ("worktree_create", "failed") in steps
        assert ("session_spawn", "started") not in steps
        sess_mgr.create_session.assert_not_awaited()


class TestProcessIssueSetsSessionKindAutoScan:
    """Scanner-spawned sub-sessions must carry
    ``kind=SessionKind.AUTO_SCAN`` on the ``SessionConfig`` handed to
    ``SessionManager.create_session``. The default ``kind=CLAUDE`` would
    misclassify scanner sessions as regular Claude sessions in the UI list
    (Android renders the subtitle by ``session.kind``). This pins the
    explicit ``kind=`` override at the spawn site so a future refactor that
    drops it fails loudly here rather than silently in the mobile UI.
    """

    @pytest.mark.asyncio
    async def test_create_session_called_with_kind_auto_scan(self, tmp_path):
        from mobaide.core.models import SessionConfig, SessionKind

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        session_obj = MagicMock()
        session_obj.pid = 4711
        sess_mgr.create_session.return_value = session_obj

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue()))

        # create_session is called exactly once with a SessionConfig whose
        # kind is AUTO_SCAN — not the CLAUDE default that the dataclass
        # would silently apply if the explicit assignment regressed.
        sess_mgr.create_session.assert_awaited_once()
        call = sess_mgr.create_session.await_args
        assert call is not None
        config: SessionConfig = call.args[0] if call.args else call.kwargs["config"]
        assert isinstance(config, SessionConfig)
        assert config.kind is SessionKind.AUTO_SCAN
        # Sanity: the rest of the launch surface still comes from the
        # launcher spec — kind is the only field this test pins.
        assert config.command == ["claude"]


class TestClaudeBinaryNotFoundHandling:
    """Coverage for the ``ClaudeBinaryNotFoundError`` path added to keep
    journalctl from being flooded when the Claude CLI is missing.

    Two layers cooperate:
    1. ``_process_issue`` emits a ``session_spawn/failed`` issue event with
       a stable ``error="Claude CLI not found"`` string and re-raises so
       the outer cycle can short-circuit.
    2. ``_scan_once`` catches the re-raised error, emits a single
       operator-facing ``log`` event, and breaks out of the per-issue
       loop — the next issue in the same scan cycle is NEVER processed,
       which is the actual bug fix (without this break, every issue in
       the cycle would re-spawn the same FileNotFoundError chain and
       spam the journal).
    """

    @pytest.mark.asyncio
    async def test_process_issue_emits_session_spawn_failed_and_reraises(
        self, tmp_path,
    ):
        from mobaide.core import ClaudeBinaryNotFoundError

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()

        launcher = AsyncMock()
        launcher.build.side_effect = ClaudeBinaryNotFoundError(
            searched_paths=["PATH:claude", "/home/test/.npm-global/bin/claude"],
        )

        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=launcher,
        )

        with pytest.raises(ClaudeBinaryNotFoundError):
            await inst._process_issue(ScanIssue.from_linear(_make_issue(identifier="CLA-MISS")))

        steps = [
            (e.payload["step"], e.payload["status"], e.payload.get("error"))
            for e in inst._recent_events
            if e.type == "issue"
        ]
        assert ("session_spawn", "failed", "Claude CLI not found") in steps
        # State-machine completeness: ``worktree_create`` must reach a
        # terminal status (``failed``) so consumers building off the event
        # stream don't see a dangling ``started``. ``ok`` would be a lie
        # since launcher.build short-circuited on argv resolution before
        # any worktree was created.
        assert ("worktree_create", "failed", "Claude CLI not found") in steps
        assert ("worktree_create", "ok") not in [(s, st) for s, st, _ in steps]
        sess_mgr.create_session.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_scan_once_breaks_loop_on_first_claude_cli_missing(
        self, tmp_path,
    ):
        """The bug fix: after the first ``ClaudeBinaryNotFoundError`` in a
        scan cycle, the remaining issues in that cycle must be skipped.
        Without the break, the launcher would be invoked for every queued
        issue and each invocation would spam the same error into journalctl.
        """
        from mobaide.core import ClaudeBinaryNotFoundError

        first = _make_issue(issue_id="uuid-1", identifier="CLA-FIRST")
        second = _make_issue(issue_id="uuid-2", identifier="CLA-SECOND")

        client = AsyncMock()
        client.get_auto_scan_issues.return_value = [first, second]
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()

        launcher = AsyncMock()
        launcher.build.side_effect = ClaudeBinaryNotFoundError(
            searched_paths=["PATH:claude"],
        )

        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=launcher,
        )

        await inst._scan_once()

        # The launcher was invoked exactly once — for the first issue. The
        # second issue must NOT have triggered another build attempt.
        assert launcher.build.await_count == 1

        # Issue events were only emitted for the first issue's identifier.
        issue_identifiers = {
            e.payload.get("identifier")
            for e in inst._recent_events
            if e.type == "issue"
        }
        assert "CLA-FIRST" in issue_identifiers
        assert "CLA-SECOND" not in issue_identifiers


class TestProcessIssueForwardsClientOptions:
    """The scanner's spawn path merges a ``ClaudeOptions`` from the client's
    stored preferences with per-issue fields (identifier/title). The Claude
    reasoning options (model/effort/...) must round-trip so that a user who
    picked, say, a lower effort on the Auto Scan config screen actually gets a
    session launched with it. Nothing else in the suite asserts what
    ``launcher.build`` receives, so this class is the regression boundary for
    that wire-up."""

    @pytest.mark.asyncio
    async def test_process_issue_propagates_effort_from_client_options(
        self, tmp_path,
    ):
        from mobaide.core.claude_launcher import ClaudeOptions

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )
        # Simulate the Auto Scan config-screen submit path where the user
        # picked a non-default model + effort. The HTTP router stores the
        # client-supplied options on ``_client_options``; the scanner reads them
        # when it spawns a session for a matching issue.
        inst._client_options = ClaudeOptions(effort="low", model="opus")

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-off", identifier="CLA-OFF")))

        # launcher.build was called with (workspace, options). Pull the
        # second positional arg regardless of whether it was passed by
        # keyword.
        call = launcher.build.await_args
        forwarded = call.args[1] if len(call.args) > 1 else call.kwargs["options"]
        assert forwarded.effort == "low"
        assert forwarded.model == "opus"
        # And the per-issue fields must still be set correctly.
        assert forwarded.identifier == "CLA-OFF"
        assert forwarded.title == "Test issue"

    @pytest.mark.asyncio
    async def test_process_issue_honors_client_skip_permissions_false(
        self, tmp_path,
    ):
        """The scanner no longer forces bypass: every build carries a
        ``session_id``, so attention hooks install and a non-bypass session
        raises ``awaiting_permission`` instead of hanging unattended. The
        client's explicit ``skip_permissions=False`` must reach the launcher."""
        from mobaide.core.claude_launcher import ClaudeOptions

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )
        inst._client_options = ClaudeOptions(skip_permissions=False)

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-noskip", identifier="CLA-NOSKIP")))

        call = launcher.build.await_args
        forwarded = call.args[1] if len(call.args) > 1 else call.kwargs["options"]
        assert forwarded.skip_permissions is False
        # The enabling half of the contract: a session_id was pre-minted and
        # handed to build(), so the launcher can install attention hooks.
        session_id = call.kwargs["session_id"]
        assert re.fullmatch(r"[0-9a-f]{12}", session_id)

    @pytest.mark.asyncio
    async def test_process_issue_no_client_options_still_bypasses(
        self, tmp_path,
    ):
        """An optionless start (no mobile client submitted preferences) must
        keep the unattended-scan default: ``skip_permissions=True`` via the
        ``ClaudeOptions`` wire-absence default, not a scanner-side force."""
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )
        assert inst._client_options is None

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-bypass", identifier="CLA-BYPASS")))

        call = launcher.build.await_args
        forwarded = call.args[1] if len(call.args) > 1 else call.kwargs["options"]
        assert forwarded.skip_permissions is True

    @pytest.mark.asyncio
    async def test_process_issue_forces_worktree_true_even_if_client_disables_it(
        self, tmp_path,
    ):
        """Worktree isolation stays forced per issue — unlike skip_permissions
        it is not the client's choice, because concurrent scans in the workspace
        root would trample each other."""
        from mobaide.core.claude_launcher import ClaudeOptions

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )
        inst._client_options = ClaudeOptions(worktree=False)

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-nowt", identifier="CLA-NOWT")))

        call = launcher.build.await_args
        forwarded = call.args[1] if len(call.args) > 1 else call.kwargs["options"]
        assert forwarded.worktree is True

    @pytest.mark.asyncio
    async def test_process_issue_uses_workspace_prompt_when_no_client_prompt(
        self, tmp_path,
    ):
        """When no per-scan prompt is supplied (optionless start), the scanner
        falls back to the workspace's saved ``auto_scan_prompt`` before the
        engine-wide default."""
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        workspace_config = WorkspaceConfig(
            name="test-workspace",
            path=Path(tmp_path / "repo").as_posix(),
            linear_api_key="lin_api_test",
            auto_scan_prompt="WORKSPACE SAVED PROMPT",
        )
        config = AutoScanConfig(
            worktrees_dir=str(tmp_path / "worktrees"),
            worktree_base="mobaide_worktree",
            scan_interval_seconds=1,
            branch_prefix="feature/mobaide",
            main_branch="main",
            auto_scan_prompt="ENGINE DEFAULT",
            auto_remove_worktrees=False,
            state_dir=str(tmp_path / "state"),
        )

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
            config=config, workspace_config=workspace_config,
        )
        assert inst._client_options is None  # optionless start

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-pp", identifier="CLA-PP")))

        call = launcher.build.await_args
        forwarded = call.args[1] if len(call.args) > 1 else call.kwargs["options"]
        assert forwarded.initial_prompt == (
            "WORKSPACE SAVED PROMPT\n\nLinear issue CLA-PP: Test issue"
        )

    @pytest.mark.asyncio
    async def test_process_issue_client_prompt_wins_over_workspace_prompt(
        self, tmp_path,
    ):
        """An explicit per-scan prompt takes precedence over both the workspace's
        saved prompt and the engine-wide default."""
        from mobaide.core.claude_launcher import ClaudeOptions

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        workspace_config = WorkspaceConfig(
            name="test-workspace",
            path=Path(tmp_path / "repo").as_posix(),
            linear_api_key="lin_api_test",
            auto_scan_prompt="WORKSPACE SAVED PROMPT",
        )

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
            workspace_config=workspace_config,
            client_options=ClaudeOptions(initial_prompt="PER SCAN PROMPT"),
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-cp", identifier="CLA-CP")))

        call = launcher.build.await_args
        forwarded = call.args[1] if len(call.args) > 1 else call.kwargs["options"]
        assert forwarded.initial_prompt == (
            "PER SCAN PROMPT\n\nLinear issue CLA-CP: Test issue"
        )


class TestProcessIssueSessionIdLifecycle:
    """The scanner now pre-mints one ``session_id`` per issue BEFORE
    ``launcher.build``: the same id must reach the build call (so
    attention hooks install), the ``SessionConfig`` handed to
    ``create_session``, and the emitted ``session`` ScanEvent. When the spawn
    fails after a successful build, the scanner must discard the now-orphaned
    hooks settings file via ``launcher.discard_session_hooks``."""

    @staticmethod
    def _spawn_fixture(tmp_path):
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))
        # Production ``discard_session_hooks`` is synchronous — keep the stub
        # sync too so a call from the scanner doesn't leave an unawaited
        # coroutine behind.
        launcher.discard_session_hooks = MagicMock()
        return client, sess_mgr, launcher

    @pytest.mark.asyncio
    async def test_preminted_session_id_reaches_build_config_and_event(self, tmp_path):
        from mobaide.core.models import SessionConfig

        client, sess_mgr, launcher = self._spawn_fixture(tmp_path)
        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-sid", identifier="CLA-SID")))

        build_call = launcher.build.await_args
        session_id = build_call.kwargs["session_id"]
        assert re.fullmatch(r"[0-9a-f]{12}", session_id)

        spawn_call = sess_mgr.create_session.await_args
        config: SessionConfig = (
            spawn_call.args[0] if spawn_call.args else spawn_call.kwargs["config"]
        )
        assert config.session_id == session_id

        session_events = [e for e in inst._recent_events if e.type == "session"]
        assert len(session_events) == 1
        assert session_events[0].payload["session_id"] == session_id

        # Successful spawn: the hooks file stays (SessionEnd deletes it later).
        launcher.discard_session_hooks.assert_not_called()

    @pytest.mark.asyncio
    async def test_spawn_failure_discards_session_hooks(self, tmp_path):
        client, sess_mgr, launcher = self._spawn_fixture(tmp_path)
        sess_mgr.create_session.side_effect = RuntimeError("spawn fail")
        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-df", identifier="CLA-DF")))

        session_id = launcher.build.await_args.kwargs["session_id"]
        launcher.discard_session_hooks.assert_called_once_with(session_id)
        steps = [
            (e.payload["step"], e.payload["status"])
            for e in inst._recent_events
            if e.type == "issue"
        ]
        assert ("session_spawn", "failed") in steps


class TestWorktreeCleanup:
    """Coverage for the active_workitems.json + cleanup-on-Done feature."""

    @pytest.mark.asyncio
    async def test_process_issue_persists_workitem_when_worktree_created(self, tmp_path):
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        session_obj = MagicMock()
        session_obj.pid = 1234
        sess_mgr.create_session.return_value = session_obj

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-1", identifier="CLA-100")))

        items = await inst._workitems_store.read()
        assert len(items) == 1
        assert items[0].id == "CLA-100"
        assert items[0].uuid == "uuid-1"
        assert items[0].worktree_path == Path(tmp_path / "worktree").as_posix()

    @pytest.mark.asyncio
    async def test_process_issue_dedups_on_repeat_persistence(self, tmp_path):
        """If the same issue is processed twice (the bug-fix scenario),
        the JSON must not contain duplicate entries."""
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        session_obj = MagicMock()
        session_obj.pid = 1234
        sess_mgr.create_session.return_value = session_obj

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )

        issue = _make_issue(issue_id="uuid-x", identifier="CLA-200")
        await inst._process_issue(ScanIssue.from_linear(issue))
        await inst._process_issue(ScanIssue.from_linear(issue))

        items = await inst._workitems_store.read()
        assert len(items) == 1

    @pytest.mark.asyncio
    async def test_process_issue_does_not_persist_when_worktree_creation_fails(self, tmp_path):
        """Worktree creation failure surfaces as ``WorktreeCreationError`` from
        the launcher — the scanner must skip both the persistence step AND the
        session spawn for this issue, but keep the poll loop alive."""
        from mobaide.linear.worktree import WorktreeCreationError

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()

        launcher = AsyncMock()
        launcher.build.side_effect = WorktreeCreationError(
            branch="feature/mobaide/cla-noWT-test-issue", path="/x", stderr="boom",
        )

        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-noWT", identifier="CLA-noWT")))

        assert await inst._workitems_store.count() == 0
        sess_mgr.create_session.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cleanup_removes_worktree_when_issue_state_is_done(self, tmp_path):
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        client = AsyncMock()
        client.get_issue_state.return_value = IssueState(id="state-done", name="Done")

        wt_mgr = AsyncMock()
        wt_mgr.cleanup_worktree.return_value = True

        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)

        item = ActiveWorkItem(
            id="CLA-7", uuid="uuid-7", slug="cla-7-x",
            worktree_path=str(tmp_path / "wt-7"),
            project_root=str(tmp_path / "repo"),
            added_at=now_iso_utc(),
        )
        await inst._workitems_store.write([item])

        await inst._cleanup_completed_worktrees()

        wt_mgr.cleanup_worktree.assert_awaited_once_with(
            Path(tmp_path / "wt-7").as_posix(), Path(tmp_path / "repo").as_posix(),
            force=True,
        )
        assert await inst._workitems_store.count() == 0

    @pytest.mark.asyncio
    async def test_cleanup_keeps_item_when_issue_state_is_not_done(self, tmp_path):
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        client = AsyncMock()
        client.get_issue_state.return_value = IssueState(
            id="state-prog", name="In Progress",
        )

        wt_mgr = AsyncMock()
        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)

        item = ActiveWorkItem(
            id="CLA-9", uuid="uuid-9", slug="cla-9",
            worktree_path=str(tmp_path / "wt-9"),
            project_root=str(tmp_path / "repo"),
            added_at=now_iso_utc(),
        )
        await inst._workitems_store.write([item])

        await inst._cleanup_completed_worktrees()

        wt_mgr.cleanup_worktree.assert_not_called()
        assert await inst._workitems_store.count() == 1

    @pytest.mark.asyncio
    async def test_cleanup_keeps_item_when_worktree_remove_fails(self, tmp_path):
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        client = AsyncMock()
        client.get_issue_state.return_value = IssueState(id="state-done", name="Done")

        wt_mgr = AsyncMock()
        wt_mgr.cleanup_worktree.return_value = False  # removal failed

        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)

        item = ActiveWorkItem(
            id="CLA-FAIL", uuid="uuid-fail", slug="cla-fail",
            worktree_path=str(tmp_path / "wt-fail"),
            project_root=str(tmp_path / "repo"),
            added_at=now_iso_utc(),
        )
        await inst._workitems_store.write([item])

        await inst._cleanup_completed_worktrees()

        assert await inst._workitems_store.count() == 1

    @requires_git
    @pytest.mark.asyncio
    async def test_cleanup_drops_item_whose_worktree_git_no_longer_knows(self, tmp_path):
        """Regression: a worktree folder deleted by hand and then pruned made
        ``git worktree remove`` fail on every cycle, so the item was never
        dropped."""
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc
        from mobaide.linear.worktree import WorktreeManager

        repo = init_repo(Path(tmp_path / "repo").as_posix())
        linked = Path(tmp_path / "worktrees" / "cla-11").as_posix()
        run_git_sync(repo, "worktree", "add", "-q", "-b", "cla-11", linked)
        shutil.rmtree(linked)
        run_git_sync(repo, "worktree", "prune")

        client = AsyncMock()
        client.get_issue_state.return_value = IssueState(id="state-done", name="Done")
        wt_mgr = WorktreeManager(
            worktrees_dir=str(tmp_path / "worktrees"),
            legacy_worktree_base="mobaide_worktree",
            branch_prefix="feature/mobaide",
            main_branch="main",
        )
        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)
        await inst._workitems_store.write([ActiveWorkItem(
            id="CLA-11", uuid="uuid-11", slug="cla-11",
            worktree_path=linked, project_root=repo, added_at=now_iso_utc(),
        )])

        await inst._cleanup_completed_worktrees()

        assert await inst._workitems_store.count() == 0

    @pytest.mark.asyncio
    async def test_scan_once_skips_cleanup_when_auto_remove_disabled(self, tmp_path):
        client = AsyncMock()
        client.get_auto_scan_issues.return_value = []
        client.get_issue_state.return_value = IssueState(id="state-done", name="Done")

        wt_mgr = AsyncMock()
        config = _make_config(tmp_path, auto_remove_worktrees=False)
        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr, config=config)

        await inst._scan_once()

        client.get_issue_state.assert_not_called()
        wt_mgr.cleanup_worktree.assert_not_called()

    @pytest.mark.asyncio
    async def test_cleanup_keeps_item_when_get_issue_state_raises(self, tmp_path):
        """Distinct branch from ``returns None``: exception path must log
        ``query_failed`` and preserve the item for retry on the next cycle."""
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        client = AsyncMock()
        client.get_issue_state.side_effect = RuntimeError("boom")

        wt_mgr = AsyncMock()
        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)

        item = ActiveWorkItem(
            id="CLA-RAISE", uuid="uuid-raise", slug="cla-raise",
            worktree_path=str(tmp_path / "wt-raise"),
            project_root=str(tmp_path / "repo"),
            added_at=now_iso_utc(),
        )
        await inst._workitems_store.write([item])

        # Must NOT propagate — the cycle-level try/except in _scan_once is
        # a last-resort; per-item errors are handled inside the method.
        await inst._cleanup_completed_worktrees()

        wt_mgr.cleanup_worktree.assert_not_called()
        assert await inst._workitems_store.count() == 1

    @pytest.mark.asyncio
    async def test_cleanup_batch_removes_only_done_items(self, tmp_path):
        """With multiple tracked items, only those reporting Done are removed."""
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        repo_root = str(tmp_path / "repo")
        items = [
            ActiveWorkItem(id="CLA-A", uuid="u-a", slug="a",
                           worktree_path=str(tmp_path / "wt-a"),
                           project_root=repo_root, added_at=now_iso_utc()),
            ActiveWorkItem(id="CLA-B", uuid="u-b", slug="b",
                           worktree_path=str(tmp_path / "wt-b"),
                           project_root=repo_root, added_at=now_iso_utc()),
            ActiveWorkItem(id="CLA-C", uuid="u-c", slug="c",
                           worktree_path=str(tmp_path / "wt-c"),
                           project_root=repo_root, added_at=now_iso_utc()),
        ]

        state_map = {
            "u-a": IssueState(id="s1", name="Done"),
            "u-b": IssueState(id="s2", name="In Progress"),
            "u-c": IssueState(id="s3", name="Done"),
        }

        async def fake_get_state(uuid):
            return state_map[uuid]

        client = AsyncMock()
        client.get_issue_state.side_effect = fake_get_state

        wt_mgr = AsyncMock()
        wt_mgr.cleanup_worktree.return_value = True

        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)
        await inst._workitems_store.write(items)

        await inst._cleanup_completed_worktrees()

        # Only A and C (Done) should have been removed.
        remaining = await inst._workitems_store.read()
        assert [i.id for i in remaining] == ["CLA-B"]
        assert wt_mgr.cleanup_worktree.await_count == 2

    @pytest.mark.asyncio
    async def test_cleanup_ignores_items_from_other_workspaces(self, tmp_path):
        """The cleanup loop filters on ``workspace_root`` so a shared state
        file cannot cause one workspace's scanner to tear down another
        workspace's worktrees."""
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        our_root = str(tmp_path / "repo")  # matches _make_config's workspace path
        foreign_root = str(tmp_path / "other-repo")

        client = AsyncMock()
        client.get_issue_state.return_value = IssueState(id="s", name="Done")

        wt_mgr = AsyncMock()
        wt_mgr.cleanup_worktree.return_value = True

        inst = _make_instance(tmp_path, client=client, worktree_mgr=wt_mgr)

        foreign_item = ActiveWorkItem(
            id="OTHER-1", uuid="u-other", slug="other",
            worktree_path=str(tmp_path / "wt-other"),
            project_root=foreign_root, added_at=now_iso_utc(),
        )
        await inst._workitems_store.write([foreign_item])

        await inst._cleanup_completed_worktrees()

        # Foreign item must not be queried, not be removed from disk,
        # and not be dropped from the store.
        client.get_issue_state.assert_not_called()
        wt_mgr.cleanup_worktree.assert_not_called()
        remaining = await inst._workitems_store.read()
        assert [i.id for i in remaining] == ["OTHER-1"]

    @pytest.mark.asyncio
    async def test_process_issue_does_not_persist_when_auto_remove_disabled(self, tmp_path):
        """When the feature is disabled globally, _process_issue must not
        write to the workitems store even if the worktree was created."""
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=7)

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))

        config = _make_config(tmp_path, auto_remove_worktrees=False)
        inst = _make_instance(
            tmp_path, client=client,
            session_manager=sess_mgr, launcher=launcher, config=config,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue(issue_id="uuid-dis", identifier="CLA-DIS")))

        assert await inst._workitems_store.count() == 0


class TestProcessedCountDTO:
    """``processed_count`` is the client's "Processed: N": every issue this
    scan has taken, over all cycles. It once counted the workspace's tracked
    work items instead, so it showed items from earlier runs, skipped issues
    without a worktree, and fell when an issue reached Done."""

    @pytest.mark.asyncio
    async def test_counts_taken_issues_across_cycles_not_work_items(self, tmp_path):
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        client = AsyncMock()
        client.get_auto_scan_issues.side_effect = [
            [_make_issue(issue_id="u1", identifier="CLA-1"),
             _make_issue(issue_id="u2", identifier="CLA-2")],
            [_make_issue(issue_id="u3", identifier="CLA-3")],
        ]
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True
        client.get_issue_state.return_value = IssueState(id="s-done", name="Done")
        wt_mgr = AsyncMock()
        wt_mgr.cleanup_worktree.return_value = True
        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)
        # The workspace is no git repository: no worktree, no work item.
        launcher = _launcher_with_worktree(str(tmp_path / "repo"))
        inst = _make_instance(
            tmp_path, client=client, worktree_mgr=wt_mgr,
            session_manager=sess_mgr, launcher=launcher,
        )
        # A work item left by an earlier run must not count.
        await inst._workitems_store.write([ActiveWorkItem(
            id="CLA-OLD", uuid="u-old", slug="cla-old",
            worktree_path=str(tmp_path / "wt-old"),
            project_root=Path(tmp_path / "repo").as_posix(), added_at=now_iso_utc(),
        )])
        assert inst.to_dto()["processed_count"] == 0

        await inst._scan_once()
        assert inst.to_dto()["processed_count"] == 2
        # Cleanup removed the old item; the count must not fall.
        assert await inst._workitems_store.count() == 0

        await inst._scan_once()
        assert inst.to_dto()["processed_count"] == 3


class TestClientOptionsTypeGuard:
    """``AutoScanInstance.__init__`` raises ``TypeError`` if ``client_options``
    is anything other than a ``ClaudeOptions`` dataclass or ``None``.

    Regression boundary for the Auto Scan relay-mode bug where a plain
    ``dict`` was slipping through the API edge and surfacing deep inside
    ``_process_issue`` as ``'dict' object has no attribute 'plan_mode'``.
    The constructor-level guard is the domain-boundary backstop: if any
    future transport (a new relay handler, a test harness, a CLI) ever
    hands in a raw dict again, it must fail loudly at construction with a
    message that names the offending type — not silently reach
    ``base.plan_mode`` three call-stacks deep.
    """

    @staticmethod
    def _build_instance(tmp_path, client_options: Any) -> AutoScanInstance:
        """Build ``AutoScanInstance`` directly with the guard's input under
        test. The module-local ``_make_instance`` helper swallows the
        ``client_options`` kwarg, so these tests construct explicitly.
        ``client_options`` is typed ``Any`` at the call boundary so the
        tests can pass the very inputs the guard is supposed to reject
        (dict, str) without fighting the static type checker."""
        workspace_config = _make_workspace_config(tmp_path)
        return AutoScanInstance(
            workspace_name="test-workspace",
            workspace_config=workspace_config,
            config=_make_config(tmp_path),
            session_manager=AsyncMock(spec=SessionManager),
            launcher=AsyncMock(),
            client=AsyncMock(),
            worktree_mgr=AsyncMock(),
            workspaces_store=cast("WorkspacesStore", _FakeWorkspacesStore(workspace_config)),
            client_options=client_options,
        )

    def test_dict_raises_typeerror_with_type_name_in_message(self, tmp_path):
        """Passing a ``dict`` (the exact regression shape) must raise
        ``TypeError``; the message must include ``dict`` so an operator
        reading the log can pinpoint the offending type immediately."""
        with pytest.raises(TypeError) as excinfo:
            self._build_instance(tmp_path, {"plan_mode": True})

        msg = str(excinfo.value)
        assert "dict" in msg
        assert "ClaudeOptions" in msg


class TestPollLoopContextIsolation:
    @pytest.mark.asyncio
    async def test_poll_loop_runs_in_fresh_context(self, tmp_path):
        """The poll task must NOT inherit the caller's contextvars.

        Regression: request_id from /api/autoscan/start was leaking into
        every autoscan log entry because the background task snapshotted
        the HTTP handler's contextvars at create_task time. Fix: pass
        ``context=contextvars.Context()`` at task creation so the poll
        loop starts with a clean context.
        """
        import structlog

        from mobaide.agent.logging import (
            bind_request_context,
            clear_request_context,
        )

        # Simulate an HTTP request binding its context (mirrors what the
        # middleware at mobaide_agent/mobaide/agent/app.py:98 does on every request).
        bind_request_context(
            request_id="test-req-abc",
            method="POST",
            path="/api/autoscan/start",
        )
        try:
            client = AsyncMock()
            client.get_viewer.return_value = {"name": "tester"}

            inst = _make_instance(tmp_path, client=client)

            observed_ctx: dict = {}
            probe_done = asyncio.Event()

            async def fake_poll_loop():
                # Snapshot contextvars from INSIDE the poll task.
                observed_ctx.update(structlog.contextvars.get_contextvars())
                probe_done.set()

            # Replace before start() schedules the task via create_task.
            inst._poll_loop = fake_poll_loop  # type: ignore[assignment]

            await inst.start()
            assert inst._poll_task is not None
            await asyncio.wait_for(probe_done.wait(), timeout=1.0)

            # None of the HTTP-request fields may have leaked through.
            assert "request_id" not in observed_ctx, (
                f"request_id leaked into poll loop context: {observed_ctx}"
            )
            assert "method" not in observed_ctx
            assert "path" not in observed_ctx
        finally:
            clear_request_context()


class TestPerWorkspaceFilter:
    """The scanner reads filter values from the workspace's
    ``auto_scan_filter``, not from hardcoded literals or global env."""

    @pytest.mark.asyncio
    async def test_scan_once_passes_filter_to_client(self, tmp_path):
        client = AsyncMock()
        client.get_auto_scan_issues.return_value = []
        custom = AutoScanFilter(
            state_names=["Backlog", "Proposals"],
            label_names=["AI-ready"],
            active_state="Doing",
            done_state="Released",
            removal_label="AI-ready",
        )
        workspace_config = _make_workspace_config(tmp_path, auto_scan_filter=custom)
        inst = _make_instance(
            tmp_path,
            client=client,
            workspace_config=workspace_config,
        )

        await inst._scan_once()

        # The client received the workspace's filter — not a default-built one.
        assert client.get_auto_scan_issues.await_count == 1
        passed = client.get_auto_scan_issues.await_args.args[0]
        assert isinstance(passed, AutoScanFilter)
        assert passed == custom

    @pytest.mark.asyncio
    async def test_process_issue_uses_active_state_from_filter(self, tmp_path):
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        custom = AutoScanFilter(active_state="Doing")
        workspace_config = _make_workspace_config(tmp_path, auto_scan_filter=custom)
        inst = _make_instance(
            tmp_path,
            client=client,
            workspace_config=workspace_config,
            launcher=_launcher_with_worktree(str(tmp_path / "wt")),
        )
        # Inject the team-state set the scanner will look up.
        issue = LinearIssue(
            id="uuid-1",
            identifier="CLA-9",
            title="Test",
            description=None,
            state=IssueState(id="s-prop", name="Proposals"),
            labels=[IssueLabel(id="lab-auto", name="AutoPipeline")],
            team_states=[
                IssueState(id="s-prop", name="Proposals"),
                IssueState(id="s-doing", name="Doing"),
                IssueState(id="s-done", name="Done"),
            ],
        )

        await inst._process_issue(ScanIssue.from_linear(issue))

        # update_issue_state was called with the "Doing" state's id, not
        # the historical "In Progress".
        assert client.update_issue_state.await_count == 1
        called_state = client.update_issue_state.await_args.args[1]
        assert called_state == "s-doing"

    @pytest.mark.asyncio
    async def test_process_issue_uses_removal_label_from_filter(self, tmp_path):
        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True

        custom = AutoScanFilter(removal_label="AI-ready")
        workspace_config = _make_workspace_config(tmp_path, auto_scan_filter=custom)
        inst = _make_instance(
            tmp_path,
            client=client,
            workspace_config=workspace_config,
            launcher=_launcher_with_worktree(str(tmp_path / "wt")),
        )
        # Issue carries both labels — scanner must strip ONLY the
        # configured ``removal_label``.
        issue = LinearIssue(
            id="uuid-1",
            identifier="CLA-9",
            title="Test",
            description=None,
            state=IssueState(id="s-prop", name="Proposals"),
            labels=[
                IssueLabel(id="lab-auto", name="AutoPipeline"),
                IssueLabel(id="lab-ai", name="AI-ready"),
            ],
            team_states=[
                IssueState(id="s-prop", name="Proposals"),
                IssueState(id="s-doing", name="In Progress"),
            ],
        )

        await inst._process_issue(ScanIssue.from_linear(issue))

        assert client.remove_issue_label.await_count == 1
        called_label = client.remove_issue_label.await_args.args[1]
        assert called_label == "lab-ai"

    @pytest.mark.asyncio
    async def test_filter_refreshes_from_store_between_cycles(self, tmp_path):
        """Editing the workspace's filter via the store takes effect on the
        next ``_scan_once`` call without a restart — the snapshot at
        construction time is intentionally NOT load-bearing for filters."""
        client = AsyncMock()
        client.get_auto_scan_issues.return_value = []

        starting = AutoScanFilter(state_names=["Proposals"])
        workspace_config = _make_workspace_config(tmp_path, auto_scan_filter=starting)
        store = _FakeWorkspacesStore(workspace_config)
        inst = _make_instance(
            tmp_path,
            client=client,
            workspace_config=workspace_config,
            workspaces_store=store,
        )

        await inst._scan_once()
        first_filter = client.get_auto_scan_issues.await_args.args[0]
        assert first_filter.state_names == ["Proposals"]

        # Simulate a UI edit: replace the workspace_config in the store.
        new_filter = AutoScanFilter(state_names=["Backlog"])
        store.config = WorkspaceConfig(
            name=workspace_config.name,
            path=workspace_config.path,
            linear_api_key=workspace_config.linear_api_key,
            auto_scan_filter=new_filter,
        )

        await inst._scan_once()
        second_filter = client.get_auto_scan_issues.await_args.args[0]
        assert second_filter.state_names == ["Backlog"]

    @pytest.mark.asyncio
    async def test_cleanup_uses_done_state_from_filter(self, tmp_path):
        # Simplest path: with no tracked workitems, the cleanup helper
        # exits early but still reads ``self._filter.done_state``. We pin
        # that the access is via the filter (not a removed config field)
        # by ensuring the call doesn't raise AttributeError.
        custom = AutoScanFilter(done_state="Released")
        workspace_config = _make_workspace_config(tmp_path, auto_scan_filter=custom)
        inst = _make_instance(tmp_path, workspace_config=workspace_config)

        await inst._cleanup_completed_worktrees()
        assert inst._source.filter.done_state == "Released"


class TestAutoScanWorktreeRemovalOffer:
    """Clients offer "remove the worktree" on stop only when the session has
    a ``worktree_branch``. Auto Scan launches without a project_name, so it
    must set the branch and the owning workspace itself."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("branch", "expected_workspace"),
        [
            pytest.param("feature/mobaide/cla-8", "test-workspace", id="issue_worktree"),
            pytest.param(None, None, id="workspace_folder"),
        ],
    )
    async def test_terminal_session_carries_the_worktree_branch(
        self, tmp_path, branch, expected_workspace,
    ):
        from mobaide.core.models import SessionConfig

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True
        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)
        wt_mgr = AsyncMock()
        wt_mgr.linked_worktree_branch.return_value = branch

        inst = _make_instance(
            tmp_path, client=client, session_manager=sess_mgr, worktree_mgr=wt_mgr,
            launcher=_launcher_with_worktree(str(tmp_path / "worktree")),
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue()))

        call = sess_mgr.create_session.await_args
        config: SessionConfig = call.args[0] if call.args else call.kwargs["config"]
        assert config.worktree_branch == branch
        assert config.worktree_workspace == expected_workspace

    @pytest.mark.asyncio
    async def test_branch_lookup_failure_still_launches_without_the_offer(self, tmp_path):
        from mobaide.core.models import SessionConfig

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True
        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)
        wt_mgr = AsyncMock()
        wt_mgr.linked_worktree_branch.side_effect = RuntimeError("git failed")

        inst = _make_instance(
            tmp_path, client=client, session_manager=sess_mgr, worktree_mgr=wt_mgr,
            launcher=_launcher_with_worktree(str(tmp_path / "worktree")),
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue()))

        call = sess_mgr.create_session.await_args
        config: SessionConfig = call.args[0] if call.args else call.kwargs["config"]
        assert config.worktree_branch is None
        assert config.worktree_workspace is None


class TestReleaseWorktree:
    """Stopping a session with "remove the worktree" releases its work item,
    so no later scan cycle retries removing a worktree that is gone."""

    @pytest.mark.asyncio
    async def test_running_scan_drops_the_item(self, tmp_path):
        from mobaide.linear.workitems import ActiveWorkItem, now_iso_utc

        inst = _make_instance(tmp_path)
        items = [
            ActiveWorkItem(
                id=f"CLA-{n}", uuid=f"u-{n}", slug=f"cla-{n}",
                worktree_path=str(tmp_path / f"wt-{n}"),
                project_root=str(tmp_path / "repo"), added_at=now_iso_utc(),
            )
            for n in (1, 2)
        ]
        await inst._workitems_store.write(items)

        assert await inst.release_worktree(str(tmp_path / "wt-1")) == 1

        assert [i.id for i in await inst._workitems_store.read()] == ["CLA-2"]

    @pytest.mark.asyncio
    async def test_manager_releases_from_disk_when_no_scan_runs(self, tmp_path):
        from mobaide.linear.scanner import AutoScanSessionManager
        from mobaide.linear.workitems import (
            ActiveWorkItem,
            ActiveWorkItemsStore,
            active_workitems_path,
            now_iso_utc,
        )

        config = _make_config(tmp_path)
        store = ActiveWorkItemsStore(active_workitems_path(config.state_dir, "test-workspace"))
        await store.write([
            ActiveWorkItem(
                id="CLA-1", uuid="u-1", slug="cla-1",
                worktree_path=str(tmp_path / "wt-1"),
                project_root=str(tmp_path / "repo"), added_at=now_iso_utc(),
            ),
        ])
        mgr = AutoScanSessionManager(
            config, AsyncMock(spec=SessionManager),
            cast("WorkspacesStore", _FakeWorkspacesStore(None)),
            launcher=AsyncMock(), gh=AsyncMock(), worktree_mgr=AsyncMock(),
        )

        assert await mgr.release_worktree("test-workspace", str(tmp_path / "wt-1")) == 1
        assert await store.read() == []


class TestCycleSchedule:
    """The detail screen counts down from phase events alone, while the
    Sessions list reads ``autoscan.status``. Each cycle end must give both
    the same next scan time."""

    @staticmethod
    async def _first_phase(inst: AutoScanInstance, scan_once) -> dict[str, Any]:
        inst._config = inst._config.model_copy(update={"scan_interval_seconds": 30})
        inst._scan_once = scan_once  # type: ignore[assignment]
        q = inst.subscribe_events()
        loop_task = asyncio.create_task(inst._poll_loop())
        try:
            while True:
                evt = await asyncio.wait_for(q.get(), timeout=1.0)
                if evt.type == "phase":
                    # Let the loop finish the cycle and park in its wait.
                    await asyncio.sleep(0)
                    return evt.payload
        finally:
            loop_task.cancel()
            await loop_task

    @pytest.mark.asyncio
    async def test_failed_cycle_emits_scan_failed_with_the_next_scan_time(self, tmp_path):
        inst = _make_instance(tmp_path)

        async def failing_scan_once():
            raise RuntimeError("Linear unreachable")

        phase = await self._first_phase(inst, failing_scan_once)

        assert phase["phase"] == "scan_failed"
        assert phase["cycle_number"] == 1
        assert phase["next_scan_at"] is not None
        assert phase["next_scan_at"] == inst.to_dto()["next_scan_at"]

    @pytest.mark.asyncio
    async def test_completed_cycle_keeps_the_next_scan_time_its_event_carried(self, tmp_path):
        inst = _make_instance(tmp_path)

        async def completing_scan_once():
            inst._schedule_next_scan()
            inst._emit_phase("scan_completed")

        phase = await self._first_phase(inst, completing_scan_once)

        assert phase["phase"] == "scan_completed"
        # The loop used to re-stamp next_scan_at after the event, so the list
        # and the detail screen counted down to different times.
        assert phase["next_scan_at"] == inst.to_dto()["next_scan_at"]



class TestAutoScanTerminalSize:
    """Auto Scan sessions start with no client attached, so they spawn at the
    size a client last asserted; the replayed scrollback is then wrapped at
    that width instead of the 80-column PTY default."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("asserted", "expected"),
        [
            pytest.param((50, 100), (50, 100), id="client_asserted"),
            pytest.param(None, (30, 140), id="config_default"),
        ],
    )
    async def test_session_spawns_at_the_last_client_size(
        self, tmp_path, asserted, expected,
    ):
        from mobaide.core.models import SessionConfig
        from mobaide.core.terminal_size import TerminalSizeMemory

        client = AsyncMock()
        client.update_issue_state.return_value = True
        client.remove_issue_label.return_value = True
        sizes = TerminalSizeMemory(tmp_path / "state" / "terminal_size.json")
        if asserted is not None:
            await sizes.record(*asserted)
        sess_mgr = AsyncMock()
        sess_mgr.terminal_sizes = sizes
        sess_mgr.create_session.return_value = MagicMock(pid=1)
        config = _make_config(tmp_path).model_copy(
            update={"auto_scan_terminal_rows": 30, "auto_scan_terminal_cols": 140},
        )

        launcher = _launcher_with_worktree(str(tmp_path / "worktree"))
        launcher.resolve_binary = MagicMock(return_value="claude")
        inst = _make_instance(
            tmp_path, client=client, session_manager=sess_mgr, config=config,
            launcher=launcher,
        )

        await inst._process_issue(ScanIssue.from_linear(_make_issue()))

        call = sess_mgr.create_session.await_args
        spawned: SessionConfig = call.args[0] if call.args else call.kwargs["config"]
        assert (spawned.rows, spawned.cols) == expected


class TestFailedClaimIsNotTakenAgain:
    """A claim that leaves the issue in the trigger filter would start a new
    agent in the same worktree on every cycle; the scan skips such an issue
    until it restarts. A claim that takes the issue out of the filter does
    not mark it."""

    NOTE = "this scan will not take the issue again"

    @staticmethod
    def _client(issue: LinearIssue, *, state_result: Any, label_result: Any) -> AsyncMock:
        client = AsyncMock()
        client.get_auto_scan_issues.return_value = [issue]
        client.get_issue_state.return_value = None
        if isinstance(state_result, Exception):
            client.update_issue_state.side_effect = state_result
        else:
            client.update_issue_state.return_value = state_result
        if isinstance(label_result, Exception):
            client.remove_issue_label.side_effect = label_result
        else:
            client.remove_issue_label.return_value = label_result
        return client

    @staticmethod
    def _instance(tmp_path, client, auto_scan_filter: AutoScanFilter | None = None):
        sess_mgr = AsyncMock()
        sess_mgr.create_session.return_value = MagicMock(pid=1)
        inst = _make_instance(
            tmp_path,
            client=client,
            session_manager=sess_mgr,
            launcher=_launcher_with_worktree(str(tmp_path / "worktree")),
            workspace_config=_make_workspace_config(
                tmp_path, auto_scan_filter=auto_scan_filter,
            ),
        )
        return inst, sess_mgr

    @staticmethod
    def _label_removal_result(inst) -> tuple[str, str | None]:
        events = [
            e.payload for e in inst._recent_events
            if e.type == "issue" and e.payload["step"] == "label_removal"
            and e.payload["status"] != "started"
        ]
        assert len(events) == 1
        return events[0]["status"], events[0]["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("state_result", "label_result"),
        [
            pytest.param(RuntimeError("Linear down"), RuntimeError("label gone"), id="both_raise"),
            pytest.param(False, RuntimeError("label gone"), id="state_refused_label_raises"),
        ],
    )
    async def test_issue_whose_claim_fails_is_not_taken_on_the_next_cycle(
        self, tmp_path, state_result, label_result,
    ):
        client = self._client(_make_issue(), state_result=state_result, label_result=label_result)
        inst, sess_mgr = self._instance(tmp_path, client)

        await inst._scan_once()
        status, error = self._label_removal_result(inst)
        assert status == "failed"
        assert error == f"label gone; {self.NOTE}"

        await inst._scan_once()

        assert client.get_auto_scan_issues.await_count == 2
        assert client.update_issue_state.await_count == 1
        assert client.remove_issue_label.await_count == 1
        assert sess_mgr.create_session.await_count == 1

    @pytest.mark.asyncio
    async def test_a_stuck_issue_is_taken_again_after_the_scan_restarts(self, tmp_path):
        client = self._client(
            _make_issue(), state_result=RuntimeError("Linear down"),
            label_result=RuntimeError("label gone"),
        )
        first, _ = self._instance(tmp_path, client)
        await first._scan_once()
        await first._scan_once()
        assert client.update_issue_state.await_count == 1

        restarted, sess_mgr = self._instance(tmp_path, client)
        await restarted._scan_once()

        assert client.update_issue_state.await_count == 2
        assert sess_mgr.create_session.await_count == 1

    @pytest.mark.asyncio
    async def test_issue_whose_claim_succeeds_is_processed_and_not_marked(self, tmp_path):
        client = self._client(_make_issue(), state_result=True, label_result=True)
        inst, sess_mgr = self._instance(tmp_path, client)

        await inst._scan_once()
        assert self._label_removal_result(inst) == ("ok", None)
        assert sess_mgr.create_session.await_count == 1

        # Linear still reports it (a user reset it): the scan takes it again.
        await inst._scan_once()
        assert client.update_issue_state.await_count == 2
        assert sess_mgr.create_session.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("state_result", "label_result"),
        [
            pytest.param(True, RuntimeError("label gone"), id="state_moved_out"),
            pytest.param(False, True, id="trigger_label_removed"),
            pytest.param(RuntimeError("Linear down"), True, id="state_raises_label_removed"),
        ],
    )
    async def test_one_step_that_takes_the_issue_out_of_the_filter_is_enough(
        self, tmp_path, state_result, label_result,
    ):
        client = self._client(_make_issue(), state_result=state_result, label_result=label_result)
        inst, _ = self._instance(tmp_path, client)

        await inst._scan_once()
        _, error = self._label_removal_result(inst)
        assert error is None or self.NOTE not in error

        await inst._scan_once()
        assert client.update_issue_state.await_count == 2

    @pytest.mark.asyncio
    async def test_another_trigger_label_keeps_the_issue_in_the_filter(self, tmp_path):
        issue = _make_issue()
        issue.labels.append(IssueLabel(id="label-agent", name="Agent"))
        client = self._client(issue, state_result=False, label_result=True)
        inst, _ = self._instance(
            tmp_path, client,
            AutoScanFilter(label_names=["AutoPipeline", "Agent"]),
        )

        await inst._scan_once()
        assert self._label_removal_result(inst) == ("ok", self.NOTE)

        await inst._scan_once()
        assert client.update_issue_state.await_count == 1

    @pytest.mark.asyncio
    async def test_missing_removal_label_note_is_extended(self, tmp_path):
        issue = _make_issue()
        issue.labels[:] = [IssueLabel(id="label-agent", name="Agent")]
        client = self._client(issue, state_result=RuntimeError("Linear down"), label_result=True)
        inst, _ = self._instance(
            tmp_path, client,
            AutoScanFilter(label_names=["AutoPipeline", "Agent"]),
        )

        await inst._scan_once()

        assert self._label_removal_result(inst) == (
            "ok", f"label 'AutoPipeline' not present on issue; {self.NOTE}",
        )
        client.remove_issue_label.assert_not_awaited()
        await inst._scan_once()
        assert client.update_issue_state.await_count == 1

    @pytest.mark.asyncio
    async def test_active_state_inside_the_trigger_states_does_not_take_the_issue_out(
        self, tmp_path,
    ):
        client = self._client(
            _make_issue(), state_result=True, label_result=RuntimeError("label gone"),
        )
        inst, _ = self._instance(
            tmp_path, client,
            AutoScanFilter(state_names=["Proposals", "In Progress"]),
        )

        await inst._scan_once()
        assert self._label_removal_result(inst) == ("failed", f"label gone; {self.NOTE}")

        await inst._scan_once()
        assert client.update_issue_state.await_count == 1
