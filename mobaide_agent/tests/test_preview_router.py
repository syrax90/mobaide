"""``/api/previews`` and the "Allow previews" switch through the FastAPI app and
the relay dispatcher, which must answer alike, and who may change grants on
which path (PROTOCOL.md "Dev-server preview")."""
from __future__ import annotations

import asyncio
import json
import socket
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from mobaide.agent.settings.keep_awake import KeepAwake
from mobaide.agent.settings.service import EVENT_TYPE as SETTINGS_EVENT
from mobaide.agent.settings.service import AgentSettingsService
from mobaide.agent.settings.store import PreviewPermission, load_settings, save_setting
from mobaide.preview.models import PREVIEWS_EVENT
from mobaide.preview.service import PreviewService
from mobaide.relay import client as relay_client_module
from mobaide.relay.client import RelayClient
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.state import load_secure_channel_state
from mobaide.secure_channel.store import DEVICES_FILE, DeviceList, SecureSettings

from .conftest import TEST_USERNAME
from .keep_awake_support import FakeBackend
from tests.test_secure_handlers import DEVICE_ID, _Agent, _relay_client, _Tunnel, _until

PREVIEWS = "/api/previews"
SWITCH = "/api/agent/settings/previews"
AGENT_PORT = 8765
CONSENT = {"allowed": True, "accept_unencrypted": True}
REQUIRED = {
    "code": "secure_channel_required",
    "message": "Change previews from a device that is enrolled with this computer.",
}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
async def dev_port():
    async def accept(reader, writer):
        writer.close()

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()


@pytest.fixture
def settings_file(tmp_path):
    return tmp_path / "state" / "agent_settings.json"


def _settings(settings_file, previews: PreviewService, publish=None) -> AgentSettingsService:
    return AgentSettingsService(
        settings_file, publish=publish, keep_awake=KeepAwake(FakeBackend()), previews=previews
    )


class TestRouting:
    @pytest.fixture
    async def previews(self, app, settings_file):
        service = PreviewService(
            agent_port=AGENT_PORT,
            allowed=PreviewPermission(settings_file).allowed,
            publish=app.state.event_bus.publish,
        )
        service.set_relay_supported(True, strict=True)
        yield service
        await service.shutdown()

    @pytest.fixture
    def settings_app(self, app, previews, settings_file):
        app.state.previews = previews
        app.state.agent_settings = _settings(settings_file, previews, app.state.event_bus.publish)
        return app

    @pytest.fixture
    async def http(self, settings_app):
        async with AsyncClient(transport=ASGITransport(app=settings_app), base_url="http://test") as c:
            yield c

    @pytest.fixture
    def headers(self, settings_app) -> dict[str, str]:
        token = settings_app.state.jwt_service.create_access_token(TEST_USERNAME)
        return {"Authorization": f"Bearer {token}"}

    @pytest.fixture
    def relay(self, settings_app, relay_config, mock_session_manager, mock_event_bus,
              mock_broadcaster, mock_app_state):
        mock_app_state.previews = settings_app.state.previews
        mock_app_state.agent_settings = settings_app.state.agent_settings
        return RelayClient(
            config=relay_config,
            session_manager=mock_session_manager,
            event_bus=mock_event_bus,
            broadcaster=mock_broadcaster,
            app_state=mock_app_state,
        )

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [("GET", PREVIEWS, None), ("POST", PREVIEWS, {"port": 5173}), ("DELETE", f"{PREVIEWS}/g1", None)],
    )
    async def test_previews_require_auth(self, http, previews, method, path, body):
        assert (await http.request(method, path, json=body)).status_code == 401
        assert previews.public_grants() == []

    async def test_open_list_and_close_answer_alike_on_both_transports(self, http, headers, relay, dev_port):
        opened = await http.post(PREVIEWS, headers=headers, json={"port": dev_port, "session_id": "s1"})
        grant = opened.json()

        assert opened.status_code == 201
        assert await relay._dispatch_previews(
            "POST", PREVIEWS, {"port": dev_port}, None, secure=False
        ) == {"status": 200, "body": grant}
        again = await http.post(PREVIEWS, headers=headers, json={"port": dev_port})
        assert (again.status_code, again.json()) == (200, grant)

        listed = await http.get(PREVIEWS, headers=headers, params={"session_id": "s1"})
        assert listed.json() == {"enabled": True, "reason": None, "grants": [grant], "candidates": []}
        assert await relay._dispatch_previews(
            "GET", PREVIEWS, None, {"session_id": "s1"}, secure=False
        ) == {"status": 200, "body": listed.json()}

        closed = await relay._dispatch_previews("DELETE", f"{PREVIEWS}/{grant['id']}", None, None, secure=False)
        gone = await http.delete(f"{PREVIEWS}/{grant['id']}", headers=headers)
        assert closed == {"status": 204, "body": None}
        assert gone.status_code == 404
        assert await relay._dispatch_previews(
            "DELETE", f"{PREVIEWS}/{grant['id']}", None, None, secure=False
        ) == {"status": 404, "body": gone.json()}

    @pytest.mark.parametrize(
        ("body", "status", "code"),
        [
            ({"port": 80}, 422, "port_out_of_range"),
            ({"port": AGENT_PORT}, 409, "port_is_agent"),
            ("no listener", 409, "no_listener"),
            ({"port": "5173"}, 422, None),
            ({"port": 5173.0}, 422, None),
            ({}, 422, None),
            ({"port": 5173, "session_id": ""}, 422, None),
        ],
        ids=["privileged", "agent port", "no listener", "string", "float", "missing", "empty session"],
    )
    async def test_each_refusal_has_the_same_status_on_both_transports(
        self, http, headers, relay, previews, body, status, code
    ):
        if body == "no listener":
            body = {"port": _free_port()}

        resp = await http.post(PREVIEWS, headers=headers, json=body)
        dispatched = await relay._dispatch_previews("POST", PREVIEWS, body, None, secure=False)

        assert resp.status_code == dispatched["status"] == status
        if code is not None:
            assert dispatched["body"] == resp.json()
            assert resp.json()["detail"]["code"] == code
        assert previews.public_grants() == []

    @pytest.mark.parametrize(
        ("method", "path"),
        [("PUT", PREVIEWS), ("GET", f"{PREVIEWS}/g1"), ("DELETE", f"{PREVIEWS}/a/b"), ("GET", f"{PREVIEWS}x")],
    )
    async def test_relay_answers_no_route_the_app_does_not_have(self, http, headers, relay, method, path):
        resp = await http.request(method, path, headers=headers)
        dispatched = await relay._dispatch_previews(method, path, None, None, secure=False)

        assert dispatched["status"] == resp.status_code

    async def test_turning_previews_off_stores_it_closes_every_grant_and_refuses_new_ones(
        self, http, headers, relay, previews, settings_file, dev_port
    ):
        await http.post(PREVIEWS, headers=headers, json={"port": dev_port})

        off = await http.put(SWITCH, headers=headers, json={"allowed": False})

        assert off.status_code == 200
        assert off.json()["previews"] == {"allowed": False}
        assert previews.public_grants() == []
        assert load_settings(settings_file) == {"previews_allowed": False}
        refused = await http.post(PREVIEWS, headers=headers, json={"port": dev_port})
        assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "previews_off")
        assert (await http.get(PREVIEWS, headers=headers)).json()["reason"] == "previews_off"

        on = await relay._dispatch_agent_settings("PUT", SWITCH, {"allowed": True})

        assert on["status"] == 200
        assert on["body"]["previews"] == {"allowed": True}
        assert load_settings(settings_file) == {"previews_allowed": True}
        assert (await http.post(PREVIEWS, headers=headers, json={"port": dev_port})).status_code == 201

    @pytest.mark.parametrize(
        "body",
        [
            {}, {"allowed": "false"}, {"allowed": 0}, {"allowed": None},
            {"allowed": True, "accept_unencrypted": "true"},
            {"allowed": True, "accept_unencrypted": 1},
        ],
        ids=["missing", "string", "number", "null", "consent a string", "consent a number"],
    )
    async def test_a_non_bool_switch_is_422_on_both_transports(
        self, http, headers, relay, previews, settings_file, body
    ):
        resp = await http.put(SWITCH, headers=headers, json=body)
        dispatched = await relay._dispatch_agent_settings("PUT", SWITCH, body)

        assert resp.status_code == dispatched["status"] == 422
        assert previews.allowed is True
        assert not settings_file.exists()


@pytest.fixture
async def agent(
    relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
    mock_app_state, tmp_path, settings_file,
):
    """A compatible-mode agent whose previews read its secure channel state
    and its settings file."""
    state = load_secure_channel_state(tmp_path)
    state.settings.set_strict_mode(False)
    previews = PreviewService(
        agent_port=AGENT_PORT,
        allowed=PreviewPermission(settings_file).allowed,
        strict_mode=lambda: state.settings.strict_mode,
        enrolled_devices=lambda: bool(state.devices.all()),
    )
    mock_app_state.previews = previews
    mock_app_state.agent_settings = _settings(settings_file, previews)
    client = _relay_client(
        relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
        mock_app_state, state,
    )
    tunnel = _Tunnel()
    client._ws = tunnel
    previews.set_relay_supported(True, strict=True)
    yield _Agent(client, tunnel, state)
    await client.stop()
    await previews.shutdown()


async def _plaintext(agent: _Agent, request_id: str, method: str, path: str, body=None) -> dict:
    """A ``proxy_request`` of the relay on the tunnel, and its answer."""
    message = {"type": "proxy_request", "request_id": request_id, "method": method, "path": path}
    if body is not None:
        message["body"] = body
    await agent.client._handle_control(json.dumps(message).encode(), agent.tunnel)
    answer = await agent.tunnel.control()
    assert answer["request_id"] == request_id
    return answer


class TestWhoMayChange:
    async def test_with_an_enrolled_device_only_the_secure_channel_changes_previews(self, agent, dev_port):
        previews = agent.client._previews
        phone = await agent.enrolled_device("c1")

        refused_open = await _plaintext(agent, "p1", "POST", PREVIEWS, {"port": dev_port})
        refused_switch = await _plaintext(agent, "p2", "PUT", SWITCH, {"allowed": False})
        listed = await _plaintext(agent, "p3", "GET", PREVIEWS)

        assert (refused_open["status"], refused_open["body"]) == (403, {"detail": REQUIRED})
        assert (refused_switch["status"], refused_switch["body"]) == (403, {"detail": REQUIRED})
        assert previews.public_grants() == []
        assert previews.allowed is True
        assert listed["status"] == 200

        opened = await phone.request(request_id="r1", method="POST", path=PREVIEWS, body={"port": dev_port})
        grant_path = f"{PREVIEWS}/{opened['body']['id']}"
        refused_close = await _plaintext(agent, "p4", "DELETE", grant_path)

        assert opened["status"] == 201
        assert (refused_close["status"], refused_close["body"]) == (403, {"detail": REQUIRED})
        assert len(previews.public_grants()) == 1

        closed = await phone.request(request_id="r2", method="DELETE", path=grant_path)
        switched = await phone.request(request_id="r3", method="PUT", path=SWITCH, body={"allowed": False})

        assert closed["status"] == 204
        assert (switched["status"], switched["body"]["previews"]) == (200, {"allowed": False})
        assert previews.allowed is False

    async def test_without_an_enrolled_device_the_relay_may_open_a_grant(self, agent, dev_port):
        opened = await _plaintext(agent, "p1", "POST", PREVIEWS, {"port": dev_port})

        assert opened["status"] == 201
        assert agent.client._previews.public_grants()[0].port == dev_port

    async def test_strict_mode_closes_every_grant_and_refuses_new_ones(
        self, agent, settings_file, dev_port
    ):
        phone = await agent.enrolled_device("c1")
        # Stored for compatible mode; it is no consent for strict mode.
        assert (await phone.request(
            request_id="r0", method="PUT", path=SWITCH, body=CONSENT
        ))["status"] == 200
        assert load_settings(settings_file) == {"previews_allowed": True}
        assert (await phone.request(
            request_id="r1", method="POST", path=PREVIEWS, body={"port": dev_port}
        ))["status"] == 201

        _make_strict(agent)

        assert agent.client._previews.public_grants() == []
        refused = await phone.request(request_id="r2", method="POST", path=PREVIEWS, body={"port": dev_port})
        assert (refused["status"], refused["body"]["detail"]["code"]) == (403, "strict_mode")


def _make_strict(agent: _Agent, strict: bool = True) -> None:
    SecureSettings(agent.state.directory).set_strict_mode(strict)
    agent.client.check_strict_mode()


async def _browser(agent: _Agent):
    browser = agent.device("c2")
    agent.state.devices.enrol(
        device_key=browser.key.public_key.hex(), name="Chrome",
        platform="web", device_id="9b2d7c41-0000-4000-8000-000000000001",
    )
    assert await browser.open() == {"ok": True}
    return browser


class TestStrictConsent:
    """PROTOCOL.md "Dev-server preview": in strict mode only an enrolled phone
    or a person at the computer allows previews, and only when it says so."""

    async def test_a_phone_gives_and_removes_the_consent_and_each_mode_keeps_its_own_choice(
        self, agent, settings_file, dev_port
    ):
        previews = agent.client._previews
        phone = await agent.enrolled_device("c1")
        await phone.request(request_id="r1", method="PUT", path=SWITCH, body={"allowed": False})
        _make_strict(agent)

        unasked = await phone.request(request_id="r2", method="PUT", path=SWITCH, body={"allowed": True})

        assert (unasked["status"], unasked["body"]["detail"]["code"]) == (
            409, "unencrypted_consent_required",
        )
        assert load_settings(settings_file) == {"previews_allowed": False}

        given = await phone.request(request_id="r3", method="PUT", path=SWITCH, body=CONSENT)
        opened = await phone.request(request_id="r4", method="POST", path=PREVIEWS, body={"port": dev_port})

        assert (given["status"], given["body"]["previews"]) == (200, {"allowed": True})
        assert opened["status"] == 201
        assert load_settings(settings_file) == {
            "previews_allowed": False, "previews_allowed_strict": True,
        }

        _make_strict(agent, False)
        assert previews.reason() == "previews_off"
        _make_strict(agent)
        assert previews.reason() is None
        await phone.request(request_id="r5", method="POST", path=PREVIEWS, body={"port": dev_port})

        removed = await phone.request(request_id="r6", method="PUT", path=SWITCH, body={"allowed": False})

        assert (removed["status"], removed["body"]["previews"]) == (200, {"allowed": False})
        assert (previews.reason(), previews.public_grants()) == ("strict_mode", [])
        assert load_settings(settings_file) == {
            "previews_allowed": False, "previews_allowed_strict": False,
        }

    async def test_a_browser_opens_and_turns_off_previews_but_never_gives_the_consent(
        self, agent, settings_file, dev_port
    ):
        browser = await _browser(agent)
        _make_strict(agent)

        refused = await browser.request(request_id="b1", method="PUT", path=SWITCH, body=CONSENT)

        assert (refused["status"], refused["body"]["detail"]["code"]) == (403, "browsers_cannot_weaken")
        assert not settings_file.exists()

        PreviewPermission(settings_file).store(True, strict=True)
        opened = await browser.request(request_id="b2", method="POST", path=PREVIEWS, body={"port": dev_port})
        off = await browser.request(request_id="b3", method="PUT", path=SWITCH, body={"allowed": False})

        assert opened["status"] == 201
        assert (off["status"], off["body"]["previews"]) == (200, {"allowed": False})
        assert agent.client._previews.public_grants() == []

    async def test_the_relay_never_gives_the_consent_in_plaintext(self, agent, settings_file):
        _make_strict(agent)
        await agent.tunnel.control()

        refused = await _plaintext(agent, "p1", "PUT", SWITCH, CONSENT)
        # The mode turned strict after the tunnel accepted the request: the
        # settings service refuses it too, with no device enrolled.
        late = await agent.client._dispatch_agent_settings("PUT", SWITCH, CONSENT)

        assert (refused["status"], refused["body"]) == (403, {"detail": "secure_channel_required"})
        assert (late["status"], late["body"]["detail"]["code"]) == (403, "secure_channel_required")
        assert not settings_file.exists()

    async def test_a_choice_made_at_the_computer_reaches_the_running_agent(
        self, agent, settings_file, dev_port, monkeypatch
    ):
        """``mobaide-agent previews`` writes the file from another process."""
        monkeypatch.setattr(relay_client_module, "MODE_WATCH_SECONDS", 0.01)
        announced: list[tuple[str, dict]] = []
        phone = await agent.enrolled_device("c1")
        _make_strict(agent)
        settings = agent.client._app_state.agent_settings
        monkeypatch.setattr(settings, "_publish", lambda kind, payload: announced.append((kind, payload)))
        watch = asyncio.create_task(agent.client._watch_mode())
        try:
            PreviewPermission(settings_file).store(True, strict=True)
            await _until(lambda: announced)
            opened = await phone.request(
                request_id="r1", method="POST", path=PREVIEWS, body={"port": dev_port}
            )
            PreviewPermission(settings_file).store(False, strict=True)
            await _until(lambda: len(announced) > 1)
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

        assert opened["status"] == 201
        assert agent.client._previews.public_grants() == []
        assert [(kind, payload["previews"]) for kind, payload in announced] == [
            (SETTINGS_EVENT, {"allowed": True}), (SETTINGS_EVENT, {"allowed": False}),
        ]

    @pytest.mark.parametrize("stored", ["true", 1, {}, None], ids=["string", "number", "object", "null"])
    def test_only_a_stored_true_is_a_consent(self, settings_file, stored):
        save_setting(settings_file, "previews_allowed_strict", stored)

        permission = PreviewPermission(settings_file)

        assert (permission.allowed(True), permission.allowed(False)) == (False, True)


class TestTunnel:
    @pytest.mark.parametrize(
        ("strict", "relay_capabilities", "reason"),
        [
            (False, None, "relay_unsupported"),
            (False, {"preview": False}, "relay_unsupported"),
            (False, {"preview": True}, None),
            # The strict agents have the consent.
            (True, {"preview": True}, "strict_mode"),
            (True, {"preview": True, "preview_strict": True}, None),
        ],
        ids=[
            "older relay", "relay says no", "relay offers previews",
            "strict, relay from before the consent", "strict, relay takes the consent",
        ],
    )
    async def test_the_agent_offers_previews_and_follows_what_the_relay_offers(
        self, agent, settings_file, strict, relay_capabilities, reason
    ):
        if strict:
            PreviewPermission(settings_file).store(True, strict=True)
            _make_strict(agent)
        # What the relay of the previous tunnel offered does not stay.
        agent.client._previews.set_relay_supported(reason is not None, strict=reason is not None)
        reply = {"type": "auth_ok"}
        if relay_capabilities is not None:
            reply["capabilities"] = relay_capabilities
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps(reply))

        await agent.client._authenticate(ws)

        assert json.loads(ws.send.call_args[0][0])["capabilities"]["preview"] is True
        assert agent.client._previews.reason() == reason
        snapshot = dict(agent.client._events_snapshot([]))
        assert snapshot[PREVIEWS_EVENT] == {"enabled": reason is None, "reason": reason, "grants": []}


class TestSecureChannelNotLoaded:
    @pytest.mark.parametrize(
        ("devices", "status"),
        [(None, 201), ("enrolled", 403), ("damaged", 403)],
        ids=["no device file", "a device", "a damaged file"],
    )
    async def test_the_agent_reads_the_device_file_itself_and_a_damaged_one_counts_as_enrolled(
        self, app, relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
        mock_app_state, monkeypatch, tmp_path, dev_port, devices, status,
    ):
        from mobaide.agent import app as agent_app

        directory = tmp_path / "secure-channel"
        directory.mkdir()
        if devices == "enrolled":
            DeviceList(directory).enrol(
                device_key=KeyPair.generate().public_key.hex(), name="Pixel 8",
                platform="android", device_id=DEVICE_ID,
            )
        elif devices == "damaged":
            (directory / DEVICES_FILE).write_text("{", encoding="utf-8")
        monkeypatch.setattr(agent_app, "secure_channel_dir", lambda _prefix: directory)
        app.state.secure_channel = None
        previews = app.state.previews
        previews.set_relay_supported(True)
        mock_app_state.previews = previews
        relay = RelayClient(
            config=relay_config,
            session_manager=mock_session_manager,
            event_bus=mock_event_bus,
            broadcaster=mock_broadcaster,
            app_state=mock_app_state,
        )

        try:
            answer = await relay._dispatch_previews(
                "POST", PREVIEWS, {"port": dev_port}, None, secure=False
            )
        finally:
            await previews.shutdown()

        assert answer["status"] == status
        if status == 403:
            assert answer["body"] == {"detail": REQUIRED}
