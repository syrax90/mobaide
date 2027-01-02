from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from mobaide.core.models import SessionConfig
from mobaide.core.pty_backend import FakePtyBackend
from mobaide.agent.app import create_app
from mobaide.agent.config import AgentConfig
from mobaide.relay.config import RelayConfig
from mobaide.secure_channel.state import load_secure_channel_state
from mobaide.secure_channel.store import SecureSettings

IS_WINDOWS = sys.platform == "win32"

skip_if_not_windows = pytest.mark.skipif(not IS_WINDOWS, reason="Windows only")
skip_if_not_linux = pytest.mark.skipif(IS_WINDOWS, reason="Linux/macOS only")

# Modules whose async tests also run on uvloop, the loop the agent runs on in
# production: the PTY readiness path depends on how the loop watches fds.
_UVLOOP_TOO_MODULES = frozenset({"test_pty_io.py"})


def pytest_asyncio_loop_factories(
    config: pytest.Config, item: pytest.Item,
) -> dict[str, Callable[[], asyncio.AbstractEventLoop]]:
    """The event loops each async test runs on, one run per loop.

    pytest-asyncio asks for every async test and needs a non-empty mapping
    each time. Every other module keeps the one stock asyncio loop, so its
    test ids and count do not change.
    """
    factories: dict[str, Callable[[], asyncio.AbstractEventLoop]] = {
        "asyncio": asyncio.new_event_loop,
    }
    if item.path.name in _UVLOOP_TOO_MODULES and not IS_WINDOWS:
        try:
            import uvloop
        except ImportError:
            pass
        else:
            factories["uvloop"] = uvloop.new_event_loop
    return factories


@pytest.fixture(autouse=True)
def _cheap_bcrypt(monkeypatch):
    """Hash with the minimum bcrypt cost: the default costs ~1 s per ``add_user``."""
    import bcrypt

    real_gensalt = bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda rounds=4, prefix=b"2b": real_gensalt(rounds, prefix))


@pytest.fixture(autouse=True)
def _no_github_enterprise_probe(monkeypatch):
    """No test reaches a real host: a remote without "github" in its name is
    not GitHub unless a test says otherwise."""
    from mobaide.github import setup

    async def answers_as_github(host: str) -> bool:
        return False

    monkeypatch.setattr(setup, "answers_as_github", answers_as_github)


@pytest.fixture(autouse=True)
def _no_node_version_manager_env(monkeypatch):
    """The npm fallback lookup follows ``Path.home()``, not the developer's
    own Volta, fnm, mise or asdf folders."""
    for name in ("VOLTA_HOME", "FNM_DIR", "MISE_DATA_DIR", "ASDF_DATA_DIR", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_login_shell(monkeypatch):
    """No test runs the developer's shell profile or gets its PATH.
    ``test_host_path.py`` puts the real reader back."""
    from mobaide.core import host_path

    monkeypatch.setattr(host_path, "_login_path", [])
    monkeypatch.setattr(host_path, "_login_path_due", 0.0)
    monkeypatch.setattr(host_path, "_login_read", None)
    monkeypatch.setattr(host_path, "_read_login_shell_path", lambda: None)


@pytest.fixture(autouse=True)
def _pin_claude_binary(monkeypatch):
    """Pin the resolver to the literal string ``"claude"`` for every test.

    Existing assertions in ``test_claude_launcher.py`` (and any future test
    that does not opt out) compare ``spec.argv[0] == "claude"``. The
    production resolver returns an absolute path; without this pin those
    tests would break on the developer's host depending on where ``claude``
    happens to be installed.

    Tests that need to exercise the real resolver (``test_claude_resolver.py``)
    capture the original function reference at module-import time, before
    this fixture has a chance to swap it.
    """
    from mobaide.core import claude_launcher

    monkeypatch.setattr(
        claude_launcher, "_resolve_claude_binary", lambda *_a, **_kw: "claude"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_codex_binary(monkeypatch):
    """Pin the Codex resolver to the literal string ``"codex"`` for every test.

    Parallel of :func:`_pin_claude_binary`: codex launcher tests assert
    ``spec.argv[0] == "codex"`` and REST/relay tests must not hit the real host
    resolver. Tests exercising the missing-binary path re-patch
    ``codex_launcher._resolve_codex_binary`` to raise inside the test body, which
    overrides this fixture.
    """
    from mobaide.core import codex_launcher

    monkeypatch.setattr(
        codex_launcher, "_resolve_codex_binary", lambda *_a, **_kw: "codex"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_antigravity_binary(monkeypatch):
    """Pin the Antigravity resolver to the literal string ``"agy"`` for every test.

    Parallel of :func:`_pin_codex_binary`: antigravity launcher tests assert
    ``spec.argv[0] == "agy"`` and REST/relay/capability tests must not hit the
    real host resolver. Tests exercising the missing-binary path re-patch
    ``antigravity_launcher._resolve_agy_binary`` to raise inside the test body,
    which overrides this fixture.
    """
    from mobaide.core import antigravity_launcher

    monkeypatch.setattr(
        antigravity_launcher, "_resolve_agy_binary", lambda *_a, **_kw: "agy"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_opencode_binary(monkeypatch):
    """Pin the OpenCode resolver to the literal string ``"opencode"`` for every test.

    Parallel of :func:`_pin_antigravity_binary`: opencode launcher tests assert
    ``spec.argv[0] == "opencode"`` and REST/relay/capability tests must not hit
    the real host resolver, which finds the CLI on some dev hosts and never on
    CI. Tests exercising the missing-binary path re-patch
    ``opencode_launcher._resolve_opencode_binary`` to raise inside the test
    body, which overrides this fixture.
    """
    from mobaide.core import opencode_launcher

    monkeypatch.setattr(
        opencode_launcher, "_resolve_opencode_binary", lambda *_a, **_kw: "opencode"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_copilot_binary(monkeypatch):
    """Pin the Copilot resolver to the literal string ``"copilot"`` for every test.

    Parallel of :func:`_pin_antigravity_binary`: a host with or without the
    GitHub Copilot CLI must give the same launch argv and the same
    ``capabilities.cli.copilot``. Tests of the missing-binary path re-patch
    ``copilot_launcher._resolve_copilot_binary`` to raise inside the test body.
    """
    from mobaide.core import copilot_launcher

    monkeypatch.setattr(
        copilot_launcher, "_resolve_copilot_binary", lambda *_a, **_kw: "copilot"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_cursor_binary(monkeypatch):
    """Pin the Cursor resolver to the literal string ``"cursor-agent"`` for every test.

    Parallel of :func:`_pin_copilot_binary`: a host with or without the Cursor
    CLI must give the same launch argv and the same ``capabilities.cli.cursor``,
    and no test may start the real CLI. Tests of the missing-binary path
    re-patch ``cursor_launcher._resolve_cursor_binary`` to raise inside the
    test body.
    """
    from mobaide.core import cursor_launcher

    monkeypatch.setattr(
        cursor_launcher, "_resolve_cursor_binary", lambda *_a, **_kw: "cursor-agent"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_junie_binary(monkeypatch):
    """Pin the Junie resolver to the literal string ``"junie"`` for every test.

    A host with or without the CLI must give the same argv and
    ``capabilities.cli.junie``. Missing-binary tests re-patch
    ``junie_launcher._resolve_junie_binary`` to raise.
    """
    from mobaide.core import junie_launcher

    monkeypatch.setattr(
        junie_launcher, "_resolve_junie_binary", lambda *_a, **_kw: "junie"
    )
    yield


@pytest.fixture(autouse=True)
def _pin_pi_binary(monkeypatch):
    """Pin the Pi resolver to the literal string ``"pi"`` for every test.

    Parallel of :func:`_pin_copilot_binary`: a host with or without Pi must
    give the same launch argv and the same ``capabilities.cli.pi``. Tests of
    the missing-binary path re-patch ``pi_launcher._resolve_pi_binary`` to
    raise inside the test body.
    """
    from mobaide.core import pi_launcher

    monkeypatch.setattr(pi_launcher, "_resolve_pi_binary", lambda *_a, **_kw: "pi")
    yield


@pytest.fixture(autouse=True)
def _pin_saved_windows_path(monkeypatch):
    """Pin the saved (registry) PATH to empty for every test.

    On a Windows host a PATH miss re-reads the registry PATH and appends its
    folders, so a test that empties PATH to model a missing CLI would find the
    host's real install. Tests of the re-read re-patch
    ``host_path._saved_windows_path`` in their test body.
    """
    from mobaide.core import host_path

    monkeypatch.setattr(host_path, "_saved_windows_path", lambda: [])
    yield


@pytest.fixture(autouse=True)
def _pin_model_enumeration(monkeypatch):
    """Pin the model-enumeration subprocess seams to canned failures.

    ``list_models()``'s module-level runners exec the real CLI, and the binary
    pins above resolve to bare names that DO exist on some dev hosts (e.g. a
    real ``agy`` on PATH) — so any test that triggers enumeration (the
    lifespan warm task, or a direct ``list_models()`` call) must never reach
    the real subprocess. Note the capability dicts' bare ``{"available":
    bool}`` shape is guaranteed separately: the httpx ``ASGITransport``
    fixtures never run the app lifespan, so the warm task doesn't fire and
    caches stay empty. Tests exercising enumeration re-patch these seams in
    their test body.
    """
    from mobaide.core import antigravity_launcher, codex_launcher

    monkeypatch.setattr(
        antigravity_launcher, "_run_agy_models", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        codex_launcher, "_run_codex_models", lambda *_a, **_kw: None
    )
    yield


@pytest.fixture(autouse=True)
def _pin_state_prefix(monkeypatch, tmp_path_factory):
    """Pin the state folder of the app and of the voice service to a fresh temp
    dir for every test.

    ``create_app``, and a ``VoiceService`` built without ``voice_dir``, would
    otherwise read and write the files of the agent that is installed on the
    developer's computer.
    """
    from mobaide.agent import app as agent_app
    from mobaide.voice import service as voice_service

    prefix = tmp_path_factory.mktemp("state")
    for module in (agent_app, voice_service):
        monkeypatch.setattr(module, "state_prefix", lambda *_a, **_kw: prefix)
    yield

@pytest.fixture(autouse=True)
def _pin_secure_channel_state(monkeypatch, tmp_path_factory):
    """No test makes or reads the developer's real secure channel files.

    ``create_app`` loads the agent key from the real state prefix and makes
    one there when none exists. Each app of a test gets its own temp folder
    instead. Tests of the store pass their own folder.
    """
    from mobaide.agent import app as agent_app

    monkeypatch.setattr(
        agent_app, "load_secure_channel_state",
        lambda *_a, **_kw: load_secure_channel_state(
            tmp_path_factory.mktemp("secure-state")
        ),
    )
    yield


@pytest.fixture(autouse=True)
def _no_real_chat_records(monkeypatch):
    """No test reopens the developer's own chats, or takes their file.

    A lifespan with a production config would otherwise lock and read
    ``<real state prefix>/chat_sessions``. A test that wants the records sets
    ``MOBAIDE_AGENT_PREFIX`` to its own folder.
    """
    from mobaide.agent import app as agent_app

    monkeypatch.setattr(
        agent_app, "state_outlives_process",
        lambda *_a, **_kw: bool(os.environ.get("MOBAIDE_AGENT_PREFIX")),
    )
    yield


@pytest.fixture(autouse=True)
def _antigravity_data_in_tmp(monkeypatch, tmp_path_factory):
    """No test reads or cleans the developer's own ``~/.gemini/antigravity-cli``.

    The app's Antigravity spec probes presence markers there, and the start of
    a production config removes old card folders from it.
    """
    from mobaide.acp import agents

    monkeypatch.setattr(
        agents, "default_app_data_dir", lambda: tmp_path_factory.mktemp("agy-data")
    )
    yield


@pytest.fixture(autouse=True)
def _no_real_sleep_lock(monkeypatch):
    """No test takes a real OS sleep lock.

    ``create_app`` builds its ``AgentSettingsService`` on the real state
    prefix, and a lifespan's ``start()`` re-applies a stored
    ``keep_awake: true`` — on a developer machine that would be the real
    agent's choice. Without a backend the service can only answer
    "unsupported". Tests of keep-awake inject a fake backend.
    """
    from mobaide.agent.settings import service as agent_settings_service

    monkeypatch.setattr(
        agent_settings_service, "detect_backend",
        lambda: (None, "Tests never take a real sleep lock."),
    )
    yield

TEST_JWT_SECRET = "test-secret-key-for-jwt-signing-do-not-use-in-prod"
TEST_USERNAME = "testuser"
TEST_PASSWORD = "testpass123"


def default_shell() -> list[str]:
    """Return the default shell command for the current platform."""
    if IS_WINDOWS:
        return ["cmd.exe"]
    return ["/bin/bash"]


def drain_text_preamble(ws) -> None:
    """Consume the ``server_info`` text frame that ``/ws/session/<id>``
    sends before any binary handshake frame.

    ``WebSocketTestSession.receive_bytes()`` does NOT skip text envelopes —
    it raises ``KeyError: 'bytes'`` if the next queued message is text. The
    binary-protocol tests in this package therefore need to drain the
    leading text frame first.

    Falls back to pushing the bytes through to the next ``receive_bytes()``
    call if the server somehow sent a binary frame first (would be a
    server-contract regression, but the helper stays robust).
    """
    first = ws.receive()
    if first.get("text") is not None:
        return
    deferred = first.get("bytes")
    if deferred is None:
        pytest.fail(f"Unexpected frame in preamble: {first!r}")
    original_receive_bytes = ws.receive_bytes
    pending = {"bytes": deferred}

    def _receive_bytes_with_pending() -> bytes:
        b = pending.pop("bytes", None)
        if b is not None:
            return b
        return original_receive_bytes()

    ws.receive_bytes = _receive_bytes_with_pending  # type: ignore[assignment]


def make_release(prefix: Path, version: str, *, complete: bool = True) -> Path:
    """Create a fake ``<prefix>/releases/<version>/`` with a venv interpreter.

    Shared by the launcher rollback and prune tests, which build the same
    on-disk release layout ``_resolve_python`` probes (``Scripts`` on Windows,
    ``bin`` elsewhere). When ``complete`` (the default), also drop the
    ``.installed`` sentinel so the release reads as fully installed
    (``_is_release_complete``); pass ``complete=False`` to simulate a release
    swapped into place but not yet finalized (no sentinel, no console script),
    which selectors must skip.
    """
    release = prefix / "releases" / version
    if IS_WINDOWS:
        bin_dir = release / "venv" / "Scripts"
        python = bin_dir / "python.exe"
    else:
        bin_dir = release / "venv" / "bin"
        python = bin_dir / "python"
    bin_dir.mkdir(parents=True, exist_ok=True)
    python.write_text("#!/bin/sh\nexec /bin/true\n", encoding="utf-8")
    if complete:
        (release / ".installed").write_text(version + "\n", encoding="utf-8")
    return release


def release_names(prefix: Path) -> set[str]:
    """Return the directory names under ``<prefix>/releases/``."""
    return {p.name for p in (prefix / "releases").iterdir()}


@pytest.fixture
def session_config() -> SessionConfig:
    return SessionConfig(
        session_id="test-session",
        command=default_shell(),
        rows=24,
        cols=80,
        scrollback_size=100,
    )


@pytest.fixture
def fake_pty_backend() -> FakePtyBackend:
    """A fresh in-process echo PTY backend for direct ``TerminalSession``
    injection (no real shell)."""
    return FakePtyBackend()


@pytest.fixture
def short_lived_config() -> SessionConfig:
    """Config that spawns a process which exits immediately."""
    if IS_WINDOWS:
        cmd = ["cmd.exe", "/c", "echo hello"]
    else:
        cmd = ["/bin/bash", "-c", "echo hello"]
    return SessionConfig(
        session_id="short-lived",
        command=cmd,
        rows=24,
        cols=80,
        scrollback_size=100,
    )


# ---------- Agent / API fixtures ----------


@pytest.fixture
def agent_config(tmp_path) -> AgentConfig:
    """Create a test AgentConfig with temp user/workspaces stores and a temp
    voice dir, so no test reads or writes the real ``<prefix>/voice``."""
    return AgentConfig(
        jwt_secret_key=TEST_JWT_SECRET,
        user_store_path=str(tmp_path / "users.json"),
        projects_store_path=str(tmp_path / "projects.json"),
        voice_dir=str(tmp_path / "voice"),
        max_sessions=4,
        log_level="DEBUG",
    )


@pytest.fixture
def test_mode_agent_config(tmp_path) -> AgentConfig:
    """A ``MOBAIDE_ENV=test`` AgentConfig with temp stores.

    Selects the fake PTY backend (``config.is_test_mode``). Temp-path isolation
    via ``state_prefix()`` additionally requires the ``MOBAIDE_ENV`` env var (see
    ``install_paths.is_test_mode``); this fixture passes explicit store paths, so
    a test that wants the auto-temp-dir behaviour must also
    ``monkeypatch.setenv("MOBAIDE_ENV", "test")``.
    """
    return AgentConfig(
        jwt_secret_key=TEST_JWT_SECRET,
        env="test",
        user_store_path=str(tmp_path / "users.json"),
        projects_store_path=str(tmp_path / "projects.json"),
        voice_dir=str(tmp_path / "voice"),
        max_sessions=4,
        log_level="DEBUG",
    )


@pytest.fixture
async def app(agent_config):
    """Create a FastAPI app instance for testing, with cleanup."""
    application = create_app(config=agent_config)
    # Seed a test user
    application.state.user_store.add_user(TEST_USERNAME, TEST_PASSWORD)
    yield application
    # Cleanup: stop all fanouts and shutdown session manager
    for fanout in list(application.state.fanouts.values()):
        fanout.stop()
    try:
        await asyncio.wait_for(
            application.state.session_manager.shutdown(),
            timeout=10.0,
        )
    except asyncio.TimeoutError:
        # Force-kill any remaining PTY processes
        import signal
        for session in list(application.state.session_manager._sessions.values()):
            try:
                pid = session.pid
                if pid:
                    os.kill(pid, signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass


@pytest.fixture
async def client(app):
    """Async HTTP client for REST endpoint testing."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
async def auth_headers(client) -> dict[str, str]:
    """Authenticate and return Authorization headers."""
    resp = await client.post(
        "/api/auth/token",
        json={"username": TEST_USERNAME, "password": TEST_PASSWORD},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def access_token(app) -> str:
    """Return a valid access token string for WebSocket testing."""
    return app.state.jwt_service.create_access_token(TEST_USERNAME)


# ---------- RelayClient mock collaborators ----------
#
# Shared across ``test_relay_client.py`` and
# ``test_relay_client_autoscan.py``. Each test file composes its own
# ``client`` / ``relay_client`` fixture on top of these to avoid colliding
# with this conftest's existing async HTTP ``client`` fixture.


@pytest.fixture
def relay_config() -> RelayConfig:
    # reconnect_base_delay / reconnect_max_delay use validation_alias so
    # direct construction requires the alias names (RELAY_RECONNECT_BASE /
    # RELAY_RECONNECT_MAX), not the Python field names.
    return RelayConfig(
        server_url="wss://relay.test.io",
        agent_id="agent-42",
        agent_token="tok-secret",
        heartbeat_interval=15,
        RELAY_RECONNECT_BASE=0.01,
        RELAY_RECONNECT_MAX=0.05,
    )


@pytest.fixture
def compatible_settings(tmp_path_factory) -> SecureSettings:
    """The settings of a computer that is in compatible mode. Only there does
    a relay client serve plaintext requests of the relay."""
    settings = SecureSettings(tmp_path_factory.mktemp("compatible"))
    settings.set_strict_mode(False)
    return settings


@pytest.fixture
def compatible_mode(tmp_path) -> None:
    """``mobaide-agent mode compatible`` in the prefix ``tmp_path``, before a
    later fixture of the test starts the agent there."""
    load_secure_channel_state(tmp_path).settings.set_strict_mode(False)


@pytest.fixture
def mock_session_manager():
    mgr = AsyncMock()
    mgr.list_sessions.return_value = []
    mgr.get_session.return_value = None
    return mgr


@pytest.fixture
def mock_event_bus():
    bus = MagicMock()
    q = asyncio.Queue()
    bus.subscribe.return_value = q
    bus.unsubscribe = MagicMock()
    return bus


@pytest.fixture
def mock_broadcaster():
    bc = MagicMock()
    q = asyncio.Queue()
    bc.subscribe.return_value = q
    bc.unsubscribe = MagicMock()
    return bc


@pytest.fixture
def mock_app_state():
    """Default ``app_state`` carrying an ``autoscan_manager`` stub.

    Unifies the two prior variants: ``test_relay_client.py`` used a bare
    ``state.fanouts = {}`` and ``test_relay_client_autoscan.py`` also wired
    in ``state.autoscan_manager``. The richer shape is backward-compatible
    for the pre-existing tests since they never read ``autoscan_manager``.
    """
    state = MagicMock()
    state.fanouts = {}
    state.autoscan_manager = MagicMock(name="autoscan_manager")
    return state
