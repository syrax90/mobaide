"""Secure and plaintext connection counts for the rollout gates of the secure channel."""
from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from starlette.testclient import TestClient

from central_server import app as app_module
from central_server.db.database import Database
from central_server.relay import channel_stats
from central_server.relay.channel_stats import (
    MODE_PLAINTEXT,
    MODE_SECURE,
    channel_connection_counts,
    flush_daily_counts,
    note_channel_use,
    note_secure_close,
    secure_close_counts,
)
from central_server.relay.routing import RoutingTable

AGENT = "agent-1"
DEVICE = "device-1"

DAY = "2026-11-22"
# Daily counts are kept 35 days: the oldest day kept on DAY, and the one before.
OLDEST_KEPT_DAY = "2026-10-18"
EXPIRED_DAY = "2026-10-17"


class _NoonOfDay(datetime):
    """``datetime`` with the clock stopped at noon UTC of ``DAY``."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 22, 12, tzinfo=tz)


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


async def _daily_rows(db: Database) -> dict[tuple[str, str, str], int]:
    cursor = await db.conn.execute(
        "SELECT day, device_id, event, count FROM secure_channel_daily"
    )
    return {
        (row["day"], row["device_id"], row["event"]): row["count"]
        for row in await cursor.fetchall()
    }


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


class TestDailyCounts:
    """Gate G2 reads, per device and day, how many secure connections opened
    and how many ended with each secure channel close code."""

    @pytest.fixture(autouse=True)
    def _pinned_day(self, monkeypatch):
        monkeypatch.setattr(channel_stats, "datetime", _NoonOfDay)

    async def test_only_secure_channel_close_codes_count(self, stats_app, db):
        """A normal close or a lost network says nothing about the channel."""
        for code in (4020, 4020, 4027, 4019, 4028, 1000, 1006, 1009):
            note_secure_close(stats_app, DEVICE, code)
        await _recorded()
        await flush_daily_counts(db)

        assert secure_close_counts() == {"4020|ios": 2, "4027|ios": 1}
        assert await _daily_rows(db) == {
            (DAY, DEVICE, "close_4020"): 2,
            (DAY, DEVICE, "close_4027"): 1,
        }

    async def test_each_secure_connection_opens_once_and_flushes_add_up(
        self, stats_app, db
    ):
        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        note_channel_use(stats_app, AGENT, DEVICE, MODE_PLAINTEXT)
        note_channel_use(stats_app, AGENT, DEVICE, MODE_PLAINTEXT, count=False)
        note_secure_close(stats_app, DEVICE, 4020)
        await _recorded()
        assert await flush_daily_counts(db) == 2

        # Inside the window that skips the device row: the count still adds.
        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        await _recorded()
        assert await flush_daily_counts(db) == 1
        assert await flush_daily_counts(db) == 0

        assert await _daily_rows(db) == {
            (DAY, DEVICE, "opened"): 2,
            (DAY, DEVICE, "close_4020"): 1,
        }

    async def test_the_counts_held_in_memory_cannot_grow_without_limit(
        self, stats_app, db, monkeypatch
    ):
        monkeypatch.setattr(channel_stats, "_DAILY_PENDING_CAP", 1)

        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        note_channel_use(stats_app, AGENT, "device-2", MODE_SECURE)
        note_secure_close(stats_app, DEVICE, 4020)
        note_channel_use(stats_app, AGENT, DEVICE, MODE_SECURE)
        await _recorded()
        await flush_daily_counts(db)

        assert await _daily_rows(db) == {(DAY, DEVICE, "opened"): 2}


class TestDailyRetention:
    """The privacy policy promises 35 days, and the counts of a device go with
    the device."""

    KEPT = {
        (OLDEST_KEPT_DAY, DEVICE, "opened"): 4,
        (DAY, DEVICE, "close_4020"): 1,
    }

    @pytest.fixture(autouse=True)
    def _pinned_day(self, monkeypatch):
        monkeypatch.setattr(channel_stats, "datetime", _NoonOfDay)

    @staticmethod
    async def _seed(db: Database) -> None:
        user_id = await db.create_user(email="owner@test.local", password_hash="h")
        await db.upsert_mobile_device(DEVICE, user_id, "Phone", "ios")
        await db.add_secure_channel_daily_counts([
            (EXPIRED_DAY, DEVICE, "opened", 3),
            (OLDEST_KEPT_DAY, DEVICE, "opened", 4),
            (DAY, DEVICE, "close_4020", 1),
            (DAY, "removed-device", "opened", 5),
        ])

    async def test_startup_drops_expired_days_and_removed_devices(self, config):
        """The hourly sweep is an hour away after a restart: a server that was
        down past the 35-day line must not keep the rows that long."""
        db = Database(config.db_path)
        await db.connect()
        try:
            await self._seed(db)
        finally:
            await db.close()

        # TestClient as a context manager runs the real lifespan.
        with TestClient(app_module.create_app(config=config)):
            pass

        db = Database(config.db_path)
        await db.connect()
        try:
            assert await _daily_rows(db) == self.KEPT
        finally:
            await db.close()

    async def test_hourly_sweep_drops_expired_days_and_removed_devices(
        self, db, monkeypatch
    ):
        await self._seed(db)
        sleeps = 0

        # One pass of the loop: the first sleep returns, the second ends it.
        async def one_pass(_seconds: float) -> None:
            nonlocal sleeps
            sleeps += 1
            if sleeps > 1:
                raise asyncio.CancelledError

        monkeypatch.setattr(app_module.asyncio, "sleep", one_pass)

        with pytest.raises(asyncio.CancelledError):
            await app_module._retention_purge_loop(db)

        assert await _daily_rows(db) == self.KEPT

    async def test_account_deletion_drops_the_counts_of_its_devices_at_once(
        self, db
    ):
        owner = await db.create_user(email="owner@test.local", password_hash="h")
        survivor = await db.create_user(email="other@test.local", password_hash="h")
        await db.upsert_mobile_device(DEVICE, owner, "Phone", "ios")
        await db.upsert_mobile_device("device-2", survivor, "Tablet", "android")
        await db.add_secure_channel_daily_counts([
            (DAY, DEVICE, "opened", 3),
            (DAY, DEVICE, "close_4020", 1),
            (DAY, "device-2", "opened", 2),
        ])

        await db.delete_user(owner)

        # No sweep ran: the rows went with the account, not an hour later.
        assert await _daily_rows(db) == {(DAY, "device-2", "opened"): 2}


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

    async def test_v26_adds_the_daily_counts_to_an_existing_db(self, tmp_path):
        db_path = str(tmp_path / "pre_v26.db")
        db = Database(db_path)
        await db.connect()
        cursor = await db.conn.execute("PRAGMA user_version")
        head = (await cursor.fetchone())[0]
        # Simulate a pre-v26 on-disk schema: drop the new table and roll
        # user_version back so reopening replays the v26 block.
        await db.conn.execute("DROP TABLE secure_channel_daily")
        await db.conn.execute("PRAGMA user_version = 25")
        await db.conn.commit()
        await db.close()

        db = Database(db_path)
        await db.connect()
        try:
            cursor = await db.conn.execute("PRAGMA user_version")
            assert (await cursor.fetchone())[0] == head
            assert head >= 26
            await db.add_secure_channel_daily_counts([(DAY, DEVICE, "opened", 2)])
        finally:
            await db.close()

        # Idempotent: a second reopen at head keeps the rows, and a later
        # write adds to them.
        db = Database(db_path)
        await db.connect()
        try:
            await db.add_secure_channel_daily_counts([(DAY, DEVICE, "opened", 1)])
            assert await _daily_rows(db) == {(DAY, DEVICE, "opened"): 3}
        finally:
            await db.close()
