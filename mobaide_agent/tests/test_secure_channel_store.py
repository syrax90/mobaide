"""What the agent keeps on disk for the secure channel: the agent key, the
device list and the hashes of the one-time pairing secrets."""
from __future__ import annotations

import json
import os
import stat
import time
import uuid

import pytest

from mobaide.secure_channel import store
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.state import load_secure_channel_state
from mobaide.secure_channel.store import (
    AGENT_KEY_FILE,
    DEVICES_FILE,
    PAIRING_SECRETS_FILE,
    SETTINGS_FILE,
    DeviceList,
    DeviceRemovedLater,
    SecureSettings,
    SecureStoreError,
    consume_pairing_secret,
    device_json,
    forget_devices,
    load_agent_key,
    load_or_create_agent_key,
    new_pairing_secret,
    replace_agent_key,
    secure_channel_dir,
)
from tests.conftest import skip_if_not_linux

DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def _device_key() -> str:
    return KeyPair.generate().public_key.hex()


def _enrol(devices: DeviceList, device_key: str, name: str = "Pixel 8"):
    return devices.enrol(
        device_key=device_key, name=name, platform="android", device_id=DEVICE_ID
    )


def _approve(devices: DeviceList, device_key: str, ordered_at: int):
    return devices.approve(
        device_key=device_key, name="Pixel 9", platform="android", device_id=DEVICE_ID,
        approved_by="a1" * 32, ordered_at=ordered_at,
    )


def _far_future() -> int:
    return int(time.time()) + 3600


class TestAgentKey:
    def test_the_key_is_made_once_and_then_read_back(self, tmp_path):
        directory = tmp_path / "secure_channel"

        first = load_or_create_agent_key(directory)
        second = load_or_create_agent_key(directory)

        assert second.private_key == first.private_key
        assert load_agent_key(directory).public_key == first.public_key

    @skip_if_not_linux
    def test_the_files_are_readable_by_the_owner_only(self, tmp_path):
        directory = tmp_path / "secure_channel"
        load_or_create_agent_key(directory)
        _enrol(DeviceList(directory), _device_key())
        new_pairing_secret(directory, expires_at_unix=_far_future())

        assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
        for name in (AGENT_KEY_FILE, DEVICES_FILE, PAIRING_SECRETS_FILE):
            assert stat.S_IMODE(os.stat(directory / name).st_mode) == 0o600, name

    @pytest.mark.parametrize(
        "content",
        ["{not json", "[]", '{"private_key": "abc"}', '{"private_key": 5}'],
        ids=["not json", "not an object", "short key", "key is not text"],
    )
    def test_a_damaged_key_file_is_an_error_and_is_never_replaced(
        self, tmp_path, content
    ):
        directory = tmp_path / "secure_channel"
        directory.mkdir()
        (directory / AGENT_KEY_FILE).write_text(content, encoding="utf-8")

        with pytest.raises(SecureStoreError):
            load_or_create_agent_key(directory)

        assert (directory / AGENT_KEY_FILE).read_text(encoding="utf-8") == content

    def test_an_agent_with_a_damaged_key_file_runs_without_the_secure_channel(
        self, tmp_path
    ):
        directory = secure_channel_dir(tmp_path)
        directory.mkdir()
        (directory / AGENT_KEY_FILE).write_text("{not json", encoding="utf-8")

        assert load_secure_channel_state(tmp_path) is None
        assert (directory / AGENT_KEY_FILE).read_text(encoding="utf-8") == "{not json"

    def test_the_first_start_makes_the_key_and_an_empty_device_list(self, tmp_path):
        state = load_secure_channel_state(tmp_path)

        assert state is not None
        assert state.directory == secure_channel_dir(tmp_path)
        assert state.devices.all() == []
        assert load_agent_key(state.directory).public_key == state.agent_key.public_key

    def test_a_key_replace_removes_every_device_and_pairing_secret(self, tmp_path):
        directory = tmp_path / "secure_channel"
        old = load_or_create_agent_key(directory)
        devices = DeviceList(directory)
        _enrol(devices, _device_key())
        secret = new_pairing_secret(directory, expires_at_unix=_far_future())

        new = replace_agent_key(directory)

        assert new.public_key != old.public_key
        assert load_or_create_agent_key(directory).public_key == new.public_key
        assert devices.all() == []
        assert consume_pairing_secret(directory, secret.hex()) is False


class TestDeviceList:
    def test_an_enrolled_device_is_on_the_list_of_another_process(self, tmp_path):
        device_key = _device_key()
        record = _enrol(DeviceList(tmp_path), device_key)

        other_process = DeviceList(tmp_path)

        assert other_process.get(device_key) == record
        assert (record.name, record.platform, record.device_id, record.added_by) == (
            "Pixel 8", "android", DEVICE_ID, "pairing",
        )

    def test_a_device_removed_by_another_process_is_gone_at_the_next_check(
        self, tmp_path
    ):
        kept, removed = _device_key(), _device_key()
        running_agent = DeviceList(tmp_path)
        _enrol(running_agent, kept)
        _enrol(running_agent, removed)
        assert running_agent.keys() == {kept, removed}

        command_at_the_computer = DeviceList(tmp_path)
        assert command_at_the_computer.remove(removed).device_key == removed

        assert running_agent.get(removed) is None
        assert running_agent.keys() == {kept}

    def test_a_valid_open_request_never_puts_a_removed_device_back(self, tmp_path):
        device_key = _device_key()
        running_agent = DeviceList(tmp_path)
        _enrol(running_agent, device_key)
        DeviceList(tmp_path).remove(device_key)

        running_agent.touch(device_key, device_id=str(uuid.uuid4()))

        assert DeviceList(tmp_path).all() == []

    def test_a_new_hello_name_renames_the_record_at_once_and_returns_the_old_name(
        self, tmp_path
    ):
        device_key = _device_key()
        running_agent = DeviceList(tmp_path)
        _enrol(running_agent, device_key, name="Apple iPhone17,2")
        # A first touch: the next ones fall inside the write interval.
        assert running_agent.touch(device_key, device_id=DEVICE_ID) is None

        renamed = running_agent.touch(
            device_key, device_id=DEVICE_ID, name="iPhone 16 Pro Max"
        )
        same_name = running_agent.touch(
            device_key, device_id=DEVICE_ID, name="iPhone 16 Pro Max"
        )
        no_name = running_agent.touch(device_key, device_id=DEVICE_ID)

        assert (renamed, same_name, no_name) == ("Apple iPhone17,2", None, None)
        assert [record.name for record in DeviceList(tmp_path).all()] == [
            "iPhone 16 Pro Max"
        ]

    def test_a_device_that_pairs_again_keeps_one_record(self, tmp_path):
        device_key = _device_key()
        devices = DeviceList(tmp_path)
        _enrol(devices, device_key, name="Old name")
        _enrol(devices, device_key, name="New name")

        assert [record.name for record in DeviceList(tmp_path).all()] == ["New name"]

    def test_a_full_list_refuses_a_new_device_but_not_one_that_pairs_again(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(store, "MAX_DEVICES", 2)
        devices = DeviceList(tmp_path)
        first, second = _device_key(), _device_key()
        _enrol(devices, first)
        _enrol(devices, second)

        with pytest.raises(SecureStoreError):
            _enrol(devices, _device_key())
        _enrol(devices, first, name="Again")

        assert devices.keys() == {first, second}

    def test_a_forgotten_device_needs_a_new_approval_or_a_new_code(self, tmp_path):
        now = int(time.time())
        approved, removed_before, paired = _device_key(), _device_key(), _device_key()
        devices = DeviceList(tmp_path)
        # The clock of the approving device is ahead of the computer.
        _approve(devices, approved, now + 300)
        _enrol(devices, paired)
        _approve(devices, removed_before, now)
        devices.remove(removed_before)

        forget_devices(tmp_path)

        assert devices.all() == []
        for device_key, ordered_at in (
            (approved, now + 300), (removed_before, now), (paired, now),
        ):
            with pytest.raises(DeviceRemovedLater):
                _approve(devices, device_key, ordered_at)
        assert _approve(devices, approved, now + 301)[1] is True
        assert _enrol(devices, paired).device_key == paired

    def test_the_time_of_an_approval_stays_in_the_file_and_out_of_the_device_list_api(
        self, tmp_path
    ):
        approved, paired = _device_key(), _device_key()
        ordered_at = int(time.time()) + 600
        devices = DeviceList(tmp_path)
        _approve(devices, approved, ordered_at)
        _enrol(devices, paired)

        after_a_restart = {r.device_key: r for r in DeviceList(tmp_path).all()}

        assert after_a_restart[approved].ordered_at == ordered_at
        assert after_a_restart[paired].ordered_at is None
        in_file = {
            d["device_key"]: d
            for d in json.loads((tmp_path / DEVICES_FILE).read_text(encoding="utf-8"))["devices"]
        }
        assert in_file[approved]["ordered_at"] == ordered_at
        assert "ordered_at" not in in_file[paired]
        shown = device_json(after_a_restart[approved])
        assert (shown["device_key"], shown["added_by"]) == (approved, "approval")
        assert "ordered_at" not in shown

    def test_a_removal_by_device_id_is_not_earlier_than_the_approval_of_any_removed_key(
        self, tmp_path
    ):
        # Two keys of one relay device ID, approved on a phone whose clock is
        # ahead of the computer. The remove order has the time of the computer.
        now = int(time.time())
        first, second, never_listed = _device_key(), _device_key(), _device_key()
        devices = DeviceList(tmp_path)
        _approve(devices, first, now + 300)
        _approve(devices, second, now + 600)

        removed = DeviceList(tmp_path).remove_by_device_id(DEVICE_ID, ordered_at=now)

        assert {record.device_key for record in removed} == {first, second}
        for device_key, ordered_at in (
            (first, now + 300), (second, now + 600), (never_listed, now + 600),
        ):
            with pytest.raises(DeviceRemovedLater):
                _approve(devices, device_key, ordered_at)
        assert devices.keys() == set()
        # The user approves a device again after the removal.
        assert _approve(devices, second, now + 601)[1] is True

    @pytest.mark.parametrize(
        "content",
        [
            "{not json",
            '{"devices": {}}',
            '{"devices": [{"device_key": "abc", "platform": "ios", '
            '"device_id": "d", "added_at": "t"}]}',
            '{"devices": [{"device_key": "' + "a" * 64 + '", "platform": "tv", '
            '"device_id": "d", "added_at": "t"}]}',
        ],
        ids=["not json", "not a list", "bad device key", "unknown platform"],
    )
    def test_a_damaged_list_is_an_error_and_never_an_empty_list(
        self, tmp_path, content
    ):
        (tmp_path / DEVICES_FILE).write_text(content, encoding="utf-8")

        with pytest.raises(SecureStoreError):
            DeviceList(tmp_path).all()
        with pytest.raises(SecureStoreError):
            _enrol(DeviceList(tmp_path), _device_key())

        assert (tmp_path / DEVICES_FILE).read_text(encoding="utf-8") == content


class TestPairingSecrets:
    def test_a_secret_works_once(self, tmp_path):
        secret = new_pairing_secret(tmp_path, expires_at_unix=_far_future())

        assert len(secret) == 32
        assert consume_pairing_secret(tmp_path, secret.hex()) is True
        assert consume_pairing_secret(tmp_path, secret.hex()) is False

    def test_the_file_holds_the_hash_and_never_the_secret(self, tmp_path):
        secret = new_pairing_secret(tmp_path, expires_at_unix=_far_future())

        text = (tmp_path / PAIRING_SECRETS_FILE).read_text(encoding="utf-8")

        assert secret.hex() not in text
        (entry,) = json.loads(text)["secrets"]
        assert set(entry) == {"hash", "expires_at"}

    @pytest.mark.parametrize(
        "guess",
        ["b2" * 32, "", None, 7, "zz" * 32, ("B2" * 32)],
        ids=["another secret", "empty", "none", "number", "not hex", "uppercase"],
    )
    def test_a_wrong_secret_is_refused_and_leaves_the_real_one_valid(
        self, tmp_path, guess
    ):
        secret = new_pairing_secret(tmp_path, expires_at_unix=_far_future())

        assert consume_pairing_secret(tmp_path, guess) is False
        assert consume_pairing_secret(tmp_path, secret.hex()) is True

    def test_a_secret_lives_only_a_short_time_after_its_qr_expired(self, tmp_path):
        now = int(time.time())
        in_grace = new_pairing_secret(tmp_path, expires_at_unix=now - 30)
        expired = new_pairing_secret(tmp_path, expires_at_unix=now - 3600)

        assert consume_pairing_secret(tmp_path, expired.hex()) is False
        assert consume_pairing_secret(tmp_path, in_grace.hex()) is True

    def test_a_far_expiry_from_the_relay_cannot_keep_a_secret_alive(self, tmp_path):
        before = int(time.time())
        new_pairing_secret(tmp_path, expires_at_unix=2**40)

        (entry,) = json.loads(
            (tmp_path / PAIRING_SECRETS_FILE).read_text(encoding="utf-8")
        )["secrets"]
        limit = (
            store.MAX_PAIRING_SECRET_LIFETIME_SECONDS
            + store.PAIRING_SECRET_GRACE_SECONDS
        )
        assert before + limit <= entry["expires_at"] <= int(time.time()) + limit

    def test_only_the_newest_secrets_are_kept(self, tmp_path, monkeypatch):
        monkeypatch.setattr(store, "MAX_PAIRING_SECRETS", 2)
        oldest, middle, newest = (
            new_pairing_secret(tmp_path, expires_at_unix=_far_future())
            for _ in range(3)
        )

        assert consume_pairing_secret(tmp_path, oldest.hex()) is False
        assert consume_pairing_secret(tmp_path, middle.hex()) is True
        assert consume_pairing_secret(tmp_path, newest.hex()) is True

    def test_a_damaged_secrets_file_refuses_and_a_new_qr_works_again(self, tmp_path):
        (tmp_path / PAIRING_SECRETS_FILE).write_text("{not json", encoding="utf-8")

        assert consume_pairing_secret(tmp_path, "b2" * 32) is False
        secret = new_pairing_secret(tmp_path, expires_at_unix=_far_future())
        assert consume_pairing_secret(tmp_path, secret.hex()) is True


class TestSecureSettings:
    @pytest.mark.parametrize(
        ("content", "refuse_browsers", "strict"),
        [
            (None, False, True),
            ("{}", False, True),
            ('{"refuse_browsers": false, "mode": "compatible"}', False, False),
            ('{"mode": null}', False, True),
            ("{not json", True, True),
            ("[]", True, True),
            ('{"refuse_browsers": "no", "mode": "lenient"}', True, True),
        ],
        ids=[
            "no file", "no mode", "compatible", "null mode", "not json", "not an object",
            "unknown values",
        ],
    )
    def test_only_a_stored_compatible_turns_strict_mode_off(
        self, tmp_path, content, refuse_browsers, strict
    ):
        if content is not None:
            (tmp_path / SETTINGS_FILE).write_text(content, encoding="utf-8")

        settings = SecureSettings(tmp_path)

        assert (settings.refuse_browsers, settings.strict_mode) == (refuse_browsers, strict)

    def test_a_change_by_another_process_is_seen_and_keeps_the_mode(self, tmp_path):
        (tmp_path / SETTINGS_FILE).write_text('{"mode": "strict"}', encoding="utf-8")
        running_agent = SecureSettings(tmp_path)
        assert running_agent.refuse_browsers is False

        SecureSettings(tmp_path).set_refuse_browsers(True)

        assert running_agent.refuse_browsers is True
        assert running_agent.strict_mode is True
        assert json.loads((tmp_path / SETTINGS_FILE).read_text(encoding="utf-8")) == {
            "mode": "strict",
            "refuse_browsers": True,
        }

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            (None, {"mode": "strict"}),
            ({"refuse_browsers": True}, {"refuse_browsers": True, "mode": "strict"}),
            ({"mode": "compatible"}, {"mode": "compatible"}),
            ({"mode": "strict"}, {"mode": "strict"}),
        ],
        ids=["fresh install", "update without a mode", "chosen compatible", "chosen strict"],
    )
    def test_the_first_start_stores_strict_mode_and_keeps_a_choice(self, tmp_path, before, after):
        """An agent from before protocol version 9 takes a missing mode for
        compatible, so a rollback stays strict only when the mode is on disk."""
        directory = secure_channel_dir(tmp_path)
        if before is not None:
            directory.mkdir()
            (directory / SETTINGS_FILE).write_text(json.dumps(before), encoding="utf-8")

        state = load_secure_channel_state(tmp_path)
        load_secure_channel_state(tmp_path)

        stored = json.loads((directory / SETTINGS_FILE).read_text(encoding="utf-8"))
        assert stored == after
        assert state.settings.strict_mode is (after["mode"] == "strict")

    @pytest.mark.parametrize("damaged", ["{not json", "[]"], ids=["not json", "not an object"])
    def test_the_first_start_leaves_a_damaged_settings_file_as_it_is(self, tmp_path, damaged):
        settings_file = secure_channel_dir(tmp_path) / SETTINGS_FILE
        settings_file.parent.mkdir()
        settings_file.write_text(damaged, encoding="utf-8")

        state = load_secure_channel_state(tmp_path)

        assert state is not None
        assert state.settings.strict_mode is True
        assert settings_file.read_text(encoding="utf-8") == damaged

    def test_a_mode_that_cannot_be_stored_still_starts_a_strict_agent(self, tmp_path, monkeypatch):
        def refuse(self):
            raise OSError("no space left on device")

        monkeypatch.setattr(SecureSettings, "store_default_mode", refuse)

        state = load_secure_channel_state(tmp_path)

        assert state is not None
        assert state.settings.strict_mode is True
