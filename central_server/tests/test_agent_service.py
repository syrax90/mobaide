"""Unit tests for agents/service.py — AgentService business logic.

Covers the service layer independently from HTTP, focusing on:
- Ownership enforcement (reregister, delete)
- Routing table cleanup on agent deletion (online agent disconnect, mobile client close)
- Online status enrichment in list
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from central_server.agents.service import AgentService
from central_server.db.database import Database
from central_server.relay.envelope import CH_CONTROL, decode
from central_server.relay.routing import MobileClient, RoutingTable


@pytest.fixture
async def db(tmp_path) -> Database:
    database = Database(str(tmp_path / "svc_test.db"))
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
def routing() -> RoutingTable:
    return RoutingTable()


@pytest.fixture
def service(db, routing) -> AgentService:
    return AgentService(db, routing)


async def _create_owner(db: Database) -> str:
    return await db.create_user(email="owner@test.local", password_hash="h")


class TestListUserAgents:
    async def test_list_enriches_online_status(self, service, db, routing):
        owner = await _create_owner(db)
        agent_id_1, _ = await service.create_agent("online-agent", owner)
        agent_id_2, _ = await service.create_agent("offline-agent", owner)

        # Register only the first agent as online
        ws = MagicMock()
        routing.register_agent(agent_id_1, ws)

        agents = await service.list_user_agents(owner)
        assert len(agents) == 2
        by_id = {a["agent_id"]: a for a in agents}
        assert by_id[agent_id_1]["online"] is True
        assert by_id[agent_id_2]["online"] is False


class TestReregisterAgent:
    async def test_reregister_non_owner_raises(self, service, db, routing):
        owner = await _create_owner(db)
        other = await db.create_user(email="other@test.local", password_hash="h")
        agent_id, _ = await service.create_agent("agent", owner)
        agent_ws = MagicMock()
        agent_ws.send_text = AsyncMock()
        agent_ws.close = AsyncMock()
        routing.register_agent(agent_id, agent_ws)

        with pytest.raises(ValueError, match="Not the owner"):
            await service.reregister_agent(agent_id, other)

        # Another user cannot take the owner's agent offline.
        assert routing.is_agent_online(agent_id) is True
        agent_ws.close.assert_not_awaited()

    async def test_reregister_drops_the_tunnel_of_the_old_token(
        self, service, db, routing
    ):
        """The old token stops working at once, also for the tunnel it opened.

        4012, not 4010: the agent is expected back with the new token, and
        the paired mobile sockets must keep reconnecting.
        """
        owner = await _create_owner(db)
        agent_id, old_token = await service.create_agent("online-agent", owner)
        agent_ws = MagicMock()
        agent_ws.send_text = AsyncMock()
        agent_ws.close = AsyncMock()
        routing.register_agent(agent_id, agent_ws)
        mobile_ws = MagicMock()
        mobile_ws.send_text = AsyncMock()
        mobile_ws.close = AsyncMock()
        routing.register_mobile(
            agent_id,
            "session_io:s1",
            MobileClient(device_id="dev-1", websocket=mobile_ws),
        )

        new_token = await service.reregister_agent(agent_id, owner)

        assert routing.is_agent_online(agent_id) is False
        agent_ws.close.assert_awaited_once_with(
            code=4012, reason="credentials_rotated"
        )
        mobile_ws.close.assert_awaited_once_with(
            code=4012, reason="credentials_rotated"
        )
        assert await db.verify_agent_token(agent_id, old_token) is False
        assert await db.verify_agent_token(agent_id, new_token) is True


class TestDeleteAgent:
    async def test_delete_non_owner_raises(self, service, db):
        owner = await _create_owner(db)
        other = await db.create_user(email="other@test.local", password_hash="h")
        agent_id, _ = await service.create_agent("agent", owner)
        with pytest.raises(ValueError, match="Not the owner"):
            await service.delete_agent(agent_id, other)

    async def test_delete_disconnects_online_agent(self, service, db, routing):
        """Deleting an online agent unregisters it and closes paired mobile WSs."""
        owner = await _create_owner(db)
        agent_id, _ = await service.create_agent("online-agent", owner)

        agent_ws = MagicMock()
        agent_ws.send_text = AsyncMock()
        agent_ws.close = AsyncMock()
        routing.register_agent(agent_id, agent_ws)

        mobile_ws = MagicMock()
        mobile_ws.send_text = AsyncMock()
        mobile_ws.close = AsyncMock()
        mobile_client = MobileClient(device_id="dev-1", websocket=mobile_ws)
        routing.register_mobile(agent_id, "session_io:s1", mobile_client)

        await service.delete_agent(agent_id, owner)

        assert routing.is_agent_online(agent_id) is False
        mobile_ws.close.assert_awaited_once_with(code=4010, reason="admin_revoked")
        agent_ws.close.assert_awaited_once_with(code=4010, reason="admin_revoked")
        assert await db.get_agent(agent_id) is None

    async def test_delete_as_admin_bypasses_ownership(self, service, db):
        """``as_admin=True`` skips the ownership check so the dashboard
        can revoke any agent regardless of owner.
        """
        owner = await _create_owner(db)
        agent_id, _ = await service.create_agent("agent", owner)
        admin_user_id = "admin-acting-user-id"

        # Admin (different user, not the owner) deletes the agent without raising.
        await service.delete_agent(agent_id, admin_user_id, as_admin=True)
        assert await db.get_agent(agent_id) is None


def _fake_ws() -> MagicMock:
    ws = MagicMock()
    ws.send_bytes = AsyncMock()
    ws.send_text = AsyncMock()
    ws.close = AsyncMock()
    return ws


class TestDeleteAgentUninstall:
    """An agent of proto-v9 only leaves the account on ``agent_uninstall``, so
    every deletion sends it one. An older agent deletes itself from its host,
    so it gets one only when its owner asked for that."""

    @pytest.mark.parametrize(
        ("last_version", "uninstall", "collected_by"),
        [
            (8, True, [8, 9]),
            (8, False, [9]),
            (9, False, [9]),
            (9, True, [8, 9]),
            (None, False, [9]),
        ],
        ids=[
            "v8 with the option", "v8", "v9", "v9 with the option", "never connected",
        ],
    )
    async def test_which_offline_agent_collects_the_message_at_its_next_connect(
        self, service, db, last_version, uninstall, collected_by
    ):
        owner = await _create_owner(db)
        agent_id, raw_token = await service.create_agent("offline", owner)
        if last_version is not None:
            await db.update_agent_handshake_info(agent_id, "1.0.0", last_version)

        await service.delete_agent(agent_id, owner, uninstall=uninstall)

        assert await db.get_agent(agent_id) is None
        assert [
            version for version in (8, 9)
            if await db.match_uninstall_request(agent_id, raw_token, version)
        ] == collected_by

    async def test_a_v9_agent_that_went_back_to_v8_before_the_deletion_gets_nothing(
        self, service, db
    ):
        owner = await _create_owner(db)
        agent_id, raw_token = await service.create_agent("rolled-back", owner)
        for version in (9, 8):
            await db.update_agent_handshake_info(agent_id, "1.0.0", version)

        await service.delete_agent(agent_id, owner)

        assert await db.match_uninstall_request(agent_id, raw_token, 8) is False

    async def test_an_administrator_unlinks_a_v9_agent_too(self, service, db):
        owner = await _create_owner(db)
        agent_id, raw_token = await service.create_agent("agent", owner)
        await db.update_agent_handshake_info(agent_id, "1.0.0", 9)

        await service.delete_agent(agent_id, "admin-user", as_admin=True)

        assert await db.match_uninstall_request(agent_id, raw_token, 9) is True

    async def test_non_owner_cannot_record_an_uninstall_request(
        self, service, db
    ):
        owner = await _create_owner(db)
        other = await db.create_user(email="other@test.local", password_hash="h")
        agent_id, raw_token = await service.create_agent("agent", owner)

        with pytest.raises(ValueError, match="Not the owner"):
            await service.delete_agent(agent_id, other, uninstall=True)

        assert await db.get_agent(agent_id) is not None
        assert await db.match_uninstall_request(agent_id, raw_token, 9) is False

    @pytest.mark.parametrize(
        ("version", "uninstall"), [(8, True), (9, False)], ids=["v8 with the option", "v9"]
    )
    async def test_online_agent_gets_the_control_frame_and_its_own_reason(
        self, service, db, routing, version, uninstall
    ):
        owner = await _create_owner(db)
        agent_id, raw_token = await service.create_agent("online", owner)
        await db.update_agent_handshake_info(agent_id, "1.0.0", version)
        agent_ws, mobile_ws = _fake_ws(), _fake_ws()
        routing.register_agent(agent_id, agent_ws).protocol_version = version
        routing.register_mobile(
            agent_id,
            "session_io:s1",
            MobileClient(device_id="dev-1", websocket=mobile_ws),
        )

        await service.delete_agent(agent_id, owner, uninstall=uninstall)

        agent_ws.send_bytes.assert_awaited_once()
        channel, _, payload = decode(agent_ws.send_bytes.await_args.args[0])
        assert channel == CH_CONTROL
        assert json.loads(payload) == {"type": "agent_uninstall"}
        agent_ws.close.assert_awaited_once_with(
            code=4010, reason="agent_uninstalled"
        )
        mobile_ws.close.assert_awaited_once_with(code=4010, reason="admin_revoked")
        # Recorded too, so a frame lost to a crash is retried at re-auth.
        assert await db.match_uninstall_request(agent_id, raw_token, version) is True
        assert await db.get_agent(agent_id) is None

    @pytest.mark.parametrize("stored_version", [8, 9])
    async def test_an_online_v8_agent_that_stays_installed_gets_no_control_frame(
        self, service, db, routing, stored_version
    ):
        """The live tunnel decides: the stored version can still be the one of
        the release that the agent rolled back from."""
        owner = await _create_owner(db)
        agent_id, _ = await service.create_agent("online", owner)
        await db.update_agent_handshake_info(agent_id, "1.0.0", stored_version)
        agent_ws = _fake_ws()
        routing.register_agent(agent_id, agent_ws).protocol_version = 8

        await service.delete_agent(agent_id, owner)

        agent_ws.send_bytes.assert_not_awaited()
        agent_ws.close.assert_awaited_once_with(code=4010, reason="admin_revoked")
