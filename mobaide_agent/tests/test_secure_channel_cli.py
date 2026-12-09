"""The secure channel commands at the computer (``mobaide-agent devices``, ``key``)."""
from __future__ import annotations

import base64
import hashlib
import io
import itertools
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mobaide.__main__ import _build_parser
from mobaide.agent import install_paths
from mobaide.agent.pairing_qr import ENROLMENT_QR_TTL_SECONDS, parse_qr_payload_v2
from mobaide.secure_channel import cli, store
from mobaide.secure_channel.cli import directory_for, run
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.store import (
    DeviceList,
    consume_pairing_secret,
    key_fingerprint,
    load_agent_key,
    load_or_create_agent_key,
    secure_channel_dir,
)


@pytest.mark.parametrize(
    "argv",
    [
        ["devices", "--prefix", "{prefix}", "remove", "1", "--yes"],
        ["devices", "remove", "1", "--yes", "--prefix", "{prefix}"],
        ["devices", "--prefix", "{prefix}", "add", "--no-wait"],
        ["devices", "--prefix", "{prefix}"],
        ["key", "--prefix", "{prefix}", "replace", "--yes"],
        ["key", "replace", "--yes", "--prefix", "{prefix}"],
    ],
)
def test_prefix_before_or_after_the_action_selects_the_same_install(tmp_path, argv):
    """A ``--prefix`` before the action was dropped: ``key --prefix X replace``
    replaced the key of the default install and removed its devices."""
    prefix = tmp_path / "install"
    args = _build_parser().parse_args([part.format(prefix=prefix) for part in argv])

    assert directory_for(args) == secure_channel_dir(Path(prefix))


@pytest.fixture
def unwritable_install(tmp_path, monkeypatch) -> Path:
    """The install prefix of this computer as a terminal that may not write it
    sees it: ``state_prefix()`` falls back to a folder of the user."""
    install = tmp_path / "MobaideAgent"
    install.mkdir()
    for var in ("MOBAIDE_AGENT_PREFIX", "MOBAIDE_ENV"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(install_paths, "default_prefix", lambda: install)
    monkeypatch.setattr(install_paths, "_is_writable_dir", lambda _path: False)
    monkeypatch.setattr(install_paths, "user_data_dir", lambda: tmp_path / "user")
    return install


@pytest.mark.parametrize(
    ("installed", "expected"),
    [(True, "MobaideAgent"), (False, "user")],
    ids=["an installed agent", "a source run"],
)
def test_without_a_prefix_an_installed_agent_keeps_its_own_folder(
    tmp_path, unwritable_install, installed, expected
):
    """A terminal that could not write the install kept a second key and the
    devices in the user's folder, which the running agent never reads."""
    if installed:
        (unwritable_install / "current_version").write_text("0.3.50\n", encoding="utf-8")
    args = _build_parser().parse_args(["devices"])

    assert directory_for(args) == secure_channel_dir(tmp_path / expected)


DEVICE_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
_RELAY_ENV = (
    "RELAY_SERVER_URL=wss://relay.test/\n"
    "RELAY_AGENT_ID=agent-0123456789abcdef\n"
    "RELAY_AGENT_TOKEN=tok-secret\n"
)


def _run(prefix: Path, *argv: str, restart_service=None) -> int:
    args = _build_parser().parse_args([argv[0], "--prefix", str(prefix), *argv[1:]])
    return run(args, restart_service=restart_service)


def _enrol(prefix: Path, name: str, device_key: str | None = None) -> str:
    device_key = device_key or KeyPair.generate().public_key.hex()
    DeviceList(secure_channel_dir(prefix)).enrol(
        device_key=device_key, name=name, platform="ios", device_id=DEVICE_ID
    )
    return device_key


def _device_keys(prefix: Path) -> set[str]:
    return DeviceList(secure_channel_dir(prefix)).keys()


@pytest.fixture
def not_a_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))


class TestDevicesRemove:
    def test_the_named_device_is_removed_and_the_other_stays(self, tmp_path):
        kept, removed = _enrol(tmp_path, "Phone"), _enrol(tmp_path, "Browser")

        assert _run(tmp_path, "devices", "remove", removed[:12], "--yes") == 0

        assert _device_keys(tmp_path) == {kept}

    @pytest.mark.parametrize("wanted", ["2", "0", "abc", "ffffffffffff"])
    def test_a_name_that_matches_no_device_removes_nothing(self, tmp_path, wanted):
        device_key = _enrol(tmp_path, "Phone")

        assert _run(tmp_path, "devices", "remove", wanted, "--yes") == 5

        assert _device_keys(tmp_path) == {device_key}

    def test_without_a_confirmation_nothing_is_removed(self, tmp_path, not_a_terminal):
        device_key = _enrol(tmp_path, "Phone")

        assert _run(tmp_path, "devices", "remove", "1") == 2

        assert _device_keys(tmp_path) == {device_key}

    def test_a_damaged_list_is_reported_and_left_as_it_is(self, tmp_path):
        devices_file = secure_channel_dir(tmp_path) / "devices.json"
        devices_file.parent.mkdir()
        devices_file.write_text("{not json", encoding="utf-8")

        assert _run(tmp_path, "devices", "remove", "1", "--yes") == 4

        assert devices_file.read_text(encoding="utf-8") == "{not json"


class TestKeyReplace:
    def test_a_confirmed_replace_makes_a_new_key_and_removes_every_device(
        self, tmp_path
    ):
        directory = secure_channel_dir(tmp_path)
        old = load_or_create_agent_key(directory)
        _enrol(tmp_path, "Phone")
        restarted: list[Path | None] = []

        code = _run(
            tmp_path, "key", "replace", "--yes",
            restart_service=lambda prefix: restarted.append(prefix) or 0,
        )

        assert code == 0
        assert load_agent_key(directory).public_key != old.public_key
        assert _device_keys(tmp_path) == set()
        assert restarted == [tmp_path]

    def test_without_a_confirmation_the_key_and_the_devices_stay(
        self, tmp_path, not_a_terminal
    ):
        directory = secure_channel_dir(tmp_path)
        old = load_or_create_agent_key(directory)
        device_key = _enrol(tmp_path, "Phone")
        restarted: list[Path | None] = []

        code = _run(
            tmp_path, "key", "replace",
            restart_service=lambda prefix: restarted.append(prefix) or 0,
        )

        assert code == 2
        assert load_agent_key(directory).public_key == old.public_key
        assert _device_keys(tmp_path) == {device_key}
        assert restarted == []


def _pair(prefix: Path) -> bytes:
    """Make ``prefix`` the install of a paired computer. Returns its trust key."""
    env_file = prefix / "mobaide_agent" / ".env"
    env_file.parent.mkdir()
    env_file.write_text(_RELAY_ENV, encoding="utf-8")
    trust_key = b"\xab" * 32
    (prefix / "trust").mkdir()
    (prefix / "trust" / "central_server.pub").write_text(
        base64.b64encode(trust_key).decode() + "\n", encoding="utf-8"
    )
    return trust_key


class _CommandClock:
    """The clock of the command. No test waits: a sleep moves the clock, and
    the first sleep runs what the test planned for the time of the wait."""

    def __init__(self, during_the_wait=None) -> None:
        self.slept = 0.0
        self._start = 2_000_000_000.0
        self._during_the_wait = during_the_wait

    def time(self) -> float:
        return self._start + self.slept

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        planned, self._during_the_wait = self._during_the_wait, None
        if planned is not None:
            planned()


@pytest.fixture
def each_enrolment_at_a_later_second(monkeypatch):
    """The list stores times in whole seconds, and a test enrols twice in one."""
    seconds = itertools.count()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(
        store,
        "now_iso",
        lambda: (start + timedelta(seconds=next(seconds))).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
    )


class TestDevicesAdd:
    @pytest.mark.parametrize(
        "known", [False, True], ids=["a new device", "a known device again"]
    )
    def test_the_wait_ends_when_a_device_enrols_with_the_code(
        self, tmp_path, monkeypatch, each_enrolment_at_a_later_second, known
    ):
        """A device that pairs again keeps its key. Its new record must end
        the wait too, or the command reports that nobody used the code."""
        _pair(tmp_path)
        device_key = (
            _enrol(tmp_path, "Phone") if known else KeyPair.generate().public_key.hex()
        )
        clock = _CommandClock(lambda: _enrol(tmp_path, "Phone", device_key))
        monkeypatch.setattr(cli, "time", clock)

        assert _run(tmp_path, "devices", "add") == 0

        assert clock.slept < ENROLMENT_QR_TTL_SECONDS
        assert _device_keys(tmp_path) == {device_key}

    def test_a_device_that_was_on_the_list_before_does_not_end_the_wait(
        self, tmp_path, monkeypatch
    ):
        _pair(tmp_path)
        device_key = _enrol(tmp_path, "Phone")
        clock = _CommandClock()
        monkeypatch.setattr(cli, "time", clock)

        assert _run(tmp_path, "devices", "add") == 6

        assert clock.slept >= ENROLMENT_QR_TTL_SECONDS
        assert _device_keys(tmp_path) == {device_key}

    def test_a_computer_that_is_not_paired_shows_no_code(self, tmp_path, capsys):
        assert _run(tmp_path, "devices", "add", "--no-wait") == 3

        assert "MOBA2|" not in capsys.readouterr().out
        assert not secure_channel_dir(tmp_path).exists()

    def test_a_paired_computer_without_a_pinned_trust_key_shows_no_code(
        self, tmp_path, capsys
    ):
        env_file = tmp_path / "mobaide_agent" / ".env"
        env_file.parent.mkdir()
        env_file.write_text(_RELAY_ENV, encoding="utf-8")

        assert _run(tmp_path, "devices", "add", "--no-wait") == 4

        assert "MOBA2|" not in capsys.readouterr().out
        assert not secure_channel_dir(tmp_path).exists()

    def test_the_code_names_this_agent_and_carries_a_secret_that_works_once(
        self, tmp_path, capsys
    ):
        trust_key = _pair(tmp_path)
        directory = secure_channel_dir(tmp_path)

        assert _run(tmp_path, "devices", "add", "--no-wait") == 0

        shown = re.search(r"MOBA2\|\S+", capsys.readouterr().out)
        assert shown is not None
        code = parse_qr_payload_v2(shown.group(0))
        assert (code.relay_url, code.nonce, code.agent_id, code.trust_key_fp) == (
            "https://relay.test",
            "",
            "agent-0123456789abcdef",
            hashlib.sha256(trust_key).hexdigest(),
        )
        assert code.agent_key == load_agent_key(directory).public_key.hex()
        assert consume_pairing_secret(directory, code.pairing_secret) is True
        assert consume_pairing_secret(directory, code.pairing_secret) is False

    def test_without_a_prefix_the_key_and_the_secret_come_from_the_install_that_names_the_agent(
        self, tmp_path, unwritable_install, capsys
    ):
        """The code carried the agent ID of the install but a key and a secret
        made in the user's folder, so every device failed the handshake."""
        _pair(unwritable_install)
        directory = secure_channel_dir(unwritable_install)
        args = _build_parser().parse_args(["devices", "add", "--no-wait"])

        assert run(args) == 0

        shown = re.search(r"MOBA2\|\S+", capsys.readouterr().out)
        assert shown is not None
        code = parse_qr_payload_v2(shown.group(0))
        assert code.agent_id == "agent-0123456789abcdef"
        assert code.agent_key == load_agent_key(directory).public_key.hex()
        assert consume_pairing_secret(directory, code.pairing_secret) is True
        assert not (tmp_path / "user").exists()


class TestKeyShow:
    def test_without_a_prefix_an_install_with_only_the_agent_env_shows_the_agent_key(
        self, tmp_path, unwritable_install, capsys
    ):
        """An install folder with the agent .env but no current_version: 'devices
        add' used the key there, and 'key show', 'devices' and 'show-qr' a key
        of the user's folder."""
        _pair(unwritable_install)
        agent_key = load_or_create_agent_key(secure_channel_dir(unwritable_install))

        assert run(_build_parser().parse_args(["key"])) == 0

        assert key_fingerprint(agent_key.public_key) in capsys.readouterr().out
        assert not (tmp_path / "user").exists()
