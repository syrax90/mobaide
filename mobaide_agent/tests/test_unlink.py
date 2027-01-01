"""An agent that the relay removed from its account (``mobaide.agent.unlink``
and its wiring in ``app.py``): it erases its credentials and its device list,
keeps every other file and stays idle, also after a restart, until a person at the computer pairs it."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

import mobaide.agent.app as agent_app
import mobaide.agent.pairing_monitor as pairing_monitor
import mobaide.agent.self_uninstall as self_uninstall
import mobaide.relay.client as relay_client_module
from mobaide.agent import unlink
from mobaide.agent._env_writer import (
    blank_relay_credentials,
    env_path_for_prefix,
    parse_env_file,
)
from mobaide.agent.app import create_app
from mobaide.agent.config import AgentConfig
from mobaide.agent.pairing_qr import pending_pairing_path
from mobaide.agent.pairing_ws import PairingClaim
from mobaide.agent.updater import InstallLayout
from mobaide.core.models import SessionConfig
from mobaide.relay.config import RelayConfig
from mobaide.secure_channel.store import (
    DeviceList,
    consume_pairing_secret,
    new_pairing_secret,
    secure_channel_dir,
)

_RELAY_URL = "wss://relay.example.com"
_WAIT = 5.0


@pytest.fixture
def prefix(tmp_path, monkeypatch) -> Path:
    """The install of a paired agent."""
    prefix = tmp_path / "prefix"
    env_file = env_path_for_prefix(prefix)
    env_file.parent.mkdir(parents=True)
    env_file.write_text(
        f"# Mobaide agent\nRELAY_SERVER_URL={_RELAY_URL}\nRELAY_AGENT_ID=agent-1\n"
        "RELAY_AGENT_TOKEN=token-1\nLOG_LEVEL=INFO\n",
        encoding="utf-8",
    )
    (prefix / "projects.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", str(prefix))
    monkeypatch.setattr(agent_app, "state_prefix", lambda *_a, **_kw: prefix)
    monkeypatch.setattr(unlink, "_POLL_SECONDS", 0.01)
    return prefix


def _credentials(prefix: Path) -> tuple[str, str]:
    env = parse_env_file(env_path_for_prefix(prefix))
    return env["RELAY_AGENT_ID"], env["RELAY_AGENT_TOKEN"]


class TestEraseLink:
    def test_the_enrolled_devices_and_their_open_codes_go(self, prefix):
        directory = secure_channel_dir(prefix)
        devices = DeviceList(directory)
        devices.enrol(
            device_key="ab" * 32, name="Pixel 9", platform="android",
            device_id="0f8fad5b-d9cb-469f-a165-70867728950e",
        )
        secret = new_pairing_secret(directory, expires_at_unix=int(time.time()) + 600)

        unlink.erase_link(prefix, "agent-1")

        assert devices.all() == []
        assert consume_pairing_secret(directory, secret.hex()) is False

    def test_only_the_credentials_and_the_pending_pairing_go(self, prefix):
        pending = pending_pairing_path(InstallLayout(prefix=prefix))
        pending.parent.mkdir(parents=True)
        pending.write_text("{}", encoding="utf-8")

        assert unlink.erase_link(prefix, "agent-1") is True

        env = parse_env_file(env_path_for_prefix(prefix))
        assert env == {
            "RELAY_SERVER_URL": _RELAY_URL, "RELAY_AGENT_ID": "",
            "RELAY_AGENT_TOKEN": "", "LOG_LEVEL": "INFO",
        }
        assert unlink.is_unlinked(prefix)
        assert not pending.exists()
        assert (prefix / "projects.json").read_text(encoding="utf-8") == "[]"

    def test_the_credentials_of_another_agent_in_the_prefix_stay(self, prefix):
        before = env_path_for_prefix(prefix).read_bytes()

        assert unlink.erase_link(prefix, "agent-2") is False

        assert env_path_for_prefix(prefix).read_bytes() == before
        assert not unlink.is_unlinked(prefix)

    def test_credentials_that_a_re_pair_erased_still_leave_an_idle_agent(self, prefix):
        # `re-pair --fresh` whose restart failed: the agent still runs on the
        # credentials it started with.
        env_file = env_path_for_prefix(prefix)
        blank_relay_credentials(env_file, clear_agent_id=True)

        assert unlink.erase_link(prefix, "agent-1") is True

        assert unlink.is_unlinked(prefix)
        assert _credentials(prefix) == ("", "")

    def test_a_prefix_without_an_env_file_gets_no_marker(self, tmp_path):
        assert unlink.erase_link(tmp_path, "agent-1") is False
        assert list(tmp_path.iterdir()) == []


class TestWait:
    async def test_the_wait_ends_when_a_person_allows_pairing(self, prefix):
        unlink.erase_link(prefix, "agent-1")
        waiting = asyncio.create_task(unlink.wait_until_pairing_allowed(prefix))
        await asyncio.sleep(0.05)
        waited = not waiting.done()

        unlink.allow_pairing(prefix)
        await asyncio.wait_for(waiting, _WAIT)

        assert waited

    async def test_an_agent_that_was_never_unlinked_does_not_wait(self, tmp_path):
        unlink.allow_pairing(tmp_path)

        await asyncio.wait_for(unlink.wait_until_pairing_allowed(tmp_path), _WAIT)


class _RelayClient:
    """Stands in for the tunnel; ``started`` lists the clients that dialled."""

    started: list["_RelayClient"] = []

    def __init__(self, *, config: RelayConfig, **_kwargs) -> None:
        self.config = config
        self.running = False
        self.unlinked = None
        self.uninstall_ordered = None

    async def start(self) -> None:
        self.running = True
        type(self).started.append(self)

    async def stop(self) -> None:
        self.running = False

    def set_manifest_update_callback(self, _callback) -> None:
        pass

    def set_unlinked_callback(self, callback) -> None:
        self.unlinked = callback

    def set_uninstall_callback(self, callback) -> None:
        self.uninstall_ordered = callback


@pytest.fixture
def relay_clients(monkeypatch) -> list[_RelayClient]:
    monkeypatch.setattr(_RelayClient, "started", [])
    monkeypatch.setattr(relay_client_module, "RelayClient", _RelayClient)
    monkeypatch.setattr(agent_app, "_build_updater", lambda _app: None)
    return _RelayClient.started


@pytest.fixture
def monitors(monkeypatch) -> list[dict]:
    """The pairing monitors that started: each would ask the relay for a code."""
    started: list[dict] = []

    async def monitor(**kwargs) -> None:
        started.append(kwargs)
        await asyncio.Event().wait()

    monkeypatch.setattr(pairing_monitor, "run_pairing_monitor", monitor)
    return started


def _app(prefix: Path, *, env: str = "test"):
    """The app as a start of the agent makes it, with the stored credentials."""
    agent_id, agent_token = _credentials(prefix)
    return create_app(config=AgentConfig(
        jwt_secret_key="test-secret-key-for-jwt-signing-do-not-use-in-prod",
        env=env,
        user_store_path=str(prefix / "users.json"),
        projects_store_path=str(prefix / "projects.json"),
        voice_dir=str(prefix / "voice"),
        max_sessions=2,
        relay_config=RelayConfig(
            server_url=_RELAY_URL, agent_id=agent_id, agent_token=agent_token,
        ),
    ))


async def _health(app) -> dict:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        return (await http.get("/api/health")).json()


async def _until(condition) -> None:
    async with asyncio.timeout(_WAIT):
        while not condition():
            await asyncio.sleep(0.01)


class TestUnlinkedAgent:
    async def test_it_ends_its_sessions_and_waits_until_a_person_pairs_it_again(
        self, prefix, relay_clients, monitors
    ):
        app = _app(prefix)
        async with app.router.lifespan_context(app):
            sessions = app.state.session_manager
            await sessions.create_session(SessionConfig(session_id="s1", command=["/bin/bash"]))
            first = relay_clients[0]

            await first.unlinked()
            await asyncio.sleep(0.05)

            assert sessions.list_sessions() == []
            assert first.running is False
            assert _credentials(prefix) == ("", "")
            assert (prefix / "projects.json").exists()
            health = await _health(app)
            assert (health["pairing_pending"], health["no_device_can_connect"]) == (True, False)
            assert monitors == []

            unlink.allow_pairing(prefix)
            await _until(lambda: monitors)
            assert monitors[0]["layout"].prefix == prefix
            assert monitors[0]["relay_server_url"] == _RELAY_URL
            assert monitors[0]["current_agent_id"] is None

            await monitors[0]["on_paired"](PairingClaim(
                agent_id="agent-2", agent_token="token-2", relay_url=_RELAY_URL,
                agent_friendly_name="lab", issued_at="2026-12-23T00:00:00+00:00",
            ))
            assert (await _health(app))["pairing_pending"] is False

        assert [(c.config.agent_id, c.config.agent_token) for c in relay_clients] == [
            ("agent-1", "token-1"), ("agent-2", "token-2"),
        ]
        assert relay_clients[1].config.server_url == _RELAY_URL

    async def test_the_next_account_gets_no_preview_of_the_last_one(
        self, prefix, relay_clients, monitors
    ):
        dev_server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
        app = _app(prefix)
        async with dev_server, app.router.lifespan_context(app):
            app.state.secure_channel.settings.set_strict_mode(False)
            previews = app.state.previews
            previews.set_relay_supported(True)
            await previews.create(dev_server.sockets[0].getsockname()[1], None)

            await relay_clients[0].unlinked()
            previews.set_relay_supported(True)

            assert previews.relay_grants() == []

    async def test_it_stays_idle_after_a_restart(
        self, prefix, relay_clients, monitors, capsys
    ):
        unlink.erase_link(prefix, "agent-1")
        capsys.readouterr()

        app = _app(prefix)
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0.05)
            idle = (list(relay_clients), list(monitors))
            unlink.allow_pairing(prefix)
            await _until(lambda: monitors)

        assert idle == ([], [])
        log = capsys.readouterr().out
        assert "mobaide-agent show-qr" in log
        assert "Pairing required" not in log

    async def test_an_agent_that_runs_from_source_erases_nothing_and_stays_idle(
        self, prefix, relay_clients, monitors
    ):
        env_before = env_path_for_prefix(prefix).read_bytes()
        app = _app(prefix, env="production")
        async with app.router.lifespan_context(app):
            await relay_clients[0].unlinked()
            await asyncio.sleep(0.05)

            assert relay_clients[0].running is False
            assert (await _health(app))["pairing_pending"] is True
            assert monitors == []

        assert env_path_for_prefix(prefix).read_bytes() == env_before
        assert not unlink.is_unlinked(prefix)

    async def test_credentials_that_cannot_be_erased_still_leave_an_idle_agent(
        self, prefix, relay_clients, monitors, monkeypatch
    ):
        def fail(*_args) -> bool:
            raise OSError("disk full")

        monkeypatch.setattr(agent_app, "erase_link", fail)
        app = _app(prefix)
        async with app.router.lifespan_context(app):
            await relay_clients[0].unlinked()
            await asyncio.sleep(0.05)

            assert relay_clients[0].running is False
            assert app.state.relay_client is None
            assert monitors == []


class TestUninstallOrderWiring:
    @pytest.fixture
    def removals(self, monkeypatch) -> list[tuple]:
        """Records the removals; none runs."""
        removals: list[tuple] = []

        async def handle(removed_prefix, *, installed, voice=None, chat_records=None) -> None:
            removals.append((removed_prefix, installed))

        monkeypatch.setattr(self_uninstall, "handle_uninstall_request", handle)
        return removals

    async def test_an_installed_agent_removes_its_own_prefix(
        self, prefix, relay_clients, removals, monkeypatch
    ):
        monkeypatch.setattr(agent_app, "_is_running_managed_release", lambda _layout: True)
        app = _app(prefix, env="production")
        async with app.router.lifespan_context(app):
            await relay_clients[0].uninstall_ordered()

        assert removals == [(prefix, True)]

    async def test_an_agent_that_runs_from_source_takes_no_order(
        self, prefix, relay_clients, removals
    ):
        app = _app(prefix, env="production")
        async with app.router.lifespan_context(app):
            assert relay_clients[0].uninstall_ordered is None

    async def test_a_test_run_removes_nothing_and_leaves_the_relay(
        self, prefix, relay_clients, removals
    ):
        app = _app(prefix)
        async with app.router.lifespan_context(app):
            await relay_clients[0].uninstall_ordered()
            assert relay_clients[0].running is False

        assert removals == [(prefix, False)]


class TestNoDeviceCanConnect:
    """A paired agent in strict mode with an empty device list, as an update
    from a version without the secure channel leaves it."""

    _LOG = "No device can connect to this computer"

    def _enrol(self, app) -> None:
        app.state.secure_channel.devices.enrol(
            device_key="ab" * 32, name="Pixel 9", platform="android",
            device_id="0f8fad5b-d9cb-469f-a165-70867728950e",
        )

    async def test_the_log_and_health_say_so_until_a_device_is_enrolled(
        self, prefix, relay_clients, capsys
    ):
        app = _app(prefix)
        log = ""
        async with app.router.lifespan_context(app):
            async with asyncio.timeout(_WAIT):
                while self._LOG not in log:
                    await asyncio.sleep(0.01)
                    log += capsys.readouterr().out
            before = (await _health(app))["no_device_can_connect"]
            self._enrol(app)
            after = (await _health(app))["no_device_can_connect"]

        assert "mobaide-agent devices add" in log
        assert (before, after) == (True, False)
        assert "no-device-watch" not in {task.get_name() for task in asyncio.all_tasks()}

    @pytest.mark.parametrize(
        ("checks", "warned_at"),
        [
            ([True, True, True], [1]),
            ([False, True, False, False], []),
            ([False, True, True, True], [3]),
            ([True, False, True, True, True], [1, 4]),
            ([True, False, True, False], [1]),
        ],
        ids=[
            "from the start", "paired a moment before the device enrols",
            "paired and no device enrols", "the last device goes",
            "a device replaces the last one",
        ],
    )
    async def test_the_log_says_it_once_each_time_it_becomes_true(
        self, monkeypatch, checks, warned_at
    ):
        done: list[bool] = []
        warnings: list[int] = []

        class _Finished(Exception):
            pass

        def check(_app) -> bool:
            if len(done) == len(checks):
                raise _Finished
            done.append(checks[len(done)])
            return done[-1]

        monkeypatch.setattr(agent_app, "_NO_DEVICE_CHECK_SECONDS", 0)
        monkeypatch.setattr(agent_app, "_no_device_can_connect", check)
        monkeypatch.setattr(
            agent_app, "logger", SimpleNamespace(warning=lambda _text: warnings.append(len(done)))
        )

        with pytest.raises(_Finished):
            await agent_app._warn_when_no_device_can_connect(SimpleNamespace())

        assert warnings == warned_at

    async def test_an_agent_in_compatible_mode_does_not_say_so(self, prefix, relay_clients):
        app = _app(prefix)
        async with app.router.lifespan_context(app):
            app.state.secure_channel.settings.set_strict_mode(False)

            assert (await _health(app))["no_device_can_connect"] is False

    async def test_an_agent_that_waits_for_its_pairing_does_not_say_so(
        self, prefix, relay_clients, monitors, capsys
    ):
        env_path_for_prefix(prefix).write_text(
            f"RELAY_SERVER_URL={_RELAY_URL}\nRELAY_AGENT_ID=\nRELAY_AGENT_TOKEN=\n",
            encoding="utf-8",
        )
        app = _app(prefix)
        async with app.router.lifespan_context(app):
            assert (await _health(app))["no_device_can_connect"] is False

        assert self._LOG not in capsys.readouterr().out
