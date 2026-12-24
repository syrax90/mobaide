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
from mobaide.agent.settings.service import AgentSettingsService, previews_allowed
from mobaide.preview.models import PREVIEWS_EVENT
from mobaide.preview.service import PreviewService
from mobaide.relay.client import RelayClient
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.state import load_secure_channel_state
from mobaide.secure_channel.store import DEVICES_FILE, DeviceList, SecureSettings

from .conftest import TEST_USERNAME
from .keep_awake_support import FakeBackend
from tests.test_secure_handlers import DEVICE_ID, _Agent, _relay_client, _Tunnel

PREVIEWS = "/api/previews"
SWITCH = "/api/agent/settings/previews"
AGENT_PORT = 8765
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
    async def previews(self, app):
        service = PreviewService(agent_port=AGENT_PORT, publish=app.state.event_bus.publish)
        service.set_relay_supported(True)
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
        assert previews_allowed(settings_file) is False
        refused = await http.post(PREVIEWS, headers=headers, json={"port": dev_port})
        assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "previews_off")
        assert (await http.get(PREVIEWS, headers=headers)).json()["reason"] == "previews_off"

        on = await relay._dispatch_agent_settings("PUT", SWITCH, {"allowed": True})

        assert on["status"] == 200
        assert on["body"]["previews"] == {"allowed": True}
        assert previews_allowed(settings_file) is True
        assert (await http.post(PREVIEWS, headers=headers, json={"port": dev_port})).status_code == 201

    @pytest.mark.parametrize(
        "body",
        [{}, {"allowed": "false"}, {"allowed": 0}, {"allowed": None}],
        ids=["missing", "string", "number", "null"],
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
    """A compatible-mode agent whose previews read its secure channel state."""
    state = load_secure_channel_state(tmp_path)
    state.settings.set_strict_mode(False)
    previews = PreviewService(
        agent_port=AGENT_PORT,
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
    previews.set_relay_supported(True)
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

    async def test_strict_mode_closes_every_grant_and_refuses_new_ones(self, agent, dev_port):
        phone = await agent.enrolled_device("c1")
        assert (await phone.request(
            request_id="r1", method="POST", path=PREVIEWS, body={"port": dev_port}
        ))["status"] == 201

        SecureSettings(agent.state.directory).set_strict_mode(True)
        agent.client.check_strict_mode()

        assert agent.client._previews.public_grants() == []
        refused = await phone.request(request_id="r2", method="POST", path=PREVIEWS, body={"port": dev_port})
        assert (refused["status"], refused["body"]["detail"]["code"]) == (403, "strict_mode")


class TestTunnel:
    @pytest.mark.parametrize(
        ("relay_capabilities", "reason"),
        [(None, "relay_unsupported"), ({"preview": False}, "relay_unsupported"), ({"preview": True}, None)],
        ids=["older relay", "relay says no", "relay offers previews"],
    )
    async def test_the_agent_offers_previews_and_follows_what_the_relay_offers(
        self, agent, relay_capabilities, reason
    ):
        agent.client._previews.set_relay_supported(relay_capabilities is None)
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
        previews.set_allowed(True)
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
