"""Tests for the user's own order of their agents.

Covers ``PUT /api/agents/order`` (the answer and ``GET /api/agents`` follow the
saved order, unnamed agents list after the placed ones newest first, IDs the
user does not own are skipped and never touch another account, validation,
auth and admin blocking), the ``agent_order.updated`` push (sent on a change
only, to the owner only, with the whole order), and the runtime
``user_version`` 27 migration. The wire bodies are pinned to the shared
golden fixtures.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from central_server.auth.models import AgentOrderRequest
from central_server.db.database import Database
from central_server.relay.routing import RoutingTable, UserClient

URL = "/api/agents/order"
SUMMARY_KEYS = {
    "agent_id",
    "name",
    "online",
    "created_at",
    "last_seen_at",
    "agent_version",
    "agent_protocol_version",
    "supports_uninstall",
    "supports_device_orders",
    "supports_approval_tickets",
    "strict_mode",
    "supports_uninstall_order",
}

# Resolved from this file, never the CWD.
_FIXTURE_DIR = (
    Path(__file__).resolve().parents[2] / "tests" / "protocol_fixtures" / "dto" / "central"
)


def _golden(name: str) -> dict:
    doc = json.loads((_FIXTURE_DIR / f"{name}.json").read_text(encoding="utf-8"))
    assert doc["type"] == name
    assert doc["cases"], f"{name} has no cases — the golden would assert nothing"
    return doc


def _make_user_client(user_id: str) -> UserClient:
    """Build a UserClient with no real WS — only the send_queue is used."""
    return UserClient(user_id=user_id, device_id="dev-x", websocket=None)  # type: ignore[arg-type]


async def _agents(db: Database, owner: str, *names_and_created: tuple[str, str]) -> list[str]:
    """Register agents with fixed ``created_at`` stamps (a second-resolution
    clock would tie them), returning their IDs in the given order."""
    ids = []
    for name, created_at in names_and_created:
        agent_id, _token = await db.register_agent(name, owner)
        await db.conn.execute(
            "UPDATE agents SET created_at = ? WHERE agent_id = ?", (created_at, agent_id)
        )
        ids.append(agent_id)
    await db.conn.commit()
    return ids


async def _three(app, viewer_user) -> list[str]:
    """Three agents of the viewer; the server's default order is newest first: c, b, a."""
    return await _agents(
        app.state.db,
        viewer_user["id"],
        ("a", "2026-01-01T00:00:00Z"),
        ("b", "2026-01-02T00:00:00Z"),
        ("c", "2026-01-03T00:00:00Z"),
    )


async def _listed(client, headers) -> list[str]:
    resp = await client.get("/api/agents", headers=headers)
    assert resp.status_code == 200
    return [a["agent_id"] for a in resp.json()]


class TestPut:
    async def test_answer_and_list_follow_the_saved_order(
        self, client, app, viewer_user, api_auth_headers
    ):
        a, b, c = await _three(app, viewer_user)
        assert await _listed(client, api_auth_headers) == [c, b, a]

        resp = await client.put(URL, json={"agent_ids": [a, c, b]}, headers=api_auth_headers)

        assert resp.status_code == 200
        body = resp.json()
        assert [x["agent_id"] for x in body] == [a, c, b]
        assert all(set(x) == SUMMARY_KEYS for x in body)
        assert await _listed(client, api_auth_headers) == [a, c, b]

    async def test_a_new_order_replaces_the_whole_previous_one(
        self, client, app, viewer_user, api_auth_headers
    ):
        a, b, c = await _three(app, viewer_user)
        await client.put(URL, json={"agent_ids": [a, b, c]}, headers=api_auth_headers)

        # b keeps no stale position from the first save: unnamed agents list
        # after the placed ones, newest first.
        resp = await client.put(URL, json={"agent_ids": [a]}, headers=api_auth_headers)

        assert [x["agent_id"] for x in resp.json()] == [a, c, b]

    async def test_empty_order_returns_to_newest_first(
        self, client, app, viewer_user, api_auth_headers
    ):
        a, b, c = await _three(app, viewer_user)
        await client.put(URL, json={"agent_ids": [a, b, c]}, headers=api_auth_headers)

        resp = await client.put(URL, json={"agent_ids": []}, headers=api_auth_headers)

        assert resp.status_code == 200
        assert [x["agent_id"] for x in resp.json()] == [c, b, a]

    async def test_agent_paired_after_a_save_lists_last(
        self, client, app, viewer_user, api_auth_headers
    ):
        a, b, c = await _three(app, viewer_user)
        await client.put(URL, json={"agent_ids": [a, b, c]}, headers=api_auth_headers)

        [d] = await _agents(app.state.db, viewer_user["id"], ("d", "2026-01-04T00:00:00Z"))

        assert await _listed(client, api_auth_headers) == [a, b, c, d]

    async def test_ids_of_another_account_are_skipped_and_left_untouched(
        self, client, app, viewer_user, api_auth_headers
    ):
        db: Database = app.state.db
        a, b, c = await _three(app, viewer_user)
        other = await db.create_user(email="other@test.local", password_hash="hash")
        theirs = await _agents(
            db, other, ("x", "2026-01-01T00:00:00Z"), ("y", "2026-01-02T00:00:00Z")
        )
        await db.set_agent_order(other, [theirs[0], theirs[1]])

        resp = await client.put(
            URL, json={"agent_ids": [theirs[1], b, "unknownagent", a]}, headers=api_auth_headers
        )

        assert resp.status_code == 200
        assert [x["agent_id"] for x in resp.json()] == [b, a, c]
        assert [x["agent_id"] for x in await db.list_agents_for_user(other)] == theirs
        cursor = await db.conn.execute(
            "SELECT agent_id, sort_position FROM agents WHERE owner_user_id = ?", (other,)
        )
        assert {row[0]: row[1] for row in await cursor.fetchall()} == {
            theirs[0]: 0,
            theirs[1]: 1,
        }

    @pytest.mark.parametrize(
        "body",
        [
            {"agent_ids": ["abc", "abc"]},
            {"agent_ids": ["bad/id"]},
            {"agent_ids": ["../x"]},
            {"agent_ids": [""]},
            {"agent_ids": ["x" * 65]},
            {"agent_ids": [f"a{i}" for i in range(201)]},
            {"agent_ids": "abc"},
            {},
        ],
    )
    async def test_invalid_body_returns_422_and_keeps_the_order(
        self, client, app, viewer_user, api_auth_headers, body
    ):
        a, b, c = await _three(app, viewer_user)
        await client.put(URL, json={"agent_ids": [a, b, c]}, headers=api_auth_headers)

        resp = await client.put(URL, json=body, headers=api_auth_headers)

        assert resp.status_code == 422
        assert await _listed(client, api_auth_headers) == [a, b, c]

    async def test_largest_allowed_order_is_accepted(self, client, api_auth_headers):
        resp = await client.put(
            URL, json={"agent_ids": [f"a{i}" for i in range(200)]}, headers=api_auth_headers
        )
        assert resp.status_code == 200

    async def test_requires_auth(self, client):
        resp = await client.put(URL, json={"agent_ids": []})
        assert resp.status_code == 401

    async def test_admin_cannot_put(self, client, admin_api_auth_headers):
        resp = await client.put(URL, json={"agent_ids": []}, headers=admin_api_auth_headers)
        assert resp.status_code == 403


class TestBroadcast:
    async def test_change_pushes_the_whole_order_to_every_owner_client(self, app, viewer_user):
        a, b, c = await _three(app, viewer_user)
        routing: RoutingTable = app.state.routing
        client_a = _make_user_client(viewer_user["id"])
        client_b = _make_user_client(viewer_user["id"])
        routing.register_user_client(viewer_user["id"], client_a)
        routing.register_user_client(viewer_user["id"], client_b)

        # Names only a; b and c follow, newest first, and are in the push too.
        await app.state.agent_service.set_agent_order(viewer_user["id"], [a])

        golden_keys = set(_golden("AgentOrderUpdatedPayload")["cases"][0]["wire"])
        for c_ in (client_a, client_b):
            envelope = json.loads(c_.send_queue.get_nowait())
            assert envelope == {"type": "agent_order.updated", "payload": {"agent_ids": [a, c, b]}}
            assert set(envelope["payload"]) == golden_keys

    async def test_save_that_changes_nothing_visible_pushes_nothing(self, app, viewer_user):
        a, b, c = await _three(app, viewer_user)
        c_ = _make_user_client(viewer_user["id"])
        app.state.routing.register_user_client(viewer_user["id"], c_)
        service = app.state.agent_service

        # The default order, saved: the list reads the same, so no push.
        await service.set_agent_order(viewer_user["id"], [c, b, a])
        with pytest.raises(asyncio.QueueEmpty):
            c_.send_queue.get_nowait()

        await service.set_agent_order(viewer_user["id"], [a, b, c])
        c_.send_queue.get_nowait()
        await service.set_agent_order(viewer_user["id"], [a, b, c])
        with pytest.raises(asyncio.QueueEmpty):
            c_.send_queue.get_nowait()

    async def test_does_not_push_to_other_users(self, app, viewer_user):
        a, b, c = await _three(app, viewer_user)
        other = await app.state.db.create_user(email="other@test.local", password_hash="hash")
        owner_client = _make_user_client(viewer_user["id"])
        other_client = _make_user_client(other)
        app.state.routing.register_user_client(viewer_user["id"], owner_client)
        app.state.routing.register_user_client(other, other_client)

        await app.state.agent_service.set_agent_order(viewer_user["id"], [a, b, c])

        assert not owner_client.send_queue.empty()
        with pytest.raises(asyncio.QueueEmpty):
            other_client.send_queue.get_nowait()


class TestDatabase:
    async def test_set_order_leaves_no_open_transaction(self, db: Database):
        owner = await db.create_user(email="owner@test.local", password_hash="h")
        [a] = await _agents(db, owner, ("a", "2026-01-01T00:00:00Z"))

        await db.set_agent_order(owner, [a])

        assert db.conn.in_transaction is False

    async def test_deleted_agent_leaves_a_gap_the_order_skips(self, db: Database):
        owner = await db.create_user(email="owner@test.local", password_hash="h")
        a, b, c = await _agents(
            db,
            owner,
            ("a", "2026-01-01T00:00:00Z"),
            ("b", "2026-01-02T00:00:00Z"),
            ("c", "2026-01-03T00:00:00Z"),
        )
        await db.set_agent_order(owner, [b, a, c])

        await db.delete_agent(a)

        assert [x["agent_id"] for x in await db.list_agents_for_user(owner)] == [b, c]


async def _columns(db: Database) -> list[str]:
    cursor = await db.conn.execute("PRAGMA table_info(agents)")
    return [row[1] for row in await cursor.fetchall()]


class TestMigration:
    async def test_v27_adds_the_column_to_an_existing_db_and_keeps_the_rows(self, tmp_path):
        db_path = str(tmp_path / "pre_v27.db")
        db = Database(db_path)
        await db.connect()
        owner = await db.create_user(email="owner@test.local", password_hash="h")
        a, b = await _agents(db, owner, ("a", "2026-01-01T00:00:00Z"), ("b", "2026-01-02T00:00:00Z"))
        cursor = await db.conn.execute("PRAGMA user_version")
        head = (await cursor.fetchone())[0]
        # Simulate a pre-v27 on-disk schema: rebuild the table without the new
        # column (``DROP COLUMN`` cannot reparse the commented schema) and
        # roll user_version back so reopening replays the v27 block.
        cursor = await db.conn.execute("SELECT sql FROM sqlite_master WHERE name = 'agents'")
        create = (await cursor.fetchone())[0]
        pre_v27 = re.sub(r",\s*(?:--[^\n]*\n\s*)*sort_position\s+INTEGER", "", create)
        pre_v27 = re.sub(r"CREATE TABLE (IF NOT EXISTS )?agents\b", "CREATE TABLE agents_pre", pre_v27)
        assert "sort_position" not in pre_v27
        cols = [c for c in await _columns(db) if c != "sort_position"]
        await db.conn.execute("PRAGMA foreign_keys = OFF")
        await db.conn.execute(pre_v27)
        await db.conn.execute(
            f"INSERT INTO agents_pre ({', '.join(cols)}) SELECT {', '.join(cols)} FROM agents"
        )
        await db.conn.execute("DROP TABLE agents")
        await db.conn.execute("ALTER TABLE agents_pre RENAME TO agents")
        await db.conn.execute("PRAGMA user_version = 26")
        await db.conn.commit()
        assert "sort_position" not in await _columns(db)
        await db.close()

        db = Database(db_path)
        await db.connect()
        cursor = await db.conn.execute("PRAGMA user_version")
        assert (await cursor.fetchone())[0] == head
        assert "sort_position" in await _columns(db)
        # Before any save the old order holds: newest first.
        assert [x["agent_id"] for x in await db.list_agents_for_user(owner)] == [b, a]
        await db.set_agent_order(owner, [a, b])
        await db.close()

        # Idempotent: a second reopen at head keeps the saved order.
        db = Database(db_path)
        await db.connect()
        assert [x["agent_id"] for x in await db.list_agents_for_user(owner)] == [a, b]
        await db.close()


@pytest.mark.parametrize(
    "case",
    [pytest.param(c["wire"], id=c["name"]) for c in _golden("AgentOrderRequest")["cases"]],
)
def test_request_golden_fixture_round_trips_through_the_server_model(case):
    assert AgentOrderRequest.model_validate(case).model_dump(mode="json") == case
