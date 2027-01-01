"""What the agent keeps on disk for the secure channel.

Owner-only files in ``<state prefix>/secure_channel/``, outside the
release folders, so an update and a reinstall keep them and an uninstall
deletes them:

* ``agent_key.json`` — the agent's long-term X25519 key pair.
* ``devices.json`` — the device list. This list is the authority on which
  device may talk to the agent; the relay cannot change it. It also keeps
  removal records, so a late add order cannot bring a removed device back.
* ``pairing_secrets.json`` — the hash and the expiry of each pairing secret
  that a QR on this computer showed. Never the secret itself.
* ``settings.json`` — the browser setting and the agent mode. A key
  replacement keeps it. Only the command at the computer writes "compatible".

The running agent and the commands at the computer are different processes.
They share these files: every change takes a file lock and writes atomically,
and a reader loads a file again when it changed on disk.

A file that exists but cannot be read is an error, never "no key": a new key
in place of the old one would lock out every paired device without a word.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, TypeGuard

from mobaide.agent._env_writer import atomic_write, restrict_perms
from mobaide.voice.locking import FileLock

from .channel import DEVICE_PLATFORMS, clean_device_name
from .noise import DH_LEN, KeyPair

DIR_NAME = "secure_channel"
AGENT_KEY_FILE = "agent_key.json"
DEVICES_FILE = "devices.json"
PAIRING_SECRETS_FILE = "pairing_secrets.json"
SETTINGS_FILE = "settings.json"
_LOCK_FILE = ".lock"

PAIRING_SECRET_LEN = 32
# The device claims at the relay first and connects to the agent after that.
PAIRING_SECRET_GRACE_SECONDS = 120
# The relay supplies the expiry of a pairing QR. It must not be able to keep
# a secret alive for longer than a pairing takes.
MAX_PAIRING_SECRET_LIFETIME_SECONDS = 15 * 60
MAX_PAIRING_SECRETS = 16
MAX_DEVICES = 64
# A queued add order can reach the agent after a removal of the same device.
# A removal record outlives every queue entry (30 days) by one day.
REMOVAL_KEEP_SECONDS = 31 * 24 * 3600
MAX_REMOVALS = 512
# A device opens several connections each minute; the time on disk need not
# follow each one.
LAST_SEEN_WRITE_INTERVAL_SECONDS = 300

ADDED_BY_PAIRING = "pairing"
ADDED_BY_APPROVAL = "approval"
MODE_COMPATIBLE = "compatible"
MODE_STRICT = "strict"

_HEX_KEY = re.compile(r"\A[0-9a-f]{64}\Z")
DEVICE_ID_PATTERN = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
_LOCK_WAIT_SECONDS = 10.0


class SecureStoreError(Exception):
    """A secure channel file exists but cannot be used."""


class DeviceListFull(SecureStoreError):
    """The device list has ``MAX_DEVICES`` records."""


class DeviceRemovedLater(Exception):
    """An add order is not newer than a removal of the same device."""


def secure_channel_dir(state_prefix: Path) -> Path:
    return Path(state_prefix) / DIR_NAME


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_hex_key(value: object) -> TypeGuard[str]:
    """Whether ``value`` is a 32-byte value as 64 lowercase hex characters."""
    return isinstance(value, str) and _HEX_KEY.match(value) is not None


def key_fingerprint(public_key: bytes) -> str:
    """SHA-256 of a public key, as 16 groups of four hex digits."""
    digest = hashlib.sha256(public_key).hexdigest()
    return " ".join(digest[i : i + 4] for i in range(0, len(digest), 4))


@contextlib.contextmanager
def locked(directory: Path) -> Iterator[None]:
    """Hold the cross-process lock of the secure channel folder."""
    created = not directory.exists()
    directory.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)
    elif created:
        # Before the first key file exists: no inherited access for other users.
        restrict_perms(directory)
    lock = FileLock(directory / _LOCK_FILE)
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    while not lock.try_acquire():
        if time.monotonic() >= deadline:
            raise SecureStoreError(
                "the secure channel files are in use by another process"
            )
        time.sleep(0.05)
    try:
        yield
    finally:
        lock.release()


def _write_private(path: Path, value: object) -> None:
    atomic_write(path, json.dumps(value, indent=2, sort_keys=True) + "\n", mode=0o600)
    if sys.platform == "win32":
        restrict_perms(path)


def _read_json(path: Path, *, missing: object = None) -> object | None:
    """The parsed file, or ``missing`` when it does not exist."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return missing
    except UnicodeDecodeError as exc:
        raise SecureStoreError(f"{path.name} is damaged") from exc
    except OSError as exc:
        raise SecureStoreError(f"cannot read {path.name}: {exc.strerror or exc}") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise SecureStoreError(f"{path.name} is damaged") from exc


def file_stamp(path: Path) -> tuple[int, int, int] | None:
    """Tells one write of a file from another.

    Each write puts a new file in place, so the file ID changes even when the
    time and the size of the file do not.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _key_from_file(directory: Path) -> KeyPair | None:
    raw = _read_json(directory / AGENT_KEY_FILE)
    if raw is None:
        return None
    private_hex = raw.get("private_key") if isinstance(raw, dict) else None
    if not is_hex_key(private_hex):
        raise SecureStoreError(f"{AGENT_KEY_FILE} is damaged")
    return KeyPair.from_private_key(bytes.fromhex(private_hex))


def _store_new_key(directory: Path) -> KeyPair:
    key = KeyPair.generate()
    _write_private(
        directory / AGENT_KEY_FILE,
        {"private_key": key.private_key.hex(), "created_at": now_iso()},
    )
    return key


def load_agent_key(directory: Path) -> KeyPair | None:
    """The agent key, or ``None`` when this agent has none yet."""
    return _key_from_file(directory)


def agent_key_stamp(directory: Path) -> tuple[int, int, int] | None:
    """When the agent key file last changed, so a running agent notices ``key replace``."""
    return file_stamp(directory / AGENT_KEY_FILE)


def load_or_create_agent_key(directory: Path) -> KeyPair:
    """The agent key. Makes one only when no key file exists."""
    with locked(directory):
        return _key_from_file(directory) or _store_new_key(directory)


def replace_agent_key(directory: Path) -> KeyPair:
    """Make a new agent key and empty the device list.

    Every device pinned the old key, so each one must pair again at the
    computer. Only the command at the computer calls this.
    """
    with locked(directory):
        key = _store_new_key(directory)
        _write_private(directory / DEVICES_FILE, {"devices": []})
        _write_private(directory / PAIRING_SECRETS_FILE, {"secrets": []})
        return key


def forget_devices(directory: Path) -> None:
    """Remove every device and every open pairing code, for an agent that gets a
    new agent ID.

    The agent key stays, so each device leaves a removal record, as after a
    single removal: an approval from before cannot enrol it again.
    """
    with locked(directory):
        try:
            records, removals = _device_file(directory)
        except SecureStoreError as exc:
            if isinstance(exc.__cause__, OSError):
                raise
            records, removals = {}, []
        removals.extend(
            RemovalRecord(removed_at=_removal_time(None, record), device_key=key)
            for key, record in records.items()
        )
        _write_devices(directory, [], _kept_removals(removals, int(time.time())))
        _write_private(directory / PAIRING_SECRETS_FILE, {"secrets": []})


@dataclass(frozen=True)
class DeviceRecord:
    """One enrolled device (PROTOCOL.md, "Secure channel device list")."""

    device_key: str
    name: str
    platform: str
    device_id: str
    added_at: str
    added_by: str = ADDED_BY_PAIRING
    approved_by: str | None = None
    last_seen_at: str | None = None
    # ``ordered_at`` of the approval that enrolled the key. A removal of the
    # record is never earlier than it, so that approval cannot enrol again.
    ordered_at: int | None = None


def device_json(record: DeviceRecord) -> dict[str, object]:
    """A record as the device list API and its notice show it."""
    value = asdict(record)
    del value["ordered_at"]
    return value


def _record_file_json(record: DeviceRecord) -> dict[str, object]:
    value = asdict(record)
    if record.ordered_at is None:
        del value["ordered_at"]
    return value


def _record_from_json(raw: object) -> DeviceRecord | None:
    if not isinstance(raw, dict):
        return None
    device_key = raw.get("device_key")
    platform = raw.get("platform")
    device_id = raw.get("device_id")
    added_at = raw.get("added_at")
    if (
        not is_hex_key(device_key)
        or platform not in DEVICE_PLATFORMS
        or not isinstance(device_id, str)
        or not isinstance(added_at, str)
    ):
        return None
    name = raw.get("name")
    approved_by = raw.get("approved_by")
    last_seen_at = raw.get("last_seen_at")
    added_by = raw.get("added_by")
    ordered_at = raw.get("ordered_at")
    return DeviceRecord(
        device_key=device_key,
        name=clean_device_name(name if isinstance(name, str) else ""),
        platform=platform,
        device_id=device_id,
        added_at=added_at,
        added_by=added_by if added_by == ADDED_BY_APPROVAL else ADDED_BY_PAIRING,
        approved_by=approved_by if is_hex_key(approved_by) else None,
        last_seen_at=last_seen_at if isinstance(last_seen_at, str) else None,
        ordered_at=(
            ordered_at
            if isinstance(ordered_at, int) and not isinstance(ordered_at, bool)
            else None
        ),
    )


@dataclass(frozen=True)
class RemovalRecord:
    """A key or a relay device ID that a removal named, and when."""

    removed_at: int
    device_key: str | None = None
    device_id: str | None = None

    def matches(self, device_key: str, device_id: str) -> bool:
        return self.device_key == device_key or (
            self.device_id is not None and self.device_id == device_id.lower()
        )


def _removal_from_json(raw: object) -> RemovalRecord | None:
    if not isinstance(raw, dict):
        return None
    removed_at = raw.get("removed_at")
    device_key = raw.get("device_key")
    device_id = raw.get("device_id")
    if not isinstance(removed_at, int) or isinstance(removed_at, bool):
        return None
    if device_key is not None and not is_hex_key(device_key):
        return None
    if device_id is not None and (
        not isinstance(device_id, str) or DEVICE_ID_PATTERN.match(device_id) is None
    ):
        return None
    if device_key is None and device_id is None:
        return None
    return RemovalRecord(
        removed_at=removed_at,
        device_key=device_key,
        device_id=device_id.lower() if device_id is not None else None,
    )


def _device_file(directory: Path) -> tuple[dict[str, DeviceRecord], list[RemovalRecord]]:
    raw = _read_json(directory / DEVICES_FILE)
    if raw is None:
        return {}, []
    items = raw.get("devices") if isinstance(raw, dict) else None
    removed = raw.get("removed", []) if isinstance(raw, dict) else None
    if not isinstance(items, list) or not isinstance(removed, list):
        raise SecureStoreError(f"{DEVICES_FILE} is damaged")
    records: dict[str, DeviceRecord] = {}
    for item in items:
        record = _record_from_json(item)
        if record is None:
            raise SecureStoreError(f"{DEVICES_FILE} is damaged")
        records[record.device_key] = record
    removals: list[RemovalRecord] = []
    for item in removed:
        removal = _removal_from_json(item)
        if removal is None:
            raise SecureStoreError(f"{DEVICES_FILE} is damaged")
        removals.append(removal)
    return records, removals


def _devices_from_file(directory: Path) -> list[DeviceRecord]:
    return list(_device_file(directory)[0].values())


def _kept_removals(removals: list[RemovalRecord], now: int) -> list[RemovalRecord]:
    kept = [r for r in removals if r.removed_at > now - REMOVAL_KEEP_SECONDS]
    kept.sort(key=lambda r: r.removed_at)
    return kept[-MAX_REMOVALS:]


def _removed_later(
    removals: list[RemovalRecord], device_key: str, device_id: str, ordered_at: int
) -> bool:
    kept = _kept_removals(removals, int(time.time()))
    # A full list dropped its oldest records. An approval that one of them
    # could have refused is refused: the list fails closed.
    if len(kept) >= MAX_REMOVALS and ordered_at <= kept[0].removed_at:
        return True
    return any(
        r.removed_at >= ordered_at and r.matches(device_key, device_id) for r in kept
    )


def _write_devices(
    directory: Path, records: list[DeviceRecord], removals: list[RemovalRecord]
) -> None:
    value: dict[str, object] = {"devices": [_record_file_json(record) for record in records]}
    if removals:
        value["removed"] = [
            {k: v for k, v in asdict(r).items() if v is not None} for r in removals
        ]
    _write_private(directory / DEVICES_FILE, value)


class DeviceList:
    """The enrolled devices, as one process sees them.

    ``get`` and ``all`` read the file again when another process changed it,
    so a device that the command at the computer removed is gone for the
    running agent at its next check.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._stamp: tuple[int, int, int] | None = None
        self._loaded = False
        self._records: dict[str, DeviceRecord] = {}
        self._last_seen_written: dict[str, float] = {}

    def _refresh(self) -> None:
        stamp = file_stamp(self._directory / DEVICES_FILE)
        if self._loaded and stamp == self._stamp:
            return
        self._records = {r.device_key: r for r in _devices_from_file(self._directory)}
        self._stamp = stamp
        self._loaded = True

    def _store(
        self, records: dict[str, DeviceRecord], removals: list[RemovalRecord]
    ) -> None:
        _write_devices(
            self._directory, list(records.values()), _kept_removals(removals, int(time.time()))
        )
        self._records = records
        self._stamp = file_stamp(self._directory / DEVICES_FILE)
        self._loaded = True

    def all(self) -> list[DeviceRecord]:
        self._refresh()
        return list(self._records.values())

    def get(self, device_key: str) -> DeviceRecord | None:
        self._refresh()
        return self._records.get(device_key)

    def keys(self) -> set[str]:
        self._refresh()
        return set(self._records)

    def enrol(
        self,
        *,
        device_key: str,
        name: str,
        platform: str,
        device_id: str,
        added_by: str = ADDED_BY_PAIRING,
        approved_by: str | None = None,
    ) -> DeviceRecord:
        """Add a device, or renew the record of a device that pairs again.

        A key that enrolled as a browser stays a browser: the browser setting
        must not lose a key because a later hello says "phone".
        """
        with locked(self._directory):
            records, removals = _device_file(self._directory)
            current = records.get(device_key)
            if current is None and len(records) >= MAX_DEVICES:
                raise DeviceListFull("the device list is full")
            if current is not None and current.platform == "web":
                platform = "web"
            now = now_iso()
            record = DeviceRecord(
                device_key=device_key,
                name=name,
                platform=platform,
                device_id=device_id,
                added_at=now,
                added_by=added_by,
                approved_by=approved_by,
                last_seen_at=now,
                ordered_at=current.ordered_at if current is not None else None,
            )
            records[device_key] = record
            self._store(records, removals)
            self._last_seen_written[device_key] = time.monotonic()
            return record

    def approve(
        self,
        *,
        device_key: str,
        name: str,
        platform: str,
        device_id: str,
        approved_by: str,
        ordered_at: int,
    ) -> tuple[DeviceRecord, bool]:
        """Add a device on the order of an enrolled device.

        Returns the record and whether it is new; a listed key keeps its
        record. Raises ``DeviceRemovedLater`` when a removal of the key or the
        device ID is not older than the order.
        """
        with locked(self._directory):
            records, removals = _device_file(self._directory)
            current = records.get(device_key)
            if current is not None:
                self._records = records
                return current, False
            if _removed_later(removals, device_key, device_id, ordered_at):
                raise DeviceRemovedLater
            if len(records) >= MAX_DEVICES:
                raise DeviceListFull("the device list is full")
            record = DeviceRecord(
                device_key=device_key,
                name=name,
                platform=platform,
                device_id=device_id,
                added_at=now_iso(),
                added_by=ADDED_BY_APPROVAL,
                approved_by=approved_by,
                ordered_at=ordered_at,
            )
            records[device_key] = record
            self._store(records, removals)
            return record, True

    def removed_later(self, device_key: str, device_id: str, ordered_at: int) -> bool:
        """Whether a removal of the key or the device ID is not older than
        ``ordered_at``. ``approve`` checks the same again when it writes."""
        return _removed_later(
            _device_file(self._directory)[1], device_key, device_id, ordered_at
        )

    def remove(self, device_key: str, *, ordered_at: int | None = None) -> DeviceRecord | None:
        """Remove a key and keep a removal record of it, also when the key is
        not on the list: an add order for it can still be in a queue.

        ``ordered_at`` is when the user gave the order on a device; the
        command at the computer leaves it out.
        """
        with locked(self._directory):
            records, removals = _device_file(self._directory)
            removed = records.pop(device_key, None)
            removals.append(
                RemovalRecord(
                    removed_at=_removal_time(ordered_at, removed), device_key=device_key
                )
            )
            self._store(records, removals)
            return removed

    def remove_by_device_id(
        self, device_id: str, *, ordered_at: int | None = None
    ) -> list[DeviceRecord]:
        """Remove every record of one relay device ID, with removal records of
        the device ID and of each removed key."""
        wanted = device_id.lower()
        with locked(self._directory):
            records, removals = _device_file(self._directory)
            removed = [r for r in records.values() if r.device_id.lower() == wanted]
            removed_at = _removal_time(ordered_at, *removed)
            for record in removed:
                del records[record.device_key]
                removals.append(
                    RemovalRecord(removed_at=removed_at, device_key=record.device_key)
                )
            removals.append(RemovalRecord(removed_at=removed_at, device_id=wanted))
            self._store(records, removals)
            return removed

    def touch(
        self, device_key: str, *, device_id: str, name: str | None = None
    ) -> str | None:
        """Record a valid open request, with the name of its device hello.

        Writes at most once in five minutes, and at once when the device ID
        or the name changed. Returns the old name when this call renamed the
        record, else ``None``.
        """
        self._refresh()
        current = self._records.get(device_key)
        if current is None:
            return None
        last = self._last_seen_written.get(device_key)
        now = time.monotonic()
        if (
            last is not None
            and now - last < LAST_SEEN_WRITE_INTERVAL_SECONDS
            and current.device_id == device_id
            and (name is None or current.name == name)
        ):
            return None
        with locked(self._directory):
            records, removals = _device_file(self._directory)
            record = records.get(device_key)
            if record is None:
                self._records = records
                return None
            new_name = record.name if name is None else name
            records[device_key] = replace(
                record, last_seen_at=now_iso(), device_id=device_id, name=new_name
            )
            self._store(records, removals)
            self._last_seen_written[device_key] = now
            return record.name if new_name != record.name else None


def _removal_time(ordered_at: int | None, *removed: DeviceRecord | None) -> int:
    """A device's clock can be ahead; a removal never counts as later than now.

    But it is never earlier than the approval that enrolled a removed record:
    the clock of the approving device can be ahead too, and the removed device
    can still hold that approval as a ticket.
    """
    now = int(time.time())
    removed_at = now if ordered_at is None else min(ordered_at, now)
    approvals = [r.ordered_at for r in removed if r is not None and r.ordered_at is not None]
    return max([removed_at, *approvals])


_SAFE_SETTINGS: dict[str, object] = {"refuse_browsers": True, "mode": MODE_STRICT}
# Tells a missing settings file from a file that holds JSON ``null``.
_NO_FILE = object()


class SecureSettings:
    """The agent settings of the secure channel, read again when another
    process changed them.

    Strict mode is the default: only a stored "compatible" turns it off. A
    file that cannot be read gives the safe values: browsers refused and
    strict mode, so a damaged file never opens a door.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._stamp: tuple[int, int, int] | None = None
        self._loaded = False
        self._values: dict[str, object] = {}

    def _refresh(self) -> dict[str, object]:
        path = self._directory / SETTINGS_FILE
        stamp = file_stamp(path)
        if self._loaded and stamp == self._stamp:
            return self._values
        try:
            raw = _read_json(path, missing=_NO_FILE)
        except SecureStoreError:
            raw = _SAFE_SETTINGS
        if raw is _NO_FILE:
            raw = {}
        self._values = raw if isinstance(raw, dict) else _SAFE_SETTINGS
        self._stamp = stamp
        self._loaded = True
        return self._values

    @property
    def refuse_browsers(self) -> bool:
        return self._refresh().get("refuse_browsers", False) is not False

    @property
    def strict_mode(self) -> bool:
        return self._refresh().get("mode", MODE_STRICT) != MODE_COMPATIBLE

    def store_default_mode(self) -> None:
        """Write strict mode when the file names no mode.

        An agent from before protocol version 9 takes a missing mode for
        compatible mode, so the default must be on disk before a rollback can
        start such an agent. A damaged file stays as it is: every version
        reads it as strict mode.
        """
        path = self._directory / SETTINGS_FILE
        with locked(self._directory):
            raw = _read_json(path, missing=_NO_FILE)
            values = {} if raw is _NO_FILE else raw
            if isinstance(values, dict) and "mode" not in values:
                _write_private(path, {**values, "mode": MODE_STRICT})

    def set_refuse_browsers(self, refuse: bool) -> bool:
        return self._update({"refuse_browsers": bool(refuse)})

    def set_strict_mode(self, strict: bool) -> bool:
        return self._update({"mode": MODE_STRICT if strict else MODE_COMPATIBLE})

    def _update(self, changes: dict[str, object]) -> bool:
        """Apply ``changes``. True when a damaged file was set aside first."""
        path = self._directory / SETTINGS_FILE
        with locked(self._directory):
            raw: object = _NO_FILE
            try:
                raw = _read_json(path, missing=_NO_FILE)
                damaged = raw is not _NO_FILE and not isinstance(raw, dict)
            except SecureStoreError as exc:
                if not isinstance(exc.__cause__, ValueError):
                    raise
                damaged = True
            if damaged:
                # A damaged file reads as the safe values. Keep it aside and
                # start from those, so only the value asked for changes and
                # the user can still leave strict mode.
                os.replace(path, path.with_name(SETTINGS_FILE + ".bak"))
                raw = dict(_SAFE_SETTINGS)
            values = {**(raw if isinstance(raw, dict) else {}), **changes}
            _write_private(path, values)
            self._values = values
            self._stamp = file_stamp(path)
            self._loaded = True
            return damaged


def _secret_hash(secret: bytes) -> str:
    return hashlib.sha256(secret).hexdigest()


def _secrets_from_file(directory: Path, now: float) -> list[dict[str, object]]:
    """The stored hashes that have not expired. A damaged file counts as empty:
    the only loss is that a QR on screen stops working."""
    try:
        raw = _read_json(directory / PAIRING_SECRETS_FILE)
    except SecureStoreError:
        return []
    items = raw.get("secrets") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []
    kept: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        digest, expires_at = item.get("hash"), item.get("expires_at")
        if (
            is_hex_key(digest)
            and isinstance(expires_at, int)
            and not isinstance(expires_at, bool)
            and expires_at > now
        ):
            kept.append({"hash": digest, "expires_at": expires_at})
    return kept


def new_pairing_secret(directory: Path, *, expires_at_unix: int) -> bytes:
    """Make a one-time pairing secret for a QR and keep only its hash.

    ``expires_at_unix`` is when the QR expires; the secret lives a short time
    longer, because the device connects to the agent after its relay claim.
    """
    secret = os.urandom(PAIRING_SECRET_LEN)
    with locked(directory):
        now = time.time()
        entries = _secrets_from_file(directory, now)
        expires_at = min(
            int(expires_at_unix), int(now) + MAX_PAIRING_SECRET_LIFETIME_SECONDS
        )
        entries.append(
            {
                "hash": _secret_hash(secret),
                "expires_at": expires_at + PAIRING_SECRET_GRACE_SECONDS,
            }
        )
        _write_private(
            directory / PAIRING_SECRETS_FILE,
            {"secrets": entries[-MAX_PAIRING_SECRETS:]},
        )
    return secret


def consume_pairing_secret(directory: Path, secret_hex: object) -> bool:
    """Use up a pairing secret. True only for a secret that was still valid."""
    if not is_hex_key(secret_hex):
        return False
    digest = _secret_hash(bytes.fromhex(secret_hex))
    with locked(directory):
        entries = _secrets_from_file(directory, time.time())
        kept = [
            entry
            for entry in entries
            if not hmac.compare_digest(str(entry["hash"]), digest)
        ]
        if len(kept) == len(entries):
            return False
        _write_private(directory / PAIRING_SECRETS_FILE, {"secrets": kept})
        return True


__all__ = [
    "ADDED_BY_APPROVAL",
    "ADDED_BY_PAIRING",
    "MODE_COMPATIBLE",
    "MODE_STRICT",
    "SecureSettings",
    "DEVICE_ID_PATTERN",
    "DH_LEN",
    "DeviceList",
    "DeviceListFull",
    "DeviceRecord",
    "DeviceRemovedLater",
    "REMOVAL_KEEP_SECONDS",
    "RemovalRecord",
    "SecureStoreError",
    "consume_pairing_secret",
    "device_json",
    "is_hex_key",
    "key_fingerprint",
    "load_agent_key",
    "load_or_create_agent_key",
    "new_pairing_secret",
    "now_iso",
    "replace_agent_key",
    "secure_channel_dir",
]
