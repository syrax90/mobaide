"""Secure and plaintext connection counts for the rollout gates of the secure channel."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from central_server.db.database import Database
from central_server.relay import channel_stats
from central_server.relay.channel_stats import (
    MODE_PLAINTEXT,
    MODE_SECURE,
    channel_connection_counts,
    note_channel_use,
)
from central_server.relay.routing import RoutingTable

AGENT = "agent-1"
DEVICE = "device-1"


@pytest.fixture(autouse=True)
def _reset_counts():
    channel_stats.reset_for_tests()
    yield
    channel_stats.reset_for_tests()


@pytest.fixture
async def stats_app(db: Database):
    user_id = await db.create_user(email="owner@test.local", password_hash="hash")
    await db.upsert_mobile_device(DEVICE, user_id, "Phone", "ios")
    routing = RoutingTable()
    routing.register_agent(AGENT, MagicMock()).agent_version = "2.3.0"
    return SimpleNamespace(state=SimpleNamespace(db=db, routing=routing))


async def _recorded() -> None:
    await asyncio.gather(*list(channel_stats._tasks))


async def _device_times(db: Database) -> tuple[str | None, str | None]:
    cursor = await db.conn.execute(
        "SELECT last_secure_at, last_plaintext_at FROM mobile_devices "
        "WHERE device_id = ?",
        (DEVICE,),
    )
    row = await cursor.fetchone()
    return row["last_secure_at"], row["last_plaintext_at"]


class TestNoteChannelUse:
    async def test_a_secure_connection_counts_and_stamps_only_the_secure_time(
        self, stats_app, db
    ):
        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        await _recorded()

        assert channel_connection_counts() == {"secure|2.3.0|ios": 1}
        last_secure_at, last_plaintext_at = await _device_times(db)
        assert last_secure_at is not None
        assert last_plaintext_at is None

    async def test_a_proxy_request_stamps_the_plaintext_time_without_a_count(
        self, stats_app, db
    ):
        note_channel_use(stats_app, AGENT, DEVICE, MODE_PLAINTEXT, count=False)
        await _recorded()

        assert channel_connection_counts() == {}
        last_secure_at, last_plaintext_at = await _device_times(db)
        assert last_secure_at is None
        assert last_plaintext_at is not None

    async def test_each_connection_counts_but_the_row_is_written_once_in_the_window(
        self, stats_app, db
    ):
        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        await _recorded()
        await db.conn.execute("UPDATE mobile_devices SET last_secure_at = NULL")
        await db.conn.commit()

        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        note_channel_use(stats_app, AGENT, DEVICE, MODE_PLAINTEXT)
        await _recorded()

        assert channel_connection_counts() == {
            "secure|2.3.0|ios": 2,
            "plaintext|2.3.0|ios": 1,
        }
        last_secure_at, last_plaintext_at = await _device_times(db)
        assert last_secure_at is None
        assert last_plaintext_at is not None

    async def test_a_count_key_keeps_its_three_fields_whatever_the_agent_reports(
        self, stats_app
    ):
        stats_app.state.routing.get_agent(AGENT).agent_version = "9.9|x y\n"
        note_channel_use(stats_app, AGENT, "device-without-a-row", MODE_SECURE)
        note_channel_use(stats_app, "agent-offline", DEVICE, MODE_PLAINTEXT)
        await _recorded()

        assert channel_connection_counts() == {
            "secure|9.9xy|unknown": 1,
            "plaintext|unknown|ios": 1,
        }


    async def test_many_version_texts_cannot_grow_the_counts_without_limit(
        self, stats_app, monkeypatch
    ):
        monkeypatch.setattr(channel_stats, "_MAX_COUNTER_KEYS", 1)
        conn = stats_app.state.routing.get_agent(AGENT)

        for version in ("2.3.0", "made-up-1", "made-up-2", "2.3.0"):
            conn.agent_version = version
            note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
            await _recorded()

        assert channel_connection_counts() == {
            "secure|2.3.0|ios": 2,
            "secure|other|ios": 2,
        }


class TestMigration:
    async def test_v25_adds_the_channel_times_to_an_existing_db(self, tmp_path):
        db_path = str(tmp_path / "pre_v25.db")
        db = Database(db_path)
        await db.connect()
        user_id = await db.create_user(email="owner@test.local", password_hash="h")
        await db.upsert_mobile_device(DEVICE, user_id, "Phone", "android")
        cursor = await db.conn.execute("PRAGMA user_version")
        head = (await cursor.fetchone())[0]
        # Simulate a pre-v25 on-disk schema: rebuild the table without the new
        # columns (SQLite cannot drop the last one: a comment sits before it)
        # and roll user_version back so reopening replays the v25 block.
        cursor = await db.conn.execute("PRAGMA table_info(mobile_devices)")
        kept = ", ".join(
            row[1]
            for row in await cursor.fetchall()
            if row[1] not in ("last_secure_at", "last_plaintext_at")
        )
        await db.conn.execute(
            f"CREATE TABLE devices_v24 AS SELECT {kept} FROM mobile_devices"
        )
        await db.conn.execute("DROP TABLE mobile_devices")
        await db.conn.execute("ALTER TABLE devices_v24 RENAME TO mobile_devices")
        await db.conn.execute("PRAGMA user_version = 24")
        await db.conn.commit()
        await db.close()

        db = Database(db_path)
        await db.connect()
        cursor = await db.conn.execute("PRAGMA user_version")
        assert (await cursor.fetchone())[0] == head
        assert head >= 25
        assert await db.get_mobile_device_platform(DEVICE) == "android"
        await db.touch_mobile_device_channel(DEVICE, secure=True)
        await db.close()

        # Idempotent: a second reopen at head keeps the value.
        db = Database(db_path)
        await db.connect()
        last_secure_at, last_plaintext_at = await _device_times(db)
        assert last_secure_at is not None
        assert last_plaintext_at is None
        await db.close()
