"""The relay's ``agent_uninstall`` in ``RelayClient`` (PROTOCOL.md "Unlink and
uninstall"): since proto-v9 it only unlinks the agent from its account.

It arrives as the auth reply (the agent was removed while it was offline) or as
a control frame on the live tunnel. Both stop reconnecting for good and run the
unlink callback once; neither runs the callback that removes the install.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from mobaide.relay.client import AgentUnlinked, RelayClient
from mobaide.secure_channel.state import load_secure_channel_state

_UNLINK = json.dumps({"type": "agent_uninstall"}).encode()


@pytest.fixture
def client(
    relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
    mock_app_state, tmp_path,
):
    """A client in the default mode, strict, with a usable key store."""
    return RelayClient(
        config=relay_config,
        session_manager=mock_session_manager,
        event_bus=mock_event_bus,
        broadcaster=mock_broadcaster,
        app_state=mock_app_state,
        secure_channel=load_secure_channel_state(tmp_path),
    )


@pytest.fixture
def calls(client) -> list[str]:
    calls: list[str] = []

    async def on_unlinked() -> None:
        calls.append("unlink")

    async def on_uninstall() -> None:
        calls.append("uninstall")

    client.set_unlinked_callback(on_unlinked)
    client.set_uninstall_callback(on_uninstall)
    return calls


async def _answer_delivered() -> None:
    return None


async def _capabilities(client: RelayClient) -> dict:
    ws = AsyncMock()
    ws.recv = AsyncMock(return_value=json.dumps({"type": "auth_ok"}))
    await client._authenticate(ws)
    return json.loads(ws.send.call_args[0][0])["capabilities"]


class TestCapability:
    async def test_an_agent_that_can_be_removed_offers_the_order_and_not_the_old_uninstall(
        self, client, calls
    ):
        capabilities = await _capabilities(client)

        assert capabilities["uninstall_order"] is True
        assert "uninstall" not in capabilities

    async def test_an_agent_that_runs_from_source_does_not_offer_the_order(self, client):
        assert "uninstall_order" not in await _capabilities(client)

    async def test_an_agent_without_a_key_store_does_not_offer_the_order(
        self, relay_config, mock_session_manager, mock_event_bus, mock_broadcaster,
        mock_app_state,
    ):
        client = RelayClient(
            config=relay_config,
            session_manager=mock_session_manager,
            event_bus=mock_event_bus,
            broadcaster=mock_broadcaster,
            app_state=mock_app_state,
        )
        client.set_uninstall_callback(AsyncMock())

        assert "uninstall_order" not in await _capabilities(client)


class TestUnlinkAsAuthReply:
    async def test_the_auth_reply_raises_agent_unlinked(self, client):
        ws = AsyncMock()
        ws.recv = AsyncMock(return_value=_UNLINK.decode())

        with pytest.raises(AgentUnlinked):
            await client._authenticate(ws)

    async def test_the_connect_loop_unlinks_once_and_stops_reconnecting(
        self, client, calls, monkeypatch
    ):
        attempts: list[int] = []

        async def removed_agent_connection() -> None:
            attempts.append(1)
            if len(attempts) > 1:
                client._stopping = True
            raise AgentUnlinked("Relay removed this agent")

        monkeypatch.setattr(client, "_run_connection", removed_agent_connection)

        await client._connect_loop()
        await client._leave_task

        assert attempts == [1]
        assert calls == ["unlink"]


class TestUnlinkControlFrame:
    async def test_the_message_only_unlinks_and_stops_reconnecting(self, client, calls):
        await client._handle_control(_UNLINK, AsyncMock())
        await client._leave_task

        assert calls == ["unlink"]
        assert client._stopping is True
        assert client._unknown_control_type_total == 0

    async def test_a_repeated_message_unlinks_once(self, client, calls):
        await client._handle_control(_UNLINK, AsyncMock())
        await client._handle_control(_UNLINK, AsyncMock())
        await client._leave_task

        assert calls == ["unlink"]

    async def test_a_failed_unlink_still_stops_reconnecting(self, client):
        async def boom() -> None:
            raise RuntimeError("disk gone")

        client.set_unlinked_callback(boom)

        await client._handle_control(_UNLINK, AsyncMock())
        await client._leave_task

        assert client._stopping is True


class TestUnlinkAndUninstallTogether:
    """The device removes the agent from the account right after the answer to
    its uninstall order, so the relay's message can arrive during the removal."""

    async def test_an_unlink_does_not_replace_a_removal_that_started(self, client, calls):
        client.start_uninstall(_answer_delivered)
        await client._handle_control(_UNLINK, AsyncMock())
        await client._leave_task

        assert calls == ["uninstall"]
        assert client._stopping is True

    async def test_an_order_after_an_unlink_removes_nothing(self, client, calls):
        await client._handle_control(_UNLINK, AsyncMock())
        client.start_uninstall(_answer_delivered)
        await client._leave_task

        assert calls == ["unlink"]
