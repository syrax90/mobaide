"""Pins the numbers and verdicts of ``deploy/prod/secure_channel_gate.py``.

The owner releases on gate G2 by what this script prints, and the script runs
only against production, so nothing else checks it: a wrong share or a missed
repeat failure would pass a release that should wait. The database is built
from the relay's own schema, so a renamed column breaks here and not on the
production host. The clock is pinned; nothing touches the network.
"""
from __future__ import annotations

import io
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

from central_server.db.database import _SCHEMA
from central_server.relay.channel_stats import EVENT_OPENED, close_event

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "deploy" / "prod"))

import secure_channel_gate as gate  # noqa: E402

# The 7-day window that ends today, and a day before it.
DAYS = [f"2026-11-{n}" for n in range(16, 23)]
BEFORE_WINDOW = "2026-11-15"
IN_WINDOW_TIME = "2026-11-19T10:00:00+00:00"


class _NoonOfToday(datetime):
    """``datetime`` with the clock stopped at noon UTC of the window's last day."""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 22, 12, tzinfo=tz)


@pytest.fixture(autouse=True)
def _pinned_today(monkeypatch):
    monkeypatch.setattr(gate, "datetime", _NoonOfToday)


def _relay_db(path: Path, *, devices=(), counts=(), daily_table: bool = True) -> Path:
    """A relay database: ``devices`` are (device_id, platform, name, revoked_at,
    last_secure_at, last_plaintext_at), ``counts`` are (day, device_id, event,
    count)."""
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA)
    conn.executemany(
        "INSERT INTO mobile_devices (device_id, user_id, platform, name, created_at, "
        "revoked_at, last_secure_at, last_plaintext_at) "
        "VALUES (?, 'user-1', ?, ?, '2026-01-01T00:00:00+00:00', ?, ?, ?)",
        devices,
    )
    conn.executemany("INSERT INTO secure_channel_daily VALUES (?, ?, ?, ?)", counts)
    if not daily_table:
        conn.execute("DROP TABLE secure_channel_daily")
    conn.commit()
    conn.close()
    return path


def _report(db_path: Path, *, names: bool = False) -> str:
    """What the script prints for a 7-day window, read as it reads production."""
    out = io.StringIO()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        gate.report(conn, 7, names=names, out=out)
    finally:
        conn.close()
    return out.getvalue()


def _line(out: str, start: str) -> str:
    (line,) = [line for line in out.splitlines() if line.strip().startswith(start)]
    return line


def _opened(device_id: str, days: list[str], count: int) -> list[tuple]:
    return [(day, device_id, EVENT_OPENED, count) for day in days]


@pytest.fixture
def rollout_db(tmp_path) -> Path:
    devices = [
        # A device name is the user's text, control sequences included.
        ("android-1", "android", "Pixel of Ann\x1b[2J", None, IN_WINDOW_TIME, None),
        ("android-2", "android", "Old tablet", None, None, IN_WINDOW_TIME),
        ("ios-1", "ios", "iPhone", None, IN_WINDOW_TIME, IN_WINDOW_TIME),
        ("web-1", "web", "Firefox", None, IN_WINDOW_TIME, None),
        ("ios-gone", "ios", "Sold phone", "2026-11-18T00:00:00+00:00",
         IN_WINDOW_TIME, None),
    ]
    counts = [
        *_opened("android-1", DAYS[:4], 100),
        *_opened("ios-1", DAYS[:4], 100),
        *_opened("web-1", DAYS[4:], 50),
        # Handshake failures on two days: a device that fails again and again.
        (DAYS[1], "android-1", close_event(4020), 1),
        (DAYS[3], "android-1", close_event(4020), 1),
        # Other codes on two days, and one handshake failure: not a repeat.
        (DAYS[1], "ios-1", close_event(4027), 1),
        (DAYS[2], "ios-1", close_event(4027), 1),
        (DAYS[5], "web-1", close_event(4020), 1),
        # Before the window: never counted.
        (BEFORE_WINDOW, "android-1", close_event(4020), 500),
    ]
    return _relay_db(tmp_path / "relay.db", devices=devices, counts=counts)


def test_report_gives_the_g2_numbers_and_verdicts(rollout_db):
    out = _report(rollout_db)

    # Active: used either mode in the window and not revoked.
    assert _line(out, "android ").split()[1:5] == ["2", "1", "50.00%", "4"]
    assert _line(out, "ios ").split()[1:5] == ["1", "1", "100.00%", "4"]
    assert _line(out, "web ").split()[1:5] == ["1", "1", "100.00%", "3"]
    assert _line(out, "opened:").strip() == "opened: 950, refused at open (4022 to 4024): 0"
    assert _line(out, "handshake failures (4020):").endswith(": 3 of 950 (0.32%)")
    assert "check the cause" in _line(out, "android-")
    assert "check the cause" not in _line(out, "ios-1 ")
    assert "check the cause" not in _line(out, "web-1 ")
    assert _line(out, "handshake failures under 1%:").endswith("PASS")
    assert "REVIEW" in _line(out, "no device fails again and again:")
    assert _line(out, "encrypted use on 4+ days, android:").endswith("PASS")
    assert _line(out, "encrypted use on 4+ days, ios:").endswith("PASS")
    assert _line(out, "encrypted use on 4+ days, web:").endswith("FAIL")


def test_device_names_show_only_when_asked_and_never_drive_the_terminal(rollout_db):
    assert "Pixel of Ann" not in _report(rollout_db)

    named = _report(rollout_db, names=True)

    assert "Pixel of Ann?[2J" in _line(named, "android-")
    assert "\x1b" not in named


@pytest.mark.parametrize(
    ("opened", "failed", "verdict"),
    [(1000, 9, "PASS"), (100, 1, "FAIL"), (0, 0, "NO DATA")],
    ids=["under 1%", "1% is not under 1%", "no connections"],
)
def test_the_handshake_failure_check_needs_fewer_than_one_percent(
    tmp_path, opened, failed, verdict
):
    devices = [("android-1", "android", "Pixel", None, IN_WINDOW_TIME, None)]
    counts = [(DAYS[0], "android-1", EVENT_OPENED, opened)] if opened else []
    if failed:
        counts.append((DAYS[0], "android-1", close_event(4020), failed))
    db_path = _relay_db(tmp_path / "relay.db", devices=devices, counts=counts)

    out = _report(db_path)

    assert _line(out, "handshake failures under 1%:").endswith(verdict)


@pytest.mark.parametrize(
    "code", [4022, 4023, 4024], ids=["device not enrolled", "pairing refused", "open refused"]
)
def test_opens_refused_after_the_handshake_do_not_lower_the_failure_share(tmp_path, code):
    """A removed device retries its refused open for as long as the app runs.
    Counted as handshakes, 300 such retries would turn 2 failures in 100
    handshakes (2%) into 0.5% and pass the gate."""
    devices = [
        ("android-1", "android", "Pixel", None, IN_WINDOW_TIME, None),
        ("ios-gone", "ios", "Sold phone", f"{BEFORE_WINDOW}T00:00:00+00:00", None, None),
    ]
    counts = [
        (DAYS[0], "android-1", EVENT_OPENED, 100),
        (DAYS[0], "android-1", close_event(4020), 2),
        (DAYS[0], "ios-gone", EVENT_OPENED, 300),
        (DAYS[0], "ios-gone", close_event(code), 300),
    ]
    db_path = _relay_db(tmp_path / "relay.db", devices=devices, counts=counts)

    out = _report(db_path)

    assert _line(out, "opened:").strip() == "opened: 400, refused at open (4022 to 4024): 300"
    assert _line(out, "handshake failures (4020):").endswith(": 2 of 100 (2.00%)")
    assert _line(out, "handshake failures under 1%:").endswith("FAIL")


@pytest.mark.parametrize(
    ("failed", "marked"),
    [(2, False), (3, True)],
    ids=["two on one day", "three on one day"],
)
def test_three_handshake_failures_mark_a_device_even_on_one_day(
    tmp_path, failed, marked
):
    devices = [("android-1", "android", "Pixel", None, IN_WINDOW_TIME, None)]
    counts = [
        (DAYS[0], "android-1", EVENT_OPENED, 1000),
        (DAYS[0], "android-1", close_event(4020), failed),
    ]
    db_path = _relay_db(tmp_path / "relay.db", devices=devices, counts=counts)

    out = _report(db_path)

    assert ("check the cause" in _line(out, "android-")) is marked
    check = _line(out, "no device fails again and again:")
    assert ("REVIEW" in check) is marked
    assert check.endswith("PASS") is not marked


@pytest.mark.parametrize(
    ("opened_on_first_day", "code", "use_days", "verdict"),
    [(2, 4020, "4", "PASS"), (1, 4020, "3", "FAIL"), (1, 4022, "3", "FAIL")],
    ids=[
        "one connection got past the handshake",
        "every handshake failed",
        "every connection came from a device not enrolled",
    ],
)
def test_a_day_of_only_failed_handshakes_is_not_a_day_of_encrypted_use(
    tmp_path, opened_on_first_day, code, use_days, verdict
):
    """A failed handshake still counts as opened: an app that never gets
    through must not pass the "encrypted use on most days" check."""
    devices = [("ios-1", "ios", "iPhone", None, IN_WINDOW_TIME, None)]
    counts = [
        (DAYS[0], "ios-1", EVENT_OPENED, opened_on_first_day),
        (DAYS[0], "ios-1", close_event(code), 1),
        *_opened("ios-1", DAYS[1:4], 1),
    ]
    db_path = _relay_db(tmp_path / "relay.db", devices=devices, counts=counts)

    out = _report(db_path)

    assert _line(out, "ios ").split()[4] == use_days
    assert _line(out, "encrypted use on 4+ days, ios:").endswith(verdict)


def test_a_relay_without_the_counts_gives_no_verdict(tmp_path):
    """Run before the relay release that adds the counts, the script must not
    read the missing table as a week without failures."""
    db_path = _relay_db(
        tmp_path / "relay.db",
        devices=[("android-1", "android", "Pixel", None, IN_WINDOW_TIME, None)],
        daily_table=False,
    )

    out = _report(db_path)

    assert "no secure channel counts yet" in out
    assert "PASS" not in out
    assert "FAIL" not in out
