from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobaide.core.claude_launcher import (
    NO_AUTO_MEMORY_ENV,
    AdHocLaunch,
    ClaudeLauncher,
    ClaudeOptions,
)
from mobaide.core.workspaces_config import WorkspaceConfig
from tests.conftest import skip_if_not_linux


def _make_workspace(path: str, *, key: str | None = None, conda: str | None = None) -> WorkspaceConfig:
    return WorkspaceConfig(
        name="test", path=path, linear_api_key=key, conda_env=conda
    )


@pytest.mark.asyncio
async def test_argv_minimal_adds_bypass(tmp_path: Path):
    """Default options force bypass mode — the mobile client cannot mediate
    approval dialogs, so a session with no explicit choice always skips
    permissions at the wire/launch layer (the mobile UI's own toggle starts
    off, but always sends its choice explicitly — see the ClaudeOptionsModel
    comments on both platforms). The default effort is unset, so no
    ``--effort`` flag; ``debug`` defaults off, so no ``--debug``."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions()
    )
    assert spec.argv == [
        "claude",
        "--dangerously-skip-permissions",
    ]


@pytest.mark.asyncio
async def test_argv_plan_mode_with_default_skip_permissions(tmp_path: Path):
    """When plan_mode is on and skip_permissions is True (the default),
    both --permission-mode plan and --allow-dangerously-skip-permissions are passed."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(plan_mode=True),
    )
    assert spec.argv == [
        "claude",
        "--permission-mode", "plan",
        "--allow-dangerously-skip-permissions",
    ]


@pytest.mark.asyncio
async def test_argv_plan_mode_without_skip_permissions(tmp_path: Path):
    """Plan mode with skip_permissions=False: only --permission-mode plan."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(plan_mode=True, skip_permissions=False),
    )
    assert spec.argv == [
        "claude",
        "--permission-mode", "plan",
    ]


@pytest.mark.asyncio
async def test_argv_all_flags(tmp_path: Path):
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(
            plan_mode=True,
            no_memory=True,
            model="opus",
            effort="xhigh",
            append_system_prompt="be terse",
            initial_prompt="hello world",
            debug=True,
        ),
    )
    assert spec.argv == [
        "claude",
        "--debug",
        "--permission-mode",
        "plan",
        "--allow-dangerously-skip-permissions",
        "--model",
        "opus",
        "--effort",
        "xhigh",
        "--append-system-prompt",
        "be terse",
        "--",
        "hello world",
    ]
    assert spec.env[NO_AUTO_MEMORY_ENV] == "1"
    assert "CLAUDE_NO_MEMORY" not in spec.env


@pytest.mark.asyncio
async def test_argv_debug_off_by_default_on_when_requested(tmp_path: Path):
    """``--debug`` is opt-in per session. It used to be unconditional, which put
    Claude Code's verbose diagnostics into every user's terminal."""
    launcher = ClaudeLauncher()
    off = await launcher.build(_make_workspace(str(tmp_path)), ClaudeOptions())
    assert "--debug" not in off.argv

    on = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions(debug=True),
    )
    assert on.argv[1] == "--debug"


@pytest.mark.asyncio
@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
async def test_argv_explicit_effort_emitted(tmp_path: Path, effort):
    """Every explicit level reaches the CLI — ``high`` included. Omitting it
    used to hand the session to the operator's persisted ``effortLevel`` /
    per-model default (``medium`` in practice), not the level the user picked."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions(effort=effort),
    )
    assert spec.argv[spec.argv.index("--effort") + 1] == effort


@pytest.mark.asyncio
async def test_argv_ultracode_keeps_chosen_effort(tmp_path: Path):
    """Since Claude Code 2.1.284 ultracode is a separate toggle that leaves the
    effort unchanged. Dropping --effort used to hand an ultracode session to the
    operator's persisted level instead of the one the user picked."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(effort="xhigh", ultracode=True),
    )
    assert spec.argv[spec.argv.index("--effort") + 1] == "xhigh"
    payload = json.loads(spec.argv[spec.argv.index("--settings") + 1])
    assert payload == {"ultracode": True}


@pytest.mark.asyncio
async def test_argv_effort_placed_before_prompt_separator(tmp_path: Path):
    """Regression guard: --effort MUST appear before the ``--`` separator,
    otherwise the level would be interpreted as part of the prompt passthrough."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(effort="max", initial_prompt="go"),
    )
    effort_idx = spec.argv.index("--effort")
    separator_idx = spec.argv.index("--")
    assert effort_idx < separator_idx
    assert spec.argv[effort_idx + 1] == "max"


@pytest.mark.asyncio
async def test_argv_settings_merges_fast_and_ultracode_inline(tmp_path: Path):
    """Without a hooks file (no session_id), fast_mode and ultracode are emitted
    as a single inline ``--settings`` JSON arg — never two ``--settings`` flags."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(fast_mode=True, ultracode=True),
    )
    assert spec.argv.count("--settings") == 1
    payload = json.loads(spec.argv[spec.argv.index("--settings") + 1])
    assert payload == {"fastMode": True, "ultracode": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("focus_mode", "view_mode"), [(True, "focus"), (False, "default")],
)
async def test_argv_focus_mode_sets_view_mode_inline(
    tmp_path: Path, focus_mode: bool, view_mode: str,
):
    """False maps to an explicit "default" so a sticky host-side /focus can't
    keep the session in focus view."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(focus_mode=focus_mode, fast_mode=True),
    )
    assert spec.argv.count("--settings") == 1
    payload = json.loads(spec.argv[spec.argv.index("--settings") + 1])
    assert payload == {"fastMode": True, "viewMode": view_mode}


@pytest.mark.asyncio
async def test_env_linear_key_injected(tmp_path: Path):
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path), key="lin_test_123"), ClaudeOptions()
    )
    assert spec.env["LINEAR_API_KEY"] == "lin_test_123"
    assert spec.env["PYTHONIOENCODING"] == "utf-8"


@pytest.mark.asyncio
async def test_env_prompt_caching_1h_always_set(tmp_path: Path):
    """Every spawn MUST carry ENABLE_PROMPT_CACHING_1H=1 so the claude CLI
    opts into the 1-hour prompt-cache TTL (v2.1.108+)."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(_make_workspace(str(tmp_path)), ClaudeOptions())
    assert spec.env["ENABLE_PROMPT_CACHING_1H"] == "1"


@pytest.mark.asyncio
async def test_env_prompt_caching_1h_overrides_outer_environment(
    tmp_path: Path, monkeypatch,
):
    """The preset is authoritative: even if the operator has
    ENABLE_PROMPT_CACHING_1H=0 in their shell, the spawn env must still be
    forced to "1"."""
    monkeypatch.setenv("ENABLE_PROMPT_CACHING_1H", "0")
    launcher = ClaudeLauncher()
    spec = await launcher.build(_make_workspace(str(tmp_path)), ClaudeOptions())
    assert spec.env["ENABLE_PROMPT_CACHING_1H"] == "1"


@pytest.mark.asyncio
async def test_mcp_json_written_when_key_present(tmp_path: Path):
    launcher = ClaudeLauncher()
    spec = await launcher.build(
        _make_workspace(str(tmp_path), key="lin_xyz"), ClaudeOptions()
    )
    mcp = tmp_path / ".mcp.json"
    assert mcp.exists()
    doc = json.loads(mcp.read_text())
    assert doc["mcpServers"]["linear"]["headers"]["Authorization"] == "Bearer lin_xyz"
    assert str(mcp) in spec.created_files

    settings = tmp_path / ".claude" / "settings.local.json"
    assert settings.exists()
    sdoc = json.loads(settings.read_text())
    assert sdoc["enabledPlugins"]["linear@claude-plugins-official"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
async def test_linear_server_joins_the_projects_own_mcp_json(tmp_path: Path, encoding):
    """Every Claude start used to write a new ``.mcp.json`` with the Linear
    server alone, so the user's other MCP servers were lost. Windows PowerShell
    5.1 saves the file with a byte order mark."""
    mcp = tmp_path / ".mcp.json"
    doc = {
        "note": "équipe données",
        "mcpServers": {
            "postgres": {"command": "npx", "args": ["-y", "pg-mcp"], "env": {"DB": "main"}},
            "linear": {"type": "http", "url": "https://old.example", "headers": {}},
        },
    }
    mcp.write_text(json.dumps(doc, ensure_ascii=False), encoding=encoding)
    workspace = _make_workspace(str(tmp_path), key="lin_new")

    spec = await ClaudeLauncher().build(workspace, ClaudeOptions())

    linear = {
        "type": "http",
        "url": "https://mcp.linear.app/mcp",
        "headers": {"Authorization": "Bearer lin_new"},
    }
    merged = json.loads(mcp.read_text(encoding="utf-8"))
    assert merged == {**doc, "mcpServers": {**doc["mcpServers"], "linear": linear}}
    assert str(mcp) in spec.created_files

    # With the entry in place, the next start leaves the user's formatting alone.
    reformatted = json.dumps(merged, indent=8).encode()
    mcp.write_bytes(reformatted)
    spec = await ClaudeLauncher().build(workspace, ClaudeOptions())
    assert mcp.read_bytes() == reformatted
    assert str(mcp) in spec.created_files


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        b'{"mcpServers": {"db": {"env": {"PW": "hunter2"}},}}',
        b'["hunter2"]',
        b'{"mcpServers": ["hunter2"]}',
        b'{"mcpServers": {"db": {"env": {"PW": "hunter2 \xff"}}}}',
    ],
    ids=["not-json", "not-an-object", "servers-not-an-object", "not-utf-8"],
)
async def test_an_mcp_json_that_cannot_be_merged_is_left_as_it_is(
    tmp_path: Path, caplog, content,
):
    """The session starts without the Linear server, and the log says so
    without the Linear key or the secrets in the file."""
    mcp = tmp_path / ".mcp.json"
    mcp.write_bytes(content)

    spec = await ClaudeLauncher().build(
        _make_workspace(str(tmp_path), key="lin_secret"), ClaudeOptions(),
    )

    assert mcp.read_bytes() == content
    assert str(mcp) not in spec.created_files
    [warning] = [r for r in caplog.records if r.levelname == "WARNING"]
    assert str(mcp) in warning.getMessage()
    assert "lin_secret" not in caplog.text
    assert "hunter2" not in caplog.text


@pytest.mark.asyncio
@skip_if_not_linux
async def test_linear_server_keeps_the_link_and_the_mode_of_mcp_json(tmp_path: Path):
    """The file can hold secrets, and a dotfiles setup links it."""
    shared = tmp_path / "dotfiles" / "mcp.json"
    shared.parent.mkdir()
    shared.write_text('{"mcpServers": {"db": {"command": "db-mcp"}}}')
    shared.chmod(0o640)
    project = tmp_path / "project"
    project.mkdir()
    (project / ".mcp.json").symlink_to(shared)

    await ClaudeLauncher().build(_make_workspace(str(project), key="lin_xyz"), ClaudeOptions())

    assert (project / ".mcp.json").is_symlink()
    assert set(json.loads(shared.read_text())["mcpServers"]) == {"db", "linear"}
    assert shared.stat().st_mode & 0o777 == 0o640


@pytest.mark.asyncio
async def test_settings_local_not_overwritten(tmp_path: Path):
    settings_dir = tmp_path / ".claude"
    settings_dir.mkdir()
    existing = settings_dir / "settings.local.json"
    existing.write_text('{"keep": "me"}')
    launcher = ClaudeLauncher()
    await launcher.build(
        _make_workspace(str(tmp_path), key="lin_xyz"), ClaudeOptions()
    )
    assert json.loads(existing.read_text()) == {"keep": "me"}


class _FakeWorktreeMgr:
    """Test double capturing calls to ``create_worktree``.

    Mirrors the real signature (``slug``, ``workspace_root``, ``branch_name=``)
    so tests can assert what the launcher handed off.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def create_worktree(
        self, slug, workspace_root, *, branch_name=None, base_branch=None,
    ):
        from mobaide.linear.worktree import WorktreeResult

        effective_branch = branch_name if branch_name is not None else slug
        self.calls.append(
            {"slug": slug, "project_root": workspace_root, "branch_name": branch_name}
        )
        wt = Path(workspace_root) / "wt" / slug
        wt.mkdir(parents=True, exist_ok=True)
        return WorktreeResult(
            path=str(wt), is_new=True, branch=effective_branch
        )


@pytest.mark.asyncio
async def test_cwd_resolution_with_worktree(tmp_path: Path):
    # CLA-20: launcher now skips worktree creation for non-git workspaces.
    (tmp_path / ".git").mkdir()
    launcher = ClaudeLauncher(worktree_mgr=_FakeWorktreeMgr())  # type: ignore[arg-type]
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(worktree=True, identifier="CLA-99", title="My Task"),
    )
    assert "cla-99-my-task" in spec.cwd


@pytest.mark.asyncio
async def test_cwd_resolution_autoscan_uses_slug_no_explicit_branch(tmp_path: Path):
    """Auto Scan (``identifier`` set) calls ``create_worktree`` without the
    ``branch_name`` kwarg so the WorktreeManager applies its prefix convention
    (``feature/mobaide/<slug>``)."""
    (tmp_path / ".git").mkdir()
    mgr = _FakeWorktreeMgr()
    launcher = ClaudeLauncher(worktree_mgr=mgr)  # type: ignore[arg-type]
    await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(worktree=True, identifier="CLA-99", title="My Task"),
    )
    assert len(mgr.calls) == 1
    assert mgr.calls[0]["branch_name"] is None
    assert mgr.calls[0]["slug"] == "cla-99-my-task"


@pytest.mark.asyncio
async def test_cwd_resolution_standard_uses_branch_name_verbatim(tmp_path: Path):
    """Standard mode: the user's entered ``branch_name`` is passed verbatim
    as the branch — no prefix applied, no slug wrapping. The worktree directory
    name is derived from the branch by slugifying it (so ``feature/my-fix``
    becomes dir ``feature-my-fix``)."""
    (tmp_path / ".git").mkdir()
    mgr = _FakeWorktreeMgr()
    launcher = ClaudeLauncher(worktree_mgr=mgr)  # type: ignore[arg-type]
    await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(worktree=True, branch_name="feature/my-fix"),
    )
    assert len(mgr.calls) == 1
    assert mgr.calls[0]["branch_name"] == "feature/my-fix"
    assert mgr.calls[0]["slug"] == "feature-my-fix"


@pytest.mark.asyncio
async def test_cwd_resolution_standard_empty_branch_auto_generates(tmp_path: Path):
    """With ``worktree=True`` and no identifier/branch_name, the launcher must
    still create a worktree — auto-generating a unique branch name so two
    consecutive Standard sessions never collide on the same directory."""
    (tmp_path / ".git").mkdir()
    mgr = _FakeWorktreeMgr()
    launcher = ClaudeLauncher(worktree_mgr=mgr)  # type: ignore[arg-type]
    await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(worktree=True),
    )
    assert len(mgr.calls) == 1
    branch = mgr.calls[0]["branch_name"]
    assert isinstance(branch, str)
    assert branch.startswith("claude-session-")


@pytest.mark.asyncio
async def test_cwd_resolution_worktree_true_without_mgr_raises(tmp_path: Path):
    """Dropping the silent fallback: when ``worktree=True`` but no
    ``WorktreeManager`` is wired, fail loud rather than landing the user
    back in workspace root."""
    (tmp_path / ".git").mkdir()
    launcher = ClaudeLauncher()

    with pytest.raises(RuntimeError, match="WorktreeManager"):
        await launcher.build(
            _make_workspace(str(tmp_path)),
            ClaudeOptions(worktree=True, branch_name="x"),
        )


@pytest.mark.asyncio
async def test_cwd_resolution_worktree_propagates_creation_error(tmp_path: Path):
    """When ``create_worktree`` raises ``WorktreeCreationError``, the launcher
    propagates it — the router maps it to HTTP 400 so the user sees the git
    stderr."""
    from mobaide.linear.worktree import WorktreeCreationError

    class _FailingMgr:
        async def create_worktree(self, slug, workspace_root, *, branch_name=None, base_branch=None):
            raise WorktreeCreationError(
                branch=branch_name or slug, path="/x", stderr="boom"
            )

    (tmp_path / ".git").mkdir()
    launcher = ClaudeLauncher(worktree_mgr=_FailingMgr())  # type: ignore[arg-type]
    with pytest.raises(WorktreeCreationError):
        await launcher.build(
            _make_workspace(str(tmp_path)),
            ClaudeOptions(worktree=True, branch_name="my-branch"),
        )


@pytest.mark.asyncio
async def test_mcp_json_written_into_worktree_dir(tmp_path: Path):
    """Regression for Bug 6: when a worktree is created, ``.mcp.json`` must
    land inside the worktree directory (the session's actual CWD), not in the
    workspace root."""
    (tmp_path / ".git").mkdir()
    mgr = _FakeWorktreeMgr()
    launcher = ClaudeLauncher(worktree_mgr=mgr)  # type: ignore[arg-type]
    spec = await launcher.build(
        _make_workspace(str(tmp_path), key="lin_k"),
        ClaudeOptions(worktree=True, branch_name="feat/x"),
    )
    mcp = Path(spec.cwd) / ".mcp.json"
    assert mcp.exists()
    workspace_root_mcp = tmp_path / ".mcp.json"
    assert not workspace_root_mcp.exists(), (
        ".mcp.json must not leak to the workspace root"
    )


# ---------------------------------------------------------------------------
# Pre-spawn cwd existence check (reconcile-workspace-path-format)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_cwd_missing_directory_raises_file_not_found(
    tmp_path: Path,
):
    """The launcher must fail fast with a clean ``FileNotFoundError`` when
    the workspace path does not exist — so the session router can surface a
    readable 400 to the mobile client instead of letting ``pywinpty`` emit
    a ``repr``-escaped path that the client renders with 4 backslashes."""
    missing = tmp_path / "does" / "not" / "exist"
    launcher = ClaudeLauncher()

    with pytest.raises(FileNotFoundError) as exc_info:
        await launcher.build(
            _make_workspace(str(missing)),
            ClaudeOptions(worktree=False),
        )

    # The ``filename`` attribute is the plain string the router wants to
    # interpolate via f-string — not ``str(exc)``, which embeds ``repr``.
    assert exc_info.value.filename == str(missing)
    assert exc_info.value.errno == 2


@pytest.mark.asyncio
async def test_resolve_cwd_worktree_fallback_also_checks_existence(
    tmp_path: Path,
):
    """When worktree is requested for a non-git workspace the launcher falls
    back to ``workspace.path`` — the existence check must still apply on that
    branch so the failure is reported at the same clean point."""
    missing = tmp_path / "ghost"
    launcher = ClaudeLauncher()

    with pytest.raises(FileNotFoundError):
        await launcher.build(
            _make_workspace(str(missing)),
            ClaudeOptions(worktree=True),
        )


@pytest.mark.asyncio
async def test_adhoc_launch_missing_cwd_raises_file_not_found(tmp_path: Path):
    """Ad-hoc cwd must exist on disk — same failure shape as the workspace
    path branch so the router/relay error mapping stays uniform."""
    missing = tmp_path / "no" / "such" / "dir"
    launcher = ClaudeLauncher()

    with pytest.raises(FileNotFoundError) as exc_info:
        await launcher.build(AdHocLaunch(cwd=str(missing)), ClaudeOptions())

    assert exc_info.value.filename == str(missing)
    assert exc_info.value.errno == 2


@pytest.mark.asyncio
async def test_adhoc_launch_ignores_worktree_flag(tmp_path: Path):
    """A stale client may still send ``worktree=True`` for a custom path.
    Ad-hoc launches must silently downgrade — never call the
    :class:`WorktreeManager`, never raise — and just spawn in the target
    cwd. The downgrade is logged for auditability."""
    # Even with a ``.git`` directory present, ad-hoc must NOT consult the
    # worktree manager because there is no stored workspace / branch_prefix
    # to use.
    (tmp_path / ".git").mkdir()
    mgr = _FakeWorktreeMgr()
    launcher = ClaudeLauncher(worktree_mgr=mgr)  # type: ignore[arg-type]

    spec = await launcher.build(
        AdHocLaunch(cwd=str(tmp_path)),
        ClaudeOptions(worktree=True, branch_name="feature/x"),
    )

    assert spec.cwd == str(tmp_path)
    assert mgr.calls == [], (
        "WorktreeManager must not be invoked for AdHocLaunch even when "
        "worktree=True is requested"
    )


@pytest.mark.asyncio
async def test_adhoc_launch_env_omits_linear_api_key(
    tmp_path: Path, monkeypatch,
):
    """Ad-hoc sessions have no stored workspace, so no ``LINEAR_API_KEY``
    can be injected — even if the outer shell happens to export one,
    the launcher must not surface it (that would leak the operator's
    key into an arbitrary user-supplied folder context)."""
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    launcher = ClaudeLauncher()
    spec = await launcher.build(AdHocLaunch(cwd=str(tmp_path)), ClaudeOptions())
    assert "LINEAR_API_KEY" not in spec.env


@pytest.mark.asyncio
async def test_adhoc_launch_writes_no_workspace_files(tmp_path: Path):
    """Polluting an arbitrary user-supplied directory with ``.mcp.json`` /
    ``.claude/settings.local.json`` would be a surprise — the ad-hoc
    branch of ``_write_workspace_files`` must short-circuit and write
    nothing. ``spec.created_files`` is empty for the same reason."""
    launcher = ClaudeLauncher()
    spec = await launcher.build(AdHocLaunch(cwd=str(tmp_path)), ClaudeOptions())

    assert spec.created_files == []
    assert not (tmp_path / ".mcp.json").exists()
    assert not (tmp_path / ".claude").exists()


@pytest.mark.asyncio
async def test_adhoc_launch_argv_matches_workspace_launch(tmp_path: Path):
    """argv is built independently of the target — switching from a
    :class:`WorkspaceConfig` to an :class:`AdHocLaunch` must produce the
    same flags for the same :class:`ClaudeOptions`. Regression guard:
    if a future refactor sneaks a workspace-specific flag into
    ``_build_argv``, this test catches it."""
    launcher = ClaudeLauncher()
    opts = ClaudeOptions(plan_mode=True, initial_prompt="hello")

    workspace_spec = await launcher.build(_make_workspace(str(tmp_path)), opts)
    adhoc_spec = await launcher.build(AdHocLaunch(cwd=str(tmp_path)), opts)

    assert workspace_spec.argv == adhoc_spec.argv


# When (and only when) a ``session_id`` is supplied AND the launcher was built
# with both ``hook_port`` and ``hook_token``, ``build`` writes a per-session
# ``--settings`` file and injects MOBAIDE_* env vars. Both the interactive
# create path and the Auto Scan scanner now supply a session_id; a build
# without one (or on a hookless launcher) still gets no hooks.


@pytest.fixture
def _isolated_hooks_tempdir(monkeypatch, tmp_path):
    """Redirect ``hook_settings``' temp-dir lookup into ``tmp_path``."""
    from mobaide.core import hook_settings

    monkeypatch.setattr(
        hook_settings.tempfile, "gettempdir", lambda: str(tmp_path),
    )
    return tmp_path


@pytest.mark.asyncio
async def test_hooks_injected_when_session_and_config_present(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    spec = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions(), session_id="sid-1",
    )

    assert "--settings" in spec.argv
    settings_path = spec.argv[spec.argv.index("--settings") + 1]
    assert Path(settings_path).exists()
    assert settings_path in spec.created_files
    # env belt-and-suspenders also present.
    assert spec.env["MOBAIDE_SESSION_ID"] == "sid-1"
    assert spec.env["MOBAIDE_HOOK_TOKEN"] == "tok-1"
    assert spec.env["MOBAIDE_HOOK_URL"] == "http://127.0.0.1:9001/internal/hook"


@pytest.mark.asyncio
async def test_settings_flag_precedes_prompt_separator(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    # --settings must land in the flag section, before the ``--`` prompt
    # passthrough, or the path would be swallowed as a prompt argument.
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(initial_prompt="go"),
        session_id="sid-1",
    )
    assert spec.argv.index("--settings") < spec.argv.index("--")


@pytest.mark.asyncio
async def test_no_hooks_without_session_id(tmp_path: Path, _isolated_hooks_tempdir):
    # A build without a session_id → no hooks, no env.
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    spec = await launcher.build(_make_workspace(str(tmp_path)), ClaudeOptions())

    assert "--settings" not in spec.argv
    assert "MOBAIDE_SESSION_ID" not in spec.env
    assert "MOBAIDE_HOOK_URL" not in spec.env
    assert "MOBAIDE_HOOK_TOKEN" not in spec.env


@pytest.mark.asyncio
async def test_hooks_file_url_bakes_session_id(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    # The settings file the launcher writes must carry this session's id in
    # the hook URLs — the correlation mechanism the multi-session test relies
    # on end-to-end.
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    spec = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions(), session_id="sid-unique",
    )
    settings_path = spec.argv[spec.argv.index("--settings") + 1]
    doc = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    url = doc["hooks"]["Stop"][0]["hooks"][0]["url"]
    assert "session_id=sid-unique" in url


@pytest.mark.asyncio
async def test_settings_file_merges_fast_and_ultracode(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    """With a hooks file, fast_mode / ultracode merge into that single file
    (top level, alongside ``hooks``) — still one ``--settings`` flag, no inline
    duplicate."""
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(fast_mode=True, ultracode=True),
        session_id="sid-merge",
    )
    assert spec.argv.count("--settings") == 1
    settings_path = spec.argv[spec.argv.index("--settings") + 1]
    doc = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    assert doc["fastMode"] is True
    assert doc["ultracode"] is True
    assert "hooks" in doc


@pytest.mark.asyncio
async def test_settings_file_merges_view_mode(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    spec = await launcher.build(
        _make_workspace(str(tmp_path)),
        ClaudeOptions(focus_mode=True),
        session_id="sid-focus",
    )
    assert spec.argv.count("--settings") == 1
    settings_path = spec.argv[spec.argv.index("--settings") + 1]
    doc = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    assert doc["viewMode"] == "focus"
    assert "hooks" in doc


@pytest.mark.asyncio
async def test_hooks_file_removed_when_binary_resolution_fails(
    tmp_path: Path, _isolated_hooks_tempdir, monkeypatch,
):
    """A build that dies after the hooks write must unlink the just-written
    settings file before re-raising — the ``SessionEnd`` hook that normally
    deletes it never fires for a session that never spawned."""
    from mobaide.core import claude_launcher
    from mobaide.core.claude_launcher import ClaudeBinaryNotFoundError

    def _raise(override=None):
        raise ClaudeBinaryNotFoundError(searched_paths=["PATH:claude"])

    monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", _raise)

    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    with pytest.raises(ClaudeBinaryNotFoundError):
        await launcher.build(
            _make_workspace(str(tmp_path)), ClaudeOptions(), session_id="sid-orphan",
        )

    hooks_dir = tmp_path / "mobaide_hooks_9001"
    assert hooks_dir.is_dir(), "the hooks file was written before the failure"
    assert not (hooks_dir / "sid-orphan.json").exists()


@pytest.mark.asyncio
async def test_hooks_file_removed_when_worktree_creation_fails(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    from mobaide.linear.worktree import WorktreeCreationError

    class _FailingMgr:
        async def create_worktree(self, slug, workspace_root, *, branch_name=None, base_branch=None):
            raise WorktreeCreationError(
                branch=branch_name or slug, path="/x", stderr="boom"
            )

    (tmp_path / ".git").mkdir()
    launcher = ClaudeLauncher(
        worktree_mgr=_FailingMgr(),  # type: ignore[arg-type]
        hook_port=9001, hook_token="tok-1",
    )
    with pytest.raises(WorktreeCreationError):
        await launcher.build(
            _make_workspace(str(tmp_path)),
            ClaudeOptions(worktree=True, branch_name="my-branch"),
            session_id="sid-wt-fail",
        )

    hooks_dir = tmp_path / "mobaide_hooks_9001"
    assert hooks_dir.is_dir(), "the hooks file was written before the failure"
    assert not (hooks_dir / "sid-wt-fail.json").exists()


def test_discard_session_hooks_removes_file(_isolated_hooks_tempdir):
    """The scanner calls this when ``create_session`` fails after a successful
    build — the orphaned hooks settings file must go away."""
    from mobaide.core.hook_settings import write_session_hooks

    path = write_session_hooks("sid-discard", 9001, "tok-1")
    assert path.exists()

    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")
    launcher.discard_session_hooks("sid-discard")
    assert not path.exists()

    # Best-effort contract: a second discard (file already gone) must not raise.
    launcher.discard_session_hooks("sid-discard")


def test_resolve_binary_honours_override(monkeypatch, tmp_path):
    """The configured ``claude_bin_override`` must flow through ``resolve_binary``
    so an operator's ``MOBAIDE_CLAUDE_BIN``-equivalent decides availability the
    same way it decides the spawn binary. The pinned resolver echoes its
    ``override`` argument so we can assert the launcher forwarded it."""
    from mobaide.core import claude_launcher

    captured: dict[str, object] = {}

    def _echo(override=None):
        captured["override"] = override
        return override or "claude"

    monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", _echo)

    override_path = str(tmp_path / "vendored-claude")
    launcher = ClaudeLauncher(claude_bin_override=override_path)
    assert launcher.resolve_binary() == override_path
    assert captured["override"] == override_path


# Code Mode: one env var, on a Claude Code new enough to read it.


def _claude_reports(monkeypatch, version):
    """Pin what ``claude --version`` reports, without running a CLI."""
    from mobaide.core import cli_launcher

    asked: list[tuple[str, dict[str, str] | None]] = []

    def _version(cli_bin, env=None):
        asked.append((cli_bin, env))
        return version

    monkeypatch.setattr(cli_launcher, "cli_version", _version)
    return asked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version", [(2, 1, 323), (3, 0, 0), None], ids=["minimum", "newer", "unknown"],
)
async def test_code_mode_turns_the_experiment_on(tmp_path: Path, monkeypatch, version):
    """A version that cannot be read does not block the launch."""
    from mobaide.core.claude_launcher import CODE_MODE_ENV

    monkeypatch.delenv(CODE_MODE_ENV, raising=False)
    _claude_reports(monkeypatch, version)

    spec = await ClaudeLauncher().build(
        _make_workspace(str(tmp_path)), ClaudeOptions(code_mode=True),
    )

    assert spec.env[CODE_MODE_ENV] == "1"
    assert spec.argv == ["claude", "--dangerously-skip-permissions"]


@pytest.mark.asyncio
async def test_code_mode_off_sets_nothing_and_runs_no_version_check(
    tmp_path: Path, monkeypatch,
):
    from mobaide.core.claude_launcher import CODE_MODE_ENV

    monkeypatch.delenv(CODE_MODE_ENV, raising=False)
    asked = _claude_reports(monkeypatch, (1, 0, 0))

    spec = await ClaudeLauncher().build(_make_workspace(str(tmp_path)), ClaudeOptions())

    assert CODE_MODE_ENV not in spec.env
    assert asked == []


@pytest.mark.asyncio
async def test_code_mode_on_an_older_claude_fails_with_what_to_do(
    tmp_path: Path, monkeypatch, _isolated_hooks_tempdir,
):
    """An older Claude Code ignores the variable and says nothing: the user
    must learn why Code Mode is missing, and no hooks file may be left."""
    _claude_reports(monkeypatch, (2, 1, 322))
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")

    with pytest.raises(ValueError) as excinfo:
        await launcher.build(
            _make_workspace(str(tmp_path)), ClaudeOptions(code_mode=True), session_id="sid-old",
        )

    message = str(excinfo.value)
    assert "2.1.323" in message
    assert "2.1.322" in message
    assert "claude update" in message
    assert not (tmp_path / "mobaide_hooks_9001" / "sid-old.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "version", "refused"),
    [
        (False, (2, 1, 331), False),
        (True, (2, 1, 331), True),
        (True, (2, 1, 332), False),
    ],
    ids=["terminal", "chat-too-old", "chat-minimum"],
)
async def test_code_mode_in_the_chat_needs_a_later_claude(
    tmp_path: Path, monkeypatch, chat, version, refused,
):
    """Claude Code runs Code Mode through the Agent SDK, which the chat view
    uses, only from a later release than in its terminal UI."""
    _claude_reports(monkeypatch, version)
    check = ClaudeLauncher().check_code_mode(_make_workspace(str(tmp_path)), chat=chat)

    if refused:
        with pytest.raises(ValueError) as excinfo:
            await check
        assert "2.1.332" in str(excinfo.value)
        assert "claude update" in str(excinfo.value)
    else:
        await check


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("version", "known"),
    [((2, 1, 332), True), ((3, 0, 0), True), ((2, 1, 331), False), (None, False)],
    ids=["minimum", "newer", "too-old", "unreadable"],
)
async def test_chat_code_mode_is_known_only_on_a_readable_new_enough_claude(
    tmp_path: Path, monkeypatch, version, known,
):
    """A load sends Code Mode only to a Claude Code known to run it in a
    chat: an unreadable version is no proof."""
    import os

    from mobaide.core import claude_launcher

    binary = os.path.join("/opt", "claude", "bin", "claude")
    monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", lambda *_a, **_k: binary)
    monkeypatch.setenv("PATH", "/usr/bin")
    asked: list[tuple[str, dict[str, str] | None]] = []

    def _version(cli_bin, env=None):
        asked.append((cli_bin, env))
        return version

    monkeypatch.setattr(claude_launcher, "cli_version", _version)

    assert await ClaudeLauncher().chat_code_mode_known(_make_workspace(str(tmp_path))) is known
    # The launch env, so an npm Claude Code finds its ``node``.
    [(cli_bin, env)] = asked
    assert cli_bin == binary
    assert env is not None
    assert env["PATH"].split(os.pathsep)[0] == os.path.join("/opt", "claude", "bin")


@pytest.mark.asyncio
async def test_chat_code_mode_is_not_known_without_a_claude(tmp_path: Path, monkeypatch):
    from mobaide.core import claude_launcher
    from mobaide.core.claude_launcher import ClaudeBinaryNotFoundError

    def _raise(override=None):
        raise ClaudeBinaryNotFoundError(searched_paths=["PATH:claude"])

    monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", _raise)

    assert await ClaudeLauncher().chat_code_mode_known(_make_workspace(str(tmp_path))) is False


@pytest.mark.asyncio
async def test_code_mode_version_check_finds_the_node_next_to_an_npm_claude(
    tmp_path: Path, monkeypatch,
):
    """An npm install of Claude Code is a Node script whose ``node`` sits
    next to it; without that folder on ``PATH`` the check reads no version."""
    import os

    from mobaide.core import claude_launcher

    binary = os.path.join("/opt", "claude", "bin", "claude")
    monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", lambda *_a, **_k: binary)
    monkeypatch.setenv("PATH", "/usr/bin")
    asked = _claude_reports(monkeypatch, (2, 1, 323))

    await ClaudeLauncher().build(_make_workspace(str(tmp_path)), ClaudeOptions(code_mode=True))

    [(cli_bin, env)] = asked
    assert cli_bin == binary
    assert env is not None
    assert env["PATH"].split(os.pathsep) == [os.path.join("/opt", "claude", "bin"), "/usr/bin"]


@pytest.mark.asyncio
async def test_code_mode_version_check_runs_with_the_workspace_conda_env(
    tmp_path: Path, monkeypatch,
):
    """The gate asks ``--version`` with the env the session launches with, so
    a ``node`` from the workspace's conda env is found there too."""
    import os

    from mobaide.core import claude_launcher

    binary = os.path.join("/opt", "claude", "bin", "claude")
    monkeypatch.setattr(claude_launcher, "_resolve_claude_binary", lambda *_a, **_k: binary)
    monkeypatch.setattr(claude_launcher, "conda_env_bin", lambda _env: "/conda/envs/web/bin")
    monkeypatch.setenv("PATH", "/usr/bin")
    asked = _claude_reports(monkeypatch, (2, 1, 323))

    spec = await ClaudeLauncher().build(
        _make_workspace(str(tmp_path), conda="web"), ClaudeOptions(code_mode=True),
    )

    [(_, env)] = asked
    assert env is not None
    assert env["PATH"].split(os.pathsep) == [
        os.path.join("/opt", "claude", "bin"), "/conda/envs/web/bin", "/usr/bin",
    ]
    assert env == spec.env


def _hooks_doc(spec) -> dict:
    settings_path = spec.argv[spec.argv.index("--settings") + 1]
    return json.loads(Path(settings_path).read_text(encoding="utf-8"))


def _all_hooks(doc: dict) -> list[dict]:
    return [
        hook
        for entries in doc["hooks"].values()
        for entry in entries
        for hook in entry["hooks"]
    ]


@pytest.mark.asyncio
async def test_code_mode_hooks_fail_open(tmp_path: Path, monkeypatch, _isolated_hooks_tempdir):
    """In Code Mode a hook that fails or times out refuses the tool call: a
    stalled agent must not block Claude's work."""
    _claude_reports(monkeypatch, (2, 1, 323))
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")

    spec = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions(code_mode=True), session_id="sid-cm",
    )

    hooks = _all_hooks(_hooks_doc(spec))
    assert hooks
    assert all(hook["onFailure"] == "continue" for hook in hooks)


@pytest.mark.asyncio
async def test_hooks_without_code_mode_carry_no_on_failure_key(
    tmp_path: Path, _isolated_hooks_tempdir,
):
    """An older Claude Code stops at an "invalid settings" dialog on a key it
    does not know: only Code Mode, which needs a newer CLI, may write it."""
    launcher = ClaudeLauncher(hook_port=9001, hook_token="tok-1")

    spec = await launcher.build(
        _make_workspace(str(tmp_path)), ClaudeOptions(), session_id="sid-plain",
    )

    assert all("onFailure" not in hook for hook in _all_hooks(_hooks_doc(spec)))
