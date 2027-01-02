"""Cover the protocol-versioning extensions to ``RelayClient``:

* ``_authenticate`` sends ``protocol_version`` / ``agent_version`` /
  ``capabilities`` and persists the manifest pointer from ``auth_ok``.
* ``_authenticate`` raises on an ``incompatible`` reply (so the connect loop
  can back off rather than silently fail).
* ``_handle_control`` dispatches ``agent_manifest_update`` to the registered
  callback and updates ``self._latest_manifest``.
* The ``else`` branch in ``_handle_control`` increments
  ``_unknown_control_type_total`` for forward-compat telemetry rather than
  silently dropping the frame.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from mobaide import __version__
from mobaide.relay.client import RelayClient
from mobaide.relay.envelope import PROTOCOL_VERSION


@pytest.fixture
def client(
    relay_config,
    mock_session_manager,
    mock_event_bus,
    mock_broadcaster,
    mock_app_state,
):
    return RelayClient(
        config=relay_config,
        session_manager=mock_session_manager,
        event_bus=mock_event_bus,
        broadcaster=mock_broadcaster,
        app_state=mock_app_state,
    )


class TestAuthenticateExtensions:
    async def test_auth_message_carries_version_fields(self, client):
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({"type": "auth_ok"}))
        await client._authenticate(ws)

        ws.send.assert_called_once()
        sent = json.loads(ws.send.call_args[0][0])
        assert sent["type"] == "auth"
        assert sent["protocol_version"] == PROTOCOL_VERSION
        assert sent["agent_version"] == __version__
        # Without a settings object the agent is strict, and it says so.
        assert sent["capabilities"] == {
            "custom_agent_types": True, "preview": True, "strict_mode": True,
        }

    async def test_auth_ok_persists_manifest_pointer(self, client):
        body = {
            "version": "0.3.1",
            "tarball_url": "https://example.com/agent-0.3.1.tar.gz",
            "tarball_sha256": "0" * 64,
            "wheel_url": "https://example.com/mobaide_agent-0.3.1-py3-none-any.whl",
            "wheel_sha256": "1" * 64,
            "released_at": "2026-04-26T00:00:00+00:00",
        }
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({
            "type": "auth_ok",
            "latest_agent_version": "0.3.1",
            "manifest_body": body,
            "manifest_signature": "sig-b64-payload",
        }))
        await client._authenticate(ws)

        assert client.latest_manifest == {
            "version": "0.3.1",
            "manifest_body": body,
            "manifest_signature": "sig-b64-payload",
        }

    async def test_auth_incompatible_raises_connection_error(self, client):
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({
            "type": "incompatible",
            "reason": "Server speaks [2,3], agent sent 1",
            "min_client_version": 2,
            "server_protocol_versions": [2, 3],
        }))
        with pytest.raises(ConnectionError, match="protocol version"):
            await client._authenticate(ws)

    async def test_auth_ok_dispatches_manifest_callback(self, client):
        captured: list[tuple[object, object, object]] = []

        async def cb(body, signature, version):
            captured.append((body, signature, version))

        client.set_manifest_update_callback(cb)
        body = {"version": "0.4.0", "tarball_url": "https://example.com/x.tar.gz"}
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({
            "type": "auth_ok",
            "latest_agent_version": "0.4.0",
            "manifest_body": body,
            "manifest_signature": "abc",
        }))
        await client._authenticate(ws)
        await asyncio.gather(*client._manifest_tasks)

        assert captured == [(body, "abc", "0.4.0")]

    async def test_auth_ok_swallows_callback_exception(self, client):
        async def cb(*_args):
            raise RuntimeError("downstream failure")

        client.set_manifest_update_callback(cb)
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({
            "type": "auth_ok",
            "latest_agent_version": "0.5.0",
            "manifest_body": {"version": "0.5.0"},
            "manifest_signature": "s",
        }))
        await client._authenticate(ws)
        await asyncio.gather(*client._manifest_tasks)


class TestAgentManifestUpdateControl:
    async def test_agent_manifest_update_stores_pointer(self, client):
        body = {"version": "0.6.0", "tarball_url": "https://example.com/a.tar.gz"}
        ws = AsyncMock()
        ctrl = {
            "type": "agent_manifest_update",
            "version": "0.6.0",
            "manifest_body": body,
            "manifest_signature": "newsig",
        }
        await client._handle_control(json.dumps(ctrl).encode(), ws)

        assert client.latest_manifest == {
            "version": "0.6.0",
            "manifest_body": body,
            "manifest_signature": "newsig",
        }

    async def test_agent_manifest_update_fires_callback(self, client):
        captured: list[tuple[object, ...]] = []

        async def cb(body, signature, version):
            captured.append((body, signature, version))

        client.set_manifest_update_callback(cb)
        body = {"version": "0.7.0", "tarball_url": "https://example.com/b.tar.gz"}
        ws = AsyncMock()
        ctrl = {
            "type": "agent_manifest_update",
            "version": "0.7.0",
            "manifest_body": body,
            "manifest_signature": "sig7",
        }
        await client._handle_control(json.dumps(ctrl).encode(), ws)
        await asyncio.gather(*client._manifest_tasks)

        assert captured == [(body, "sig7", "0.7.0")]


class _SlowManifestCallback:
    """Manifest callback stand-in that holds until ``opened`` is set, the way
    ``updater.consider_manifest`` does while it stages a release."""

    def __init__(self) -> None:
        self.opened = asyncio.Event()
        self.entered: list[object] = []
        self.finished: list[object] = []
        self.cancelled = 0

    async def __call__(self, body, signature, version) -> None:
        self.entered.append(version)
        try:
            await self.opened.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        self.finished.append(version)


class TestManifestDispatchRunsAside:
    """Staging a release takes minutes; awaited on the tunnel reader or in the
    handshake it froze session input, the pings and every other request."""

    @pytest.fixture
    async def slow(self, client):
        cb = _SlowManifestCallback()
        client.set_manifest_update_callback(cb)
        yield cb
        cb.opened.set()
        await client.stop()

    async def test_a_slow_manifest_update_does_not_hold_up_the_tunnel_reader(
        self, client, slow,
    ):
        body = {"version": "0.8.0"}
        ctrl = {
            "type": "agent_manifest_update",
            "version": "0.8.0",
            "manifest_body": body,
            "manifest_signature": "sig8",
        }
        await asyncio.wait_for(
            client._handle_control(json.dumps(ctrl).encode(), AsyncMock()), 1,
        )

        assert client.latest_manifest == {
            "version": "0.8.0", "manifest_body": body, "manifest_signature": "sig8",
        }
        await asyncio.sleep(0)
        assert (slow.entered, slow.finished) == (["0.8.0"], [])

        slow.opened.set()
        await asyncio.gather(*client._manifest_tasks)
        assert slow.finished == ["0.8.0"]

    async def test_a_slow_manifest_in_auth_ok_does_not_hold_up_the_handshake(
        self, client, slow,
    ):
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=json.dumps({
            "type": "auth_ok",
            "latest_agent_version": "0.9.0",
            "manifest_body": {"version": "0.9.0"},
            "manifest_signature": "sig9",
        }))
        await asyncio.wait_for(client._authenticate(ws), 1)

        assert client.latest_manifest["version"] == "0.9.0"
        await asyncio.sleep(0)
        assert (slow.entered, slow.finished) == (["0.9.0"], [])

    async def test_stop_cancels_an_in_flight_manifest_update(self, client, slow):
        ctrl = {
            "type": "agent_manifest_update",
            "version": "1.0.0",
            "manifest_body": {"version": "1.0.0"},
            "manifest_signature": "s",
        }
        await asyncio.wait_for(
            client._handle_control(json.dumps(ctrl).encode(), AsyncMock()), 1,
        )
        await asyncio.sleep(0)
        assert slow.entered == ["1.0.0"]
        tasks = set(client._manifest_tasks)

        await client.stop()
        await asyncio.wait(tasks, timeout=1)

        assert (slow.cancelled, slow.finished) == (1, [])


class TestUnknownControlTelemetry:
    @pytest.fixture
    def client(
        self, relay_config, mock_session_manager, mock_event_bus,
        mock_broadcaster, mock_app_state, compatible_settings,
    ):
        """Strict mode refuses a type it does not know before it is counted."""
        return RelayClient(
            config=relay_config,
            session_manager=mock_session_manager,
            event_bus=mock_event_bus,
            broadcaster=mock_broadcaster,
            app_state=mock_app_state,
            secure_settings=compatible_settings,
        )

    async def test_unknown_type_increments_counter(self, client):
        ws = AsyncMock()
        # Two distinct unknown types — counter should reflect both.
        await client._handle_control(
            json.dumps({"type": "future.event"}).encode(), ws,
        )
        await client._handle_control(
            json.dumps({"type": "another_unknown"}).encode(), ws,
        )

        assert client._unknown_control_type_total == 2

