from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobaide.agent.sessions.models import CodexOptionsModel
from mobaide.core import cli_launcher, codex_auth, codex_launcher
from mobaide.core.claude_launcher import AdHocLaunch
from mobaide.core.codex_launcher import (
    CodexAuthRequiredError,
    CodexBinaryNotFoundError,
    CodexLauncher,
    CodexOptions,
)
from mobaide.core.workspaces_config import WorkspaceConfig

# Captured before the autouse ``_pin_codex_binary`` / ``_pin_model_enumeration``
# fixtures swap them, so the resolver/runner tests below exercise the real
# implementations.
_REAL_CODEX_RESOLVER = codex_launcher._resolve_codex_binary
_REAL_RUN_CODEX_MODELS = codex_launcher._run_codex_models


@pytest.fixture(autouse=True)
def _codex_authed_by_default(monkeypatch):
    """Default every launcher test to an authenticated Codex.

    Most tests here exercise argv/env/cwd, not auth, so the CLA-71 ``build()``
    auth guard would otherwise trip them in a clean CI env (no
    ``~/.codex/auth.json``, no ``OPENAI_API_KEY``) — they'd raise
    ``CodexAuthRequiredError`` before reaching their assertions, and pass only on
    a host that happens to be Codex-authed. The auth-specific tests override this
    (the negative ones via ``_unauthenticated_codex_env``; the positive ones set
    their own env in the test body), so this default never masks them.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-default")


def _make_workspace(path: str, *, conda: str | None = None) -> WorkspaceConfig:
    return WorkspaceConfig(name="test", path=path, conda_env=conda)


# ---------------------------------------------------------------------------
# argv
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_argv_default_is_sandboxed_non_interactive_preset(tmp_path: Path):
    """Default options reproduce the v1 preset: sandboxed, no approval prompts
    (the mobile client cannot mediate them yet), high reasoning effort."""
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())
    assert spec.argv == [
        "codex",
        "--sandbox", "workspace-write",
        "--ask-for-approval", "never",
        "-c", "model_reasoning_effort=high",
    ]


@pytest.mark.asyncio
async def test_argv_full_auto_omits_sandbox_and_approval(tmp_path: Path):
    """full_auto maps to --dangerously-bypass-approvals-and-sandbox, which is
    mutually exclusive with the sandbox/approval flags — those must be dropped."""
    spec = await CodexLauncher().build(
        _make_workspace(str(tmp_path)), CodexOptions(full_auto=True),
    )
    assert "--dangerously-bypass-approvals-and-sandbox" in spec.argv
    assert "--sandbox" not in spec.argv
    assert "--ask-for-approval" not in spec.argv


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("options", "flag"),
    [
        pytest.param(
            CodexOptions(auto_review=True, sandbox="read-only", approval="never"),
            "--approve-for-me", id="auto-review",
        ),
        pytest.param(
            CodexOptions(auto_review=True, full_auto=True),
            "--dangerously-bypass-approvals-and-sandbox", id="full-auto-wins",
        ),
    ],
)
async def test_argv_auto_review_sends_neither_sandbox_nor_approval(
    tmp_path: Path, monkeypatch, options, flag,
):
    """``--approve-for-me`` sets the workspace-write sandbox and on-request
    approvals itself, and Codex rejects ``--sandbox`` next to it: the
    sandbox/approval the client also sent must not reach argv."""
    monkeypatch.setattr(cli_launcher, "cli_version", lambda *_a, **_kw: (0, 147, 0))
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), options)
    assert flag in spec.argv
    assert {"--approve-for-me", "--dangerously-bypass-approvals-and-sandbox"} & set(spec.argv) == {flag}
    assert "--sandbox" not in spec.argv
    assert "--ask-for-approval" not in spec.argv


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("version", "refused"),
    [
        pytest.param((0, 146, 9), True, id="older"),
        pytest.param((0, 147, 0), False, id="minimum"),
        pytest.param(None, False, id="unreadable"),
    ],
)
async def test_build_refuses_auto_review_on_a_codex_too_old_for_it(
    tmp_path: Path, monkeypatch, version, refused,
):
    """An older Codex cannot parse ``--approve-for-me`` and the session would
    exit at once; a version that cannot be read does not block the launch."""
    asked: list[str] = []

    def _version(cli_bin, env=None):
        asked.append(cli_bin)
        return version

    monkeypatch.setattr(cli_launcher, "cli_version", _version)
    build = CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions(auto_review=True))

    if refused:
        with pytest.raises(ValueError) as excinfo:
            await build
        assert str(excinfo.value) == (
            "Auto review needs Codex 0.147.0 or later. This PC has 0.146.9: "
            "run `codex update` there, or pick another preset."
        )
    else:
        assert "--approve-for-me" in (await build).argv
    # A refusal asks a second time, past the version cache.
    assert asked == ["codex", "codex"][: 1 + refused]


@pytest.mark.asyncio
async def test_argv_initial_prompt_is_trailing_positional(tmp_path: Path):
    """Codex takes the prompt as the trailing positional, after ``--``."""
    spec = await CodexLauncher().build(
        _make_workspace(str(tmp_path)), CodexOptions(initial_prompt="do the thing"),
    )
    assert spec.argv[-2:] == ["--", "do the thing"]


@pytest.mark.asyncio
async def test_argv_prompt_that_looks_like_a_flag_stays_the_prompt(tmp_path: Path):
    """Auto Scan puts third-party issue text in the prompt: after ``--`` a
    prompt that starts with ``-`` can never become a Codex option."""
    prompt = "--dangerously-bypass-approvals-and-sandbox fix it"
    spec = await CodexLauncher().build(
        _make_workspace(str(tmp_path)), CodexOptions(initial_prompt=prompt),
    )
    assert spec.argv[-2:] == ["--", prompt]
    assert spec.argv.count(prompt) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options",
    [
        pytest.param(
            lambda: CodexOptionsModel.model_validate({"approval": "untrusted"}).to_options(),
            id="wire-payload",
        ),
        pytest.param(lambda: CodexOptions(approval="untrusted"), id="restored-options"),
    ],
)
async def test_argv_retired_untrusted_approval_launches_as_on_request(tmp_path: Path, options):
    """Codex 0.149 rejects ``--ask-for-approval untrusted``. Released clients
    still send it, and saved Auto Scan options and restored sessions reach
    ``CodexOptions`` without the wire model, so both paths must launch with
    ``on-request``."""
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), options())
    i = spec.argv.index("--ask-for-approval")
    assert spec.argv[i + 1] == "on-request"
    assert "untrusted" not in spec.argv


# ---------------------------------------------------------------------------
# env
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_env_adds_no_claude_specific_vars(tmp_path: Path, monkeypatch):
    """Codex copies the inherited env but ADDS none of Claude's extras: no
    forced 1h-cache preset, no attention-hook vars, and — even for a workspace
    carrying a Linear key — no injected ``LINEAR_API_KEY``. The parent env is
    cleared first so the assertion isolates what the launcher itself injects."""
    for key in (
        "ENABLE_PROMPT_CACHING_1H", "MOBAIDE_SESSION_ID",
        "MOBAIDE_HOOK_URL", "MOBAIDE_HOOK_TOKEN", "LINEAR_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    proj = WorkspaceConfig(
        name="t", path=str(tmp_path), linear_api_key="lin_secret",
    )
    spec = await CodexLauncher().build(proj, CodexOptions())
    assert "ENABLE_PROMPT_CACHING_1H" not in spec.env
    assert "MOBAIDE_SESSION_ID" not in spec.env
    assert "LINEAR_API_KEY" not in spec.env


@pytest.mark.asyncio
async def test_env_prepends_binary_dir_to_path(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        codex_launcher, "_resolve_codex_binary",
        lambda *_a, **_k: os.path.join("/opt", "cx", "bin", "codex"),
    )
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())
    assert spec.env["PATH"].split(os.pathsep)[0] == os.path.join("/opt", "cx", "bin")


# ---------------------------------------------------------------------------
# cwd / workspace files
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cwd_missing_raises_clean_file_not_found(tmp_path: Path):
    missing = tmp_path / "does" / "not" / "exist"
    with pytest.raises(FileNotFoundError) as exc_info:
        await CodexLauncher().build(_make_workspace(str(missing)), CodexOptions())
    assert exc_info.value.filename == str(missing)
    assert exc_info.value.errno == 2


class _RecordingWorktreeMgr:
    """Minimal WorktreeManager double mirroring the real signature; returns a
    real (existing) worktree dir so ``check_cwd_exists`` passes."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def create_worktree(self, slug, workspace_root, *, branch_name=None, base_branch=None):
        from mobaide.linear.worktree import WorktreeResult

        self.calls.append({"slug": slug, "branch_name": branch_name})
        wt = Path(workspace_root) / "wt" / slug
        wt.mkdir(parents=True, exist_ok=True)
        return WorktreeResult(
            path=str(wt), is_new=True, branch=branch_name or slug,
        )


@pytest.mark.asyncio
async def test_cwd_worktree_on_git_workspace_resolves_to_worktree(tmp_path: Path):
    """worktree=True on a git workspace resolves cwd to the created worktree (not
    the workspace root) and hands the user's branch name to the manager verbatim."""
    (tmp_path / ".git").mkdir()
    mgr = _RecordingWorktreeMgr()
    spec = await CodexLauncher(worktree_mgr=mgr).build(  # type: ignore[arg-type]
        _make_workspace(str(tmp_path)),
        CodexOptions(worktree=True, branch_name="feature/x"),
    )
    assert len(mgr.calls) == 1
    assert mgr.calls[0]["branch_name"] == "feature/x"
    assert spec.cwd != str(tmp_path)
    assert "feature-x" in spec.cwd


@pytest.mark.asyncio
async def test_cwd_worktree_blank_branch_uses_codex_prefix(tmp_path: Path):
    """With no branch_name the launcher auto-generates one under the
    ``codex-session-`` prefix (distinct from Claude/Terminal prefixes)."""
    (tmp_path / ".git").mkdir()
    mgr = _RecordingWorktreeMgr()
    await CodexLauncher(worktree_mgr=mgr).build(  # type: ignore[arg-type]
        _make_workspace(str(tmp_path)), CodexOptions(worktree=True),
    )
    branch = mgr.calls[0]["branch_name"]
    assert isinstance(branch, str)
    assert branch.startswith("codex-session-")


@pytest.mark.asyncio
async def test_cwd_worktree_non_git_falls_back_to_root(tmp_path: Path):
    """A stale worktree=True for a non-git workspace is downgraded to the workspace
    root and the WorktreeManager is never touched."""
    mgr = _RecordingWorktreeMgr()
    spec = await CodexLauncher(worktree_mgr=mgr).build(  # type: ignore[arg-type]
        _make_workspace(str(tmp_path)), CodexOptions(worktree=True),
    )
    assert spec.cwd == str(tmp_path)
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_cwd_worktree_without_mgr_raises(tmp_path: Path):
    """worktree=True on a git workspace with no WorktreeManager wired fails loud
    rather than silently landing in the workspace root (mirrors Claude)."""
    (tmp_path / ".git").mkdir()
    with pytest.raises(RuntimeError, match="WorktreeManager"):
        await CodexLauncher().build(
            _make_workspace(str(tmp_path)),
            CodexOptions(worktree=True, branch_name="x"),
        )


@pytest.mark.asyncio
async def test_cwd_adhoc_worktree_is_ignored(tmp_path: Path):
    """Ad-hoc launches have no git/workspace context, so worktree=True is ignored
    and the bare cwd is used."""
    spec = await CodexLauncher().build(
        AdHocLaunch(cwd=str(tmp_path)), CodexOptions(worktree=True),
    )
    assert spec.cwd == str(tmp_path)


# ---------------------------------------------------------------------------
# binary resolution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_propagates_binary_not_found(tmp_path: Path, monkeypatch):
    def _raise(*_a, **_kw):
        raise CodexBinaryNotFoundError(searched_paths=["PATH:codex"])

    monkeypatch.setattr(codex_launcher, "_resolve_codex_binary", _raise)
    with pytest.raises(CodexBinaryNotFoundError):
        await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())


@pytest.mark.asyncio
async def test_launcher_forwards_override_to_resolver(tmp_path: Path, monkeypatch):
    captured: dict[str, str | None] = {}

    def _capture(override=None):
        captured["override"] = override
        return "codex"

    monkeypatch.setattr(codex_launcher, "_resolve_codex_binary", _capture)
    await CodexLauncher(codex_bin_override="/my/codex").build(
        _make_workspace(str(tmp_path)), CodexOptions(),
    )
    assert captured["override"] == "/my/codex"


# ---------------------------------------------------------------------------
# real resolver (override / env / not-found)
# ---------------------------------------------------------------------------


@pytest.fixture
def _clean_codex_env(monkeypatch):
    monkeypatch.delenv("MOBAIDE_CODEX_BIN", raising=False)
    yield


def _make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(stat.S_IRWXU)
    return path


def test_real_resolver_uses_env_var_override(monkeypatch, tmp_path, _clean_codex_env):
    fake = _make_executable(tmp_path / "mycodex")
    monkeypatch.setenv("MOBAIDE_CODEX_BIN", str(fake))
    assert _REAL_CODEX_RESOLVER() == str(fake)


# ---------------------------------------------------------------------------
# auth guard (CLA-71)
# ---------------------------------------------------------------------------


@pytest.fixture
def _unauthenticated_codex_env(monkeypatch, tmp_path):
    """Empty CODEX_HOME (no auth.json), no env key, and a ``codex login status``
    that reports logged-out — so ``codex_auth_present`` returns False
    deterministically, independent of the test host's real codex credentials."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        codex_auth.subprocess, "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 1, b"", b""),
    )
    yield


@pytest.mark.asyncio
async def test_build_raises_auth_required_when_unauthenticated(
    tmp_path: Path, _unauthenticated_codex_env,
):
    """``build()`` must raise ``CodexAuthRequiredError`` BEFORE any cwd/worktree
    work when neither an env key nor an auth.json is reachable — so the spawn
    path never launches an unauthenticated codex into its login TUI."""
    with pytest.raises(CodexAuthRequiredError):
        await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())


@pytest.mark.asyncio
async def test_build_auth_guard_runs_before_worktree_creation(
    tmp_path: Path, _unauthenticated_codex_env,
):
    """The guard fires before worktree resolution: a git workspace requesting a
    worktree with no WorktreeManager would otherwise raise the loud
    misconfiguration ``RuntimeError`` — proving auth is checked first."""
    (tmp_path / ".git").mkdir()
    with pytest.raises(CodexAuthRequiredError):
        await CodexLauncher().build(
            _make_workspace(str(tmp_path)),
            CodexOptions(worktree=True, branch_name="x"),
        )


@pytest.mark.asyncio
async def test_build_without_require_auth_skips_the_guard(
    tmp_path: Path, _unauthenticated_codex_env,
):
    """A chat session builds with ``require_auth=False``: it offers the sign-in
    itself, so an unauthenticated host still gets a launch spec."""
    spec = await CodexLauncher().build(
        _make_workspace(str(tmp_path)), CodexOptions(), require_auth=False
    )
    assert spec.cwd == str(tmp_path)
    assert spec.argv[0] == "codex"


@pytest.mark.asyncio
async def test_build_succeeds_when_env_api_key_present(
    tmp_path: Path, monkeypatch,
):
    """An ``OPENAI_API_KEY`` in the inherited env passes the guard and the build
    completes normally (no auth.json required)."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-present")
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())
    assert spec.cwd == str(tmp_path)
    assert spec.argv[0] == "codex"


@pytest.mark.asyncio
async def test_build_falls_back_to_auth_json_when_status_unsupported(
    tmp_path: Path, monkeypatch,
):
    """On an older codex without ``login status`` (clap exit 2), detection is
    indeterminate and falls back to auth.json presence, so a valid file-authed
    host still builds."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        codex_auth.subprocess, "run",
        lambda argv, **_kw: subprocess.CompletedProcess(
            argv, 2, b"", b"error: unrecognized subcommand 'status'",
        ),
    )
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())
    assert spec.cwd == str(tmp_path)


@pytest.mark.asyncio
async def test_build_raises_when_auth_json_stale_and_status_logged_out(
    tmp_path: Path, monkeypatch,
):
    """A present-but-stale ``auth.json`` no longer short-circuits: when ``codex
    login status`` reports signed out, ``build()`` must raise
    ``CodexAuthRequiredError`` instead of launching Codex into interactive
    login — the round-4 review fix."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        codex_auth.subprocess, "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 1, b"", b"Not logged in"),
    )
    with pytest.raises(CodexAuthRequiredError):
        await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())


@pytest.mark.asyncio
async def test_build_succeeds_when_login_status_reports_signed_in(
    tmp_path: Path, monkeypatch,
):
    """No env key and no auth.json, but ``codex login status`` exits 0 — the
    credential lives in the OS keyring the file check can't see. The guard must
    pass and build complete, rather than wrongly demanding an API-key login."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        codex_auth.subprocess, "run",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, b"", b""),
    )
    spec = await CodexLauncher().build(_make_workspace(str(tmp_path)), CodexOptions())
    assert spec.cwd == str(tmp_path)
    assert spec.argv[0] == "codex"


# ---------------------------------------------------------------------------
# list_models (memoized ``codex debug models`` enumeration)
# ---------------------------------------------------------------------------


def _parsed_names(output):
    parsed = codex_launcher._parse_codex_models(output)
    return None if parsed is None else parsed[0]


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ('["gpt-5.5", "gpt-5.4"]', ["gpt-5.5", "gpt-5.4"]),
        ('{"models": ["gpt-5.5"]}', ["gpt-5.5"]),
        (
            '[{"id": "a"}, {"name": "b"}, {"model": "c"}, {"slug": "d"}]',
            ["a", "b", "c", "d"],
        ),
        # ``id`` outranks the other keys when several are present.
        ('[{"name": "display", "id": "canonical"}]', ["canonical"]),
        # Unusable entries are dropped, salvaging whatever parses.
        ('["ok", 42, {"id": "  "}, {}]', ["ok"]),
        ('[" padded "]', ["padded"]),
        # ``visibility: "hide"`` marks internal models (e.g. codex-auto-review);
        # they must never reach the client picker. Absent/other values are kept.
        (
            '[{"slug": "a"}, {"slug": "b", "visibility": "hide"},'
            ' {"slug": "c", "visibility": "list"}]',
            ["a", "c"],
        ),
        # Realistic current-CLI (>= 0.148) catalog shape.
        (
            '{"models": [{"slug": "gpt-5.6-sol", "display_name": "GPT-5.6-Sol",'
            ' "visibility": "list", "priority": 1},'
            ' {"slug": "codex-auto-review", "visibility": "hide"}]}',
            ["gpt-5.6-sol"],
        ),
    ],
)
def test_parse_codex_models_accepts_plausible_shapes(output, expected):
    """``debug models`` has no output-stability contract (openai/codex#8871),
    so the parser must accept every plausible JSON shape."""
    assert _parsed_names(output) == expected


@pytest.mark.parametrize(
    "output",
    [
        "not json at all",
        '"a bare string"',
        "42",
        '{"other": ["gpt-5.5"]}',
        "[]",
        "[42, {}, null]",
        "",
        # Every entry hidden → nothing usable.
        '[{"slug": "x", "visibility": "hide"}]',
    ],
)
def test_parse_codex_models_rejects_unusable_output(output):
    assert codex_launcher._parse_codex_models(output) is None


def test_parse_codex_models_extracts_supported_reasoning_levels():
    """Catalog entries advertising reasoning levels yield per-model details;
    the default level is tolerated both as a bare string and as an
    ``{"effort": ...}`` dict."""
    output = (
        '{"models": ['
        '{"slug": "gpt-5.6-sol", "default_reasoning_level": "low",'
        ' "supported_reasoning_levels": ['
        '{"effort": "low"}, {"effort": "high"}, {"effort": "ultra"}]},'
        '{"slug": "gpt-5.4-mini", "default_reasoning_level": {"effort": "medium"},'
        ' "supported_reasoning_levels": ["low", "medium"]}'
        "]}"
    )
    parsed = codex_launcher._parse_codex_models(output)
    assert parsed is not None
    names, details = parsed
    assert names == ["gpt-5.6-sol", "gpt-5.4-mini"]
    assert details == [
        codex_launcher.CodexModelInfo(
            id="gpt-5.6-sol", efforts=("low", "high", "ultra"), default_effort="low"
        ),
        codex_launcher.CodexModelInfo(
            id="gpt-5.4-mini", efforts=("low", "medium"), default_effort="medium"
        ),
    ]


def test_parse_codex_models_entries_without_levels_yield_no_details():
    """Bare strings, id-only dicts, and malformed level lists still contribute
    model names but no detail entries."""
    output = (
        '["gpt-plain", {"id": "gpt-id-only"},'
        ' {"slug": "gpt-bad-levels", "supported_reasoning_levels": [42, {}]}]'
    )
    parsed = codex_launcher._parse_codex_models(output)
    assert parsed is not None
    names, details = parsed
    assert names == ["gpt-plain", "gpt-id-only", "gpt-bad-levels"]
    assert details == []


def test_run_codex_models_argv_with_and_without_json_flag(monkeypatch):
    """The primary invocation must be flagless (Codex >= 0.148 rejects
    ``--json`` with exit 2 — the bug that froze the picker on the stale
    fallback); ``json_flag=True`` appends the legacy flag."""
    seen = []

    def _fake_run(argv, **_kw):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, b"[]", b"")

    monkeypatch.setattr(codex_launcher.subprocess, "run", _fake_run)
    _REAL_RUN_CODEX_MODELS("codex", json_flag=False)
    _REAL_RUN_CODEX_MODELS("codex", json_flag=True)
    assert seen[0][-2:] == ["debug", "models"]
    assert seen[1][-3:] == ["debug", "models", "--json"]


def test_run_codex_models_puts_the_binary_folder_first_on_path(monkeypatch):
    """The probe gets the PATH a session gets: the Codex folder first, the
    agent's own PATH and environment after it."""
    seen = []

    def _fake_run(argv, **kw):
        seen.append(kw.get("env"))
        return subprocess.CompletedProcess(argv, 0, b"[]", b"")

    monkeypatch.setattr(codex_launcher.subprocess, "run", _fake_run)
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin"]))
    monkeypatch.setenv("MOBAIDE_PROBE_MARKER", "kept")
    binary = os.path.join("/opt", "nvm", "bin", "codex")

    _REAL_RUN_CODEX_MODELS(binary, json_flag=False)

    env = seen[0]
    assert env is not None
    assert env["PATH"].split(os.pathsep) == [
        os.path.join("/opt", "nvm", "bin"), "/usr/bin", "/bin",
    ]
    assert env["MOBAIDE_PROBE_MARKER"] == "kept"
    assert os.environ["PATH"] == os.pathsep.join(["/usr/bin", "/bin"])


def _npm_codex(bin_dir: Path, node_stdout: str) -> Path:
    """An npm-installed Codex: a ``#!/usr/bin/env node`` launcher with a
    ``node`` beside it, as nvm/fnm/mise/asdf lay them out. The fake ``node``
    prints ``node_stdout`` whatever script it is given."""
    bin_dir.mkdir(parents=True)
    node = bin_dir / "node"
    node.write_text(f"#!/bin/sh\ncat <<'EOF'\n{node_stdout}\nEOF\n")
    codex = bin_dir / "codex"
    codex.write_text("#!/usr/bin/env node\n")
    for path in (node, codex):
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return codex


@pytest.mark.skipif(os.name == "nt", reason="POSIX shebang launcher")
@pytest.mark.asyncio
async def test_list_models_runs_an_npm_codex_under_a_service_path(
    tmp_path: Path, monkeypatch,
):
    """A launchd/systemd service PATH has no node-version-manager folder.
    Enumeration must still find the ``node`` beside the Codex launcher, as
    a session does, and serve the real catalog with its reasoning levels,
    not the curated fallback."""
    codex = _npm_codex(
        tmp_path / "nvm" / "versions" / "node" / "v22.0.0" / "bin",
        '{"models": [{"slug": "gpt-real", "default_reasoning_level": "low",'
        ' "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]}]}',
    )
    monkeypatch.setattr(
        codex_launcher, "_resolve_codex_binary", lambda *_a, **_k: str(codex),
    )
    monkeypatch.setattr(codex_launcher, "_run_codex_models", _REAL_RUN_CODEX_MODELS)
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin", "/usr/sbin", "/sbin"]))
    launcher = CodexLauncher()

    models = await launcher.list_models()

    assert models == ["gpt-real"]
    assert launcher.cached_model_details == (
        {"id": "gpt-real", "efforts": ["low", "high"], "default_effort": "low"},
    )


@pytest.mark.asyncio
async def test_list_models_parses_json_and_memoizes(monkeypatch):
    """A successful plain enumeration memoizes the parsed list without ever
    trying the legacy ``--json`` retry, and never re-invokes the runner on a
    warm cache — ``cached_models`` is the non-spawning capability view."""
    flags = []

    def _runner(_binary, json_flag):
        flags.append(json_flag)
        return '["gpt-x", "gpt-y"]'

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()
    assert launcher.cached_models is None

    first = await launcher.list_models()
    second = await launcher.list_models()

    assert first == ["gpt-x", "gpt-y"]
    assert second == ["gpt-x", "gpt-y"]
    assert launcher.cached_models == ("gpt-x", "gpt-y")
    assert flags == [False]


@pytest.mark.asyncio
async def test_cached_model_details_omits_absent_default_effort(monkeypatch):
    """``default_effort`` is omitted — never null — on the wire-ready dicts."""
    def _runner(_binary, _json_flag):
        return '[{"slug": "gpt-x", "supported_reasoning_levels": [{"effort": "low"}]}]'

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()

    await launcher.list_models()

    assert launcher.cached_model_details == ({"id": "gpt-x", "efforts": ["low"]},)


@pytest.mark.asyncio
async def test_list_models_flag_rejection_retries_with_json(monkeypatch):
    """A failed plain run (e.g. an old CLI erroring on the flagless form) is
    retried once with the legacy ``--json`` flag before giving up."""
    flags = []

    def _runner(_binary, json_flag):
        flags.append(json_flag)
        return '["gpt-x"]' if json_flag else None

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()

    assert await launcher.list_models() == ["gpt-x"]
    assert flags == [False, True]
    assert launcher.cached_models == ("gpt-x",)


@pytest.mark.asyncio
async def test_list_models_unparseable_plain_output_retries_with_json(monkeypatch):
    """Pre-0.148 CLIs printed a human-readable table with exit 0 when ``--json``
    was omitted — a parse failure alone must trigger the ``--json`` retry."""
    flags = []

    def _runner(_binary, json_flag):
        flags.append(json_flag)
        return '["gpt-x"]' if json_flag else "MODEL  DESCRIPTION\ngpt-x  ..."

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()

    assert await launcher.list_models() == ["gpt-x"]
    assert flags == [False, True]


@pytest.mark.asyncio
async def test_list_models_failed_run_memoizes_fallback(monkeypatch):
    """When both the plain run and the ``--json`` retry fail (non-zero exit →
    runner returns None) the curated fallback is memoized — unlike Antigravity,
    Codex capabilities must always carry a model list — and the warm cache never
    re-invokes the runner."""
    calls = {"n": 0}

    def _runner(_binary, _json_flag):
        calls["n"] += 1
        return None

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()

    first = await launcher.list_models()
    second = await launcher.list_models()

    assert first == list(codex_launcher._CODEX_FALLBACK_MODELS)
    assert second == first
    assert launcher.cached_models == codex_launcher._CODEX_FALLBACK_MODELS
    assert launcher.cached_model_details is None
    assert calls["n"] == 2


@pytest.fixture
def model_clock(monkeypatch):
    """A hand-advanced ``time.monotonic`` for the model-cache TTL, so staleness
    is driven without sleeping."""
    now = [1000.0]
    fake_time = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(cli_launcher, "time", fake_time)
    monkeypatch.setattr(codex_launcher, "time", fake_time)
    return now


@pytest.mark.asyncio
async def test_list_models_re_enumerates_a_stale_catalog_and_keeps_it_on_failure(
    monkeypatch, model_clock
):
    """The new-session wizard showed a startup snapshot (``gpt-5.6-luna``
    only) after Codex refreshed its catalog: once the TTL lapses the next
    ``list_models`` must pick up the new catalog. A refresh that then fails
    keeps the last parsed catalog and its details rather than degrading to the
    curated fallback."""
    outputs = [
        '[{"slug": "gpt-5.6-luna", "supported_reasoning_levels": ["low"]}]',
        '[{"slug": "gpt-5.6-luna", "supported_reasoning_levels": ["low"]},'
        ' {"slug": "gpt-5.6-sol", "supported_reasoning_levels": ["high"]}]',
    ]
    calls = {"n": 0}

    def _runner(_binary, _json_flag):
        calls["n"] += 1
        return outputs.pop(0) if outputs else None

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()

    assert await launcher.list_models() == ["gpt-5.6-luna"]
    model_clock[0] += cli_launcher.MODEL_CACHE_TTL - 1
    assert launcher.models_stale is False
    assert await launcher.list_models() == ["gpt-5.6-luna"]
    assert calls["n"] == 1

    model_clock[0] += 1
    assert launcher.models_stale is True
    assert await launcher.list_models() == ["gpt-5.6-luna", "gpt-5.6-sol"]
    assert launcher.models_stale is False

    model_clock[0] += cli_launcher.MODEL_CACHE_TTL
    assert await launcher.list_models() == ["gpt-5.6-luna", "gpt-5.6-sol"]
    assert launcher.cached_models == ("gpt-5.6-luna", "gpt-5.6-sol")
    assert launcher.cached_model_details == (
        {"id": "gpt-5.6-luna", "efforts": ["low"]},
        {"id": "gpt-5.6-sol", "efforts": ["high"]},
    )
    assert launcher.models_stale is False


@pytest.mark.asyncio
async def test_list_models_replaces_the_fallback_once_enumeration_succeeds(
    monkeypatch, model_clock
):
    """A startup enumeration failure memoizes the curated fallback, but that
    must not stick for the agent's lifetime: the first successful refresh
    after the TTL replaces it with the real catalog."""
    outputs = [None, None, '["gpt-5.6-sol"]']
    monkeypatch.setattr(
        codex_launcher, "_run_codex_models", lambda _binary, _flag: outputs.pop(0)
    )
    launcher = CodexLauncher()

    assert await launcher.list_models() == list(codex_launcher._CODEX_FALLBACK_MODELS)

    model_clock[0] += cli_launcher.MODEL_CACHE_TTL
    assert await launcher.list_models() == ["gpt-5.6-sol"]
    assert launcher.cached_models == ("gpt-5.6-sol",)


@pytest.mark.asyncio
async def test_list_models_unexpected_error_still_marks_the_attempt(
    monkeypatch, model_clock
):
    """An enumeration that raises something unexpected must still count as an
    attempt: otherwise the launcher reads as stale on the very next version
    probe and every probe restarts the refresh. The last catalog is kept."""
    outputs = ['["gpt-5.6-luna"]']

    def _runner(_binary, _json_flag):
        if outputs:
            return outputs.pop(0)
        raise RuntimeError("codex crashed")

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()
    await launcher.list_models()
    model_clock[0] += cli_launcher.MODEL_CACHE_TTL

    with pytest.raises(RuntimeError):
        await launcher.list_models()

    assert launcher.models_stale is False
    assert launcher.cached_models == ("gpt-5.6-luna",)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [OSError("spawn failed"), subprocess.TimeoutExpired(["codex"], 10)],
    ids=["os-error", "timeout"],
)
async def test_list_models_plain_run_error_retries_with_json(monkeypatch, error):
    """A plain run that raises (spawn failure, timeout) falls through to the
    ``--json`` retry instead of skipping straight to the fallback."""
    flags = []

    def _runner(_binary, json_flag):
        flags.append(json_flag)
        if not json_flag:
            raise error
        return '["gpt-x"]'

    monkeypatch.setattr(codex_launcher, "_run_codex_models", _runner)
    launcher = CodexLauncher()

    assert await launcher.list_models() == ["gpt-x"]
    assert flags == [False, True]


@pytest.mark.asyncio
async def test_list_models_missing_binary_serves_fallback_without_running(monkeypatch):
    def _raise(*_a, **_kw):
        raise CodexBinaryNotFoundError(searched_paths=["PATH:codex"])

    def _boom(*_a):
        raise AssertionError("runner must not be invoked when the binary is missing")

    monkeypatch.setattr(codex_launcher, "_resolve_codex_binary", _raise)
    monkeypatch.setattr(codex_launcher, "_run_codex_models", _boom)
    launcher = CodexLauncher()

    assert await launcher.list_models() == list(codex_launcher._CODEX_FALLBACK_MODELS)
    assert launcher.cached_models == codex_launcher._CODEX_FALLBACK_MODELS
    assert launcher.cached_model_details is None
