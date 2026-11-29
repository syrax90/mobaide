"""Tests for how the agent app wires terminal sessions that outlive it
(``PERSIST_TERMINAL_SESSIONS``): what ``create_app`` builds, what the
lifespan does at start, and ``mobaide-agent sessions stop-all``.

The setting is off by default, and with it off nothing here may change. With
it on, the sessions an earlier agent process left must be listed before the
relay can ask for them: a client that asks first is told they are gone.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mobaide import __main__ as _main
from mobaide.agent import app as agent_app
from mobaide.agent._env_writer import env_path_for_prefix
from mobaide.agent.app import create_app
from mobaide.agent.config import AgentConfig
from mobaide.agent.pairing_ws import PairingClaim
from mobaide.core import held_pty, hook_settings
from mobaide.core.held_pty import holder_namespace, holder_socket_dir
from mobaide.core.models import SessionConfig, SessionKind
from mobaide.core.session import TerminalSession
from mobaide.relay.config import RelayConfig

from .conftest import TEST_JWT_SECRET, skip_if_not_linux
from .held_pty_support import (
    SLEEPER,
    detached_holder,
    holder_hello,
    make_runtime,
    pid_alive,
    wait_until,
)
from .test_device_code_cli import _seed_pending_device_code, _seed_trust_key

pytestmark = [skip_if_not_linux, pytest.mark.timeout(60)]

_PORT = 8765


@pytest.fixture
def agent_home(holder_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The state folder of the agent under test, which is no systemd service.

    The suite keeps every app away from a real agent's holders
    (``conftest._no_real_pty_holders``); here the folder is the test's own, so
    the real clean-up runs.
    """
    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(holder_home))
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(agent_app, "end_leftover_holders", held_pty.end_leftover_holders)
    monkeypatch.setattr(agent_app, "persistent_hooks_dir", hook_settings.persistent_hooks_dir)
    return holder_home


def _config(tmp_path: Path, **overrides: object) -> AgentConfig:
    return AgentConfig(
        jwt_secret_key=TEST_JWT_SECRET,
        env="test",
        port=_PORT,
        user_store_path=str(tmp_path / "users.json"),
        projects_store_path=str(tmp_path / "projects.json"),
        voice_dir=str(tmp_path / "voice"),
        max_sessions=4,
        **overrides,  # type: ignore[arg-type]
    )


def _kept(tmp_path: Path, **overrides: object) -> AgentConfig:
    """A config that keeps terminal sessions, with real holders in test mode."""
    return _config(
        tmp_path, persist_terminal_sessions=True, test_pty_holder=True, **overrides,
    )


def _sleeper(session_id: str) -> SessionConfig:
    return SessionConfig(
        session_id=session_id,
        command=SLEEPER,
        kind=SessionKind.SHELL,
        startup_stall_seconds=0,
    )


async def _leave_a_session_running(config: AgentConfig, session_id: str) -> int:
    """Run one agent process's worth of app: start a session, shut down.
    Returns the pid of the session's CLI."""
    app = create_app(config=config)
    session = await app.state.session_manager.create_session(_sleeper(session_id))
    assert isinstance(session, TerminalSession) and session.is_held
    pid = session.pid
    assert pid is not None
    await app.state.session_manager.shutdown()
    return pid


class TestCreateApp:
    @pytest.mark.parametrize(
        "overrides",
        [{}, {"persist_terminal_sessions": True}],
        ids=["setting_off", "test_mode_without_opt_in"],
    )
    async def test_sessions_stay_in_the_agent_process(
        self, agent_home: Path, tmp_path: Path, overrides: dict[str, object],
    ) -> None:
        app = create_app(config=_config(tmp_path, **overrides))
        try:
            session = await app.state.session_manager.create_session(_sleeper("s1"))

            assert app.state.held_sessions is None
            assert app.state.hooks_dir is None
            assert session.is_held is False
            assert not (agent_home / "run").exists()
        finally:
            await app.state.session_manager.shutdown()

    def test_with_the_setting_on_holders_and_hook_files_live_under_the_state_folder(
        self, agent_home: Path, tmp_path: Path,
    ) -> None:
        app = create_app(config=_kept(tmp_path))

        held = app.state.held_sessions
        assert held is not None
        assert held.runtime.namespace == holder_namespace(agent_home, _PORT)
        assert held.runtime.socket_dir.is_relative_to(agent_home / "run")
        # A kept session's hooks still send this process's token after the
        # next process took the session over.
        assert held.hook_token == app.state.hook_token
        assert held.hooks_dir == app.state.hooks_dir == agent_home / "run" / f"hooks-{_PORT}"


class TestLifespanStart:
    def test_kept_sessions_are_listed_before_the_relay_starts(
        self,
        agent_home: Path,
        tmp_path: Path,
        relay_config: RelayConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = _kept(tmp_path, relay_config=relay_config)
        pid = asyncio.run(_leave_a_session_running(config, "s1"))
        hooks_dir = hook_settings.persistent_hooks_dir(agent_home, _PORT)
        kept_file = hook_settings.write_session_hooks("s1", _PORT, "tok", hooks_dir=hooks_dir)
        orphan_file = hook_settings.write_session_hooks("gone", _PORT, "tok", hooks_dir=hooks_dir)
        listed_at_relay_start: list[list[str]] = []

        async def relay_start(app, _relay_cfg) -> None:
            listed_at_relay_start.append(
                [info.session_id for info in app.state.session_manager.list_sessions()]
            )

        monkeypatch.setattr(agent_app, "_start_relay_in_process", relay_start)

        with TestClient(create_app(config=config)):
            pass

        assert listed_at_relay_start == [["s1"]]
        # The CLI still reads its hook file; the file of a session that is
        # gone is swept as before.
        assert kept_file.exists()
        assert not orphan_file.exists()
        # The agent stopped again: the session goes on.
        assert pid_alive(pid)

    def test_with_the_setting_turned_off_the_sessions_left_are_ended(
        self, agent_home: Path, tmp_path: Path,
    ) -> None:
        pid = asyncio.run(_leave_a_session_running(_kept(tmp_path), "s1"))
        hooks_dir = hook_settings.persistent_hooks_dir(agent_home, _PORT)
        hook_file = hook_settings.write_session_hooks("s1", _PORT, "tok", hooks_dir=hooks_dir)

        # Nothing would show or stop them any more.
        with TestClient(create_app(config=_config(tmp_path))) as client:
            assert client.app.state.session_manager.list_sessions() == []

        wait_until(lambda: not pid_alive(pid))
        assert not hook_file.exists()

    def test_an_agent_started_beside_the_one_that_runs_leaves_its_sessions_alone(
        self, agent_home: Path, tmp_path: Path,
    ) -> None:
        config = _kept(tmp_path)
        pid = asyncio.run(_leave_a_session_running(config, "s1"))
        hooks_dir = hook_settings.persistent_hooks_dir(agent_home, _PORT)
        hook_file = hook_settings.write_session_hooks("s1", _PORT, "tok", hooks_dir=hooks_dir)
        # An agent that runs holds its holder folder.
        running_agent = held_pty.claim_holder_dir(
            holder_socket_dir(agent_home, holder_namespace(agent_home, _PORT))
        )
        assert running_agent is not None

        try:
            # A second process, started by mistake, runs its start-up before
            # it fails to take the port.
            with TestClient(create_app(config=config)) as client:
                assert client.app.state.session_manager.list_sessions() == []
        finally:
            os.close(running_agent)

        # The first agent's session is as it was, and its CLI still finds
        # the hook file.
        assert holder_hello(
            holder_socket_dir(agent_home, holder_namespace(agent_home, _PORT)) / "s1.sock"
        )["exit_status"] is None
        assert pid_alive(pid)
        assert hook_file.exists()

    @pytest.fixture
    def not_paired(self, monkeypatch: pytest.MonkeyPatch) -> RelayConfig:
        """The relay settings of an agent whose pairing is gone, and which
        waits for the next one."""

        async def waits_for_a_claim(**_kwargs: object) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(
            "mobaide.agent.pairing_monitor.run_pairing_monitor", waits_for_a_claim,
        )
        monkeypatch.setattr("mobaide.agent.pairing_monitor.default_layout", lambda: None)
        return RelayConfig(server_url="wss://relay.test.io", agent_id="", agent_token="")

    def test_an_agent_that_waits_for_pairing_takes_no_kept_session_over(
        self, agent_home: Path, tmp_path: Path, not_paired: RelayConfig,
    ) -> None:
        pid = asyncio.run(_leave_a_session_running(_kept(tmp_path), "s1"))
        hooks_dir = hook_settings.persistent_hooks_dir(agent_home, _PORT)
        hook_file = hook_settings.write_session_hooks("s1", _PORT, "tok", hooks_dir=hooks_dir)

        # Whoever pairs the host next may be another account, and must get
        # neither the sessions nor their output.
        with TestClient(create_app(config=_kept(tmp_path, relay_config=not_paired))) as client:
            assert client.app.state.session_manager.list_sessions() == []
            assert not pid_alive(pid)

        socket_dir = holder_socket_dir(agent_home, holder_namespace(agent_home, _PORT))
        assert list(socket_dir.iterdir()) == []
        assert not hook_file.exists()

    def test_a_source_run_that_waits_for_pairing_leaves_what_an_installed_agent_keeps(
        self, agent_home: Path, tmp_path: Path, not_paired: RelayConfig,
    ) -> None:
        # The two share the holder folder on macOS. The installed agent is
        # still paired: its sessions are not the source run's to end.
        installed = make_runtime(
            agent_home, namespace=holder_namespace(agent_home, _PORT), release="0.9.0",
        )
        pid = detached_holder(installed, "s1")
        hooks_dir = hook_settings.persistent_hooks_dir(agent_home, _PORT)
        hook_file = hook_settings.write_session_hooks("s1", _PORT, "tok", hooks_dir=hooks_dir)

        with TestClient(create_app(config=_kept(tmp_path, relay_config=not_paired))) as client:
            assert client.app.state.session_manager.list_sessions() == []

        assert holder_hello(installed.socket_path("s1"))["exit_status"] is None
        assert pid_alive(pid)
        assert hook_file.exists()

    def test_with_the_setting_off_a_source_run_leaves_what_an_installed_agent_keeps(
        self, agent_home: Path, tmp_path: Path,
    ) -> None:
        installed = make_runtime(
            agent_home, namespace=holder_namespace(agent_home, _PORT), release="0.9.0",
        )
        pid = detached_holder(installed, "s1")
        hooks_dir = hook_settings.persistent_hooks_dir(agent_home, _PORT)
        hook_file = hook_settings.write_session_hooks("s1", _PORT, "tok", hooks_dir=hooks_dir)
        orphan_file = hook_settings.write_session_hooks("gone", _PORT, "tok", hooks_dir=hooks_dir)

        with TestClient(create_app(config=_config(tmp_path))):
            pass

        assert holder_hello(installed.socket_path("s1"))["exit_status"] is None
        assert pid_alive(pid)
        # The hook file stays for as long as the holder is there.
        assert hook_file.exists()
        assert not orphan_file.exists()


def _holders_of_this_agent_and_another(agent_home: Path) -> dict[str, int]:
    """Kept sessions of the agent on ``_PORT``, one that a source run started
    ("mine") and one that an installed release started ("installed"), and one
    of an agent on another port ("other"), all agents stopped. Returns the
    pids of the CLIs."""
    return {
        name: detached_holder(
            make_runtime(
                agent_home, namespace=holder_namespace(agent_home, port), release=release,
            ),
            session_id,
        )
        for name, port, release, session_id in (
            ("mine", _PORT, None, "s1"),
            ("installed", _PORT, "0.9.0", "s2"),
            ("other", _PORT + 1, None, "s1"),
        )
    }


def _ended_for_this_agent_only(pids: dict[str, int]) -> None:
    """A command that ends the kept sessions ends them whichever kind of
    agent started them, a source run or an installed release: the host goes
    to another account as a whole."""
    wait_until(lambda: not pid_alive(pids["mine"]) and not pid_alive(pids["installed"]))
    assert pid_alive(pids["other"])


class TestStopAllCommand:
    def test_it_ends_the_sessions_of_this_agent_only(
        self, agent_home: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PORT", str(_PORT))
        monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)
        monkeypatch.setattr(agent_app, "_resolve_env_file", lambda: None)
        pids = _holders_of_this_agent_and_another(agent_home)

        with pytest.raises(SystemExit) as excinfo:
            _main.main(argv=["sessions", "stop-all"])

        assert excinfo.value.code == 0
        _ended_for_this_agent_only(pids)


def _write_env(prefix: Path, **values: str) -> None:
    """The ``.env`` of an agent installed at ``prefix``, paired before."""
    settings = {
        "JWT_SECRET_KEY": TEST_JWT_SECRET,
        "PORT": str(_PORT),
        "RELAY_SERVER_URL": "wss://relay.test",
        "RELAY_AGENT_ID": "agent-of-the-first-account",
        "RELAY_AGENT_TOKEN": "token-of-the-first-account",
        **values,
    }
    env_file = env_path_for_prefix(prefix)
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(
        "".join(f"{key}={value}\n" for key, value in settings.items()), encoding="utf-8",
    )


class _ConfirmedPairing:
    """Stands for the relay's pairing socket: the holder of another account
    confirmed the code."""

    async def wait_for_claim(self, **_kwargs: object) -> PairingClaim:
        return PairingClaim(
            agent_id="agent-of-the-second-account",
            agent_token="token-of-the-second-account",
            relay_url="https://relay.test",
            agent_friendly_name="host",
            issued_at="2026-11-29T10:00:00+00:00",
        )


class TestHostGoesToAnotherAccount:
    """The kept sessions of the pairing before, and their recorded output,
    must not go to the next account with the host."""

    @pytest.fixture(autouse=True)
    def _paired_before(self, agent_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("PORT", "RELAY_SERVER_URL", "RELAY_AGENT_ID", "RELAY_AGENT_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        _write_env(agent_home)

    def test_re_pair_ends_the_kept_sessions_of_this_agent(self, agent_home: Path) -> None:
        pids = _holders_of_this_agent_and_another(agent_home)

        with pytest.raises(SystemExit) as excinfo:
            _main.main(argv=["re-pair", "--prefix", str(agent_home), "--no-restart"])

        assert excinfo.value.code == 0
        _ended_for_this_agent_only(pids)

    def test_pair_with_a_code_ends_the_kept_sessions_of_the_pairing_before(
        self, agent_home: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _seed_trust_key(agent_home)
        _seed_pending_device_code(agent_home, confirmed=True)

        async def no_manifest_fetch(*_args: object, **_kwargs: object) -> bool:
            return False

        monkeypatch.setattr(
            "mobaide.agent.update_check.refresh_manifest_trust", no_manifest_fetch,
        )
        monkeypatch.setattr(
            "mobaide.agent.pairing_monitor.accept_device_code", lambda *_a, **_kw: None,
        )
        monkeypatch.setattr("mobaide.agent.pairing_ws.PairingWsClient", _ConfirmedPairing)
        pids = _holders_of_this_agent_and_another(agent_home)

        with pytest.raises(SystemExit) as excinfo:
            _main.main(
                argv=[
                    "pair", "WDJB-MJHT", "--yes", "--force",
                    "--prefix", str(agent_home), "--no-restart",
                ]
            )

        assert excinfo.value.code == 0
        assert "agent-of-the-second-account" in env_path_for_prefix(agent_home).read_text("utf-8")
        _ended_for_this_agent_only(pids)
