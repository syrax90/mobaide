"""Print the numbers of gate G2 of the secure channel rollout. It only reads.

Run it inside the relay container, against the database that the relay uses:

    ssh mobaide "docker exec -i mobaide-central-server python - --days 7" \
        < deploy/prod/secure_channel_gate.py

The rule of gate G2, checked over the window:

* Fewer than 1% of handshakes fail (close code 4020). An open that the agent
  refused (4022 to 4024) is not counted: a removed device retries 4022 for as
  long as the app runs. 4024 also ends a connection before the handshake
  (agent busy, no usable key store) or after a fault of the agent during the
  handshake, so a rise in "ended with 4024" needs a look at the agent.
* No device fails again and again without a known cause. The script lists
  each device with failures and marks one with handshake failures on two or
  more days, or three or more in all; the owner decides on the cause.
* Android, iOS and the web each have encrypted use on most days of the window.
* The Android and iOS releases are live for the whole window. The database
  does not know this, so the script only reminds.

The script prints numbers and a word per check. It changes nothing, and it
prints no account, no content and (without --names) no device name.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLATFORMS = ("android", "ios", "web")
HANDSHAKE_FAILED = 4020
# The agent refused the open: after the handshake (4022 to 4024), or for 4024
# also before it or after its own fault. None is a handshake that the device
# got wrong, and a removed device retries 4022 for as long as the app runs, so
# they stay out of the base of the failure share.
REFUSED_AT_OPEN = frozenset({4022, 4023, 4024})
# Codes that end a connection before the agent accepts its open request, so
# no request went through it.
NOT_USED_CODES = frozenset({HANDSHAKE_FAILED}) | REFUSED_AT_OPEN
CODE_NAMES = {
    4020: "handshake failed",
    4021: "record not valid",
    4022: "device not enrolled",
    4023: "pairing refused",
    4024: "open refused",
    4025: "queue full",
    4026: "secure channel required",
    4027: "timeout",
}
MAX_FAILURE_SHARE = 0.01
DEFAULT_DB = "/app/data/central_server.db"


def _platform(value: object) -> str:
    text = str(value or "").lower()
    return text if text in PLATFORMS else "unknown"


def _code(event: str) -> int | None:
    if not event.startswith("close_"):
        return None
    try:
        return int(event[len("close_"):])
    except ValueError:
        return None


def _printable(text: str) -> str:
    """A device name is the user's text: no control character reaches the terminal."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def _share(part: int, whole: int) -> str:
    return f"{100.0 * part / whole:.2f}%" if whole else "-"


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def report(conn: sqlite3.Connection, days: int, *, names: bool, out=sys.stdout) -> None:
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    since = first.isoformat()
    window = [(first + timedelta(days=i)).isoformat() for i in range(days)]
    print(f"Secure channel gate G2: {since} to {today.isoformat()} (UTC, {days} days, "
          "today is not complete)", file=out)
    print("", file=out)

    if not _has_column(conn, "mobile_devices", "last_secure_at") or not _has_table(
        conn, "secure_channel_daily"
    ):
        print("This relay has no secure channel counts yet. Deploy the relay "
              "release that adds them, then run this again.", file=out)
        return

    active: Counter[str] = Counter()
    encrypted: Counter[str] = Counter()
    for platform, last_secure, _last_plaintext in conn.execute(
        "SELECT platform, last_secure_at, last_plaintext_at FROM mobile_devices "
        "WHERE revoked_at IS NULL AND (last_secure_at >= ? OR last_plaintext_at >= ?)",
        (since, since),
    ):
        key = _platform(platform)
        active[key] += 1
        if last_secure and last_secure >= since:
            encrypted[key] += 1

    opened: Counter[str] = Counter()
    closes: Counter[tuple[str, int]] = Counter()
    per_day_opened: Counter[str] = Counter()
    per_day_closes: dict[str, Counter[int]] = defaultdict(Counter)
    # (platform, day) -> [opened, ended before use]: a day counts as a day of
    # encrypted use only when some connection got past the handshake and the
    # open request.
    platform_day: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    device_failures: dict[str, Counter[int]] = defaultdict(Counter)
    device_failure_days: dict[str, set[str]] = defaultdict(set)
    device_handshake_days: dict[str, set[str]] = defaultdict(set)
    device_info: dict[str, tuple[str, str]] = {}
    for day, device_id, event, count, platform, name in conn.execute(
        "SELECT d.day, d.device_id, d.event, d.count, m.platform, m.name "
        "FROM secure_channel_daily d "
        "LEFT JOIN mobile_devices m ON m.device_id = d.device_id "
        "WHERE d.day >= ?",
        (since,),
    ):
        key = _platform(platform)
        device_info[device_id] = (key, _printable(str(name or "")))
        if event == "opened":
            opened[key] += count
            per_day_opened[day] += count
            platform_day[(key, day)][0] += count
            continue
        code = _code(event)
        if code is None:
            continue
        closes[(key, code)] += count
        per_day_closes[day][code] += count
        device_failures[device_id][code] += count
        device_failure_days[device_id].add(day)
        if code == HANDSHAKE_FAILED and count > 0:
            device_handshake_days[device_id].add(day)
        if code in NOT_USED_CODES:
            platform_day[(key, day)][1] += count

    use_days: dict[str, set[str]] = defaultdict(set)
    for (key, day), (day_opened, day_not_used) in platform_day.items():
        if day_opened > day_not_used:
            use_days[key].add(day)

    print("Devices that used the relay in the window", file=out)
    print(f"  {'platform':<9}{'active':>8}{'encrypted':>11}{'share':>9}"
          f"{'days with encrypted use':>26}", file=out)
    for key in (*PLATFORMS, "unknown"):
        if not active[key] and not opened[key]:
            continue
        print(f"  {key:<9}{active[key]:>8}{encrypted[key]:>11}"
              f"{_share(encrypted[key], active[key]):>9}"
              f"{len(use_days[key]):>21} of {days}", file=out)
    print("", file=out)

    total_opened = sum(opened.values())
    total_failed = sum(n for (_, code), n in closes.items() if code == HANDSHAKE_FAILED)
    total_refused = sum(n for (_, code), n in closes.items() if code in REFUSED_AT_OPEN)
    handshakes = max(total_opened - total_refused, 0)
    print("Secure connections", file=out)
    print(f"  opened: {total_opened}, refused at open (4022 to 4024): {total_refused}",
          file=out)
    print(f"  handshake failures (4020): {total_failed} of {handshakes} "
          f"({_share(total_failed, handshakes)})", file=out)
    other_codes = sorted({code for (_, code) in closes if code != HANDSHAKE_FAILED})
    for code in other_codes:
        count = sum(n for (_, c), n in closes.items() if c == code)
        print(f"  ended with {code} ({CODE_NAMES.get(code, 'other')}): {count}", file=out)
    print("", file=out)

    print("Per day (a rise shows here)", file=out)
    print(f"  {'day':<12}{'opened':>8}{'4020':>7}{'other codes':>13}", file=out)
    for day in window:
        day_closes = per_day_closes.get(day, Counter())
        other = sum(n for code, n in day_closes.items() if code != HANDSHAKE_FAILED)
        print(f"  {day:<12}{per_day_opened[day]:>8}{day_closes[HANDSHAKE_FAILED]:>7}"
              f"{other:>13}", file=out)
    print("", file=out)

    repeated: list[str] = []
    if device_failures:
        print("Devices with secure channel failures", file=out)
        ranked = sorted(device_failures, key=lambda d: -sum(device_failures[d].values()))
        for device_id in ranked:
            platform, name = device_info.get(device_id, ("unknown", ""))
            codes = ", ".join(
                f"{code} x{n}" for code, n in sorted(device_failures[device_id].items())
            )
            on_days = len(device_failure_days[device_id])
            label = f"{device_id[:8]} ({platform}{', ' + name if names and name else ''})"
            mark = ""
            handshake_failures = device_failures[device_id][HANDSHAKE_FAILED]
            if len(device_handshake_days[device_id]) > 1 or handshake_failures >= 3:
                repeated.append(device_id)
                mark = "  <- check the cause"
            print(f"  {label}: {codes}; on {on_days} day(s){mark}", file=out)
        print("", file=out)

    most_days = days // 2 + 1
    print("Checks", file=out)
    if handshakes == 0:
        print("  handshake failures under 1%: NO DATA", file=out)
    else:
        ok = total_failed / handshakes < MAX_FAILURE_SHARE
        print(f"  handshake failures under 1%: {'PASS' if ok else 'FAIL'}", file=out)
    print("  no device fails again and again: "
          + ("REVIEW the marked devices" if repeated else "PASS"), file=out)
    for key in PLATFORMS:
        ok = len(use_days[key]) >= most_days
        print(f"  encrypted use on {most_days}+ days, {key}: {'PASS' if ok else 'FAIL'}",
              file=out)
    print("  Android and iOS releases live for the whole window: check the stores",
          file=out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--days", type=int, default=7, help="window length (default 7)")
    parser.add_argument("--db", default=os.environ.get("DB_PATH") or DEFAULT_DB,
                        help=f"relay database (default: $DB_PATH, else {DEFAULT_DB})")
    parser.add_argument("--names", action="store_true",
                        help="show the device names in the list of failures")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be 1 or more")
    conn = sqlite3.connect(Path(args.db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        report(conn, args.days, names=args.names)
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
