"""The secure channel commands at the computer (``mobaide-agent devices``,
``key``, ``mode``, ``previews``)."""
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

from mobaide.__main__ import _build_parser, main
from mobaide.agent._env_writer import blank_relay_credentials
from mobaide.agent.pairing_qr import ENROLMENT_QR_TTL_SECONDS, parse_qr_payload_v2
from mobaide.agent.settings.store import SETTINGS_FILE_NAME, load_settings
from mobaide.secure_channel import cli, store
from mobaide.secure_channel.cli import directory_for, run
from mobaide.secure_channel.noise import KeyPair
from mobaide.secure_channel.store import (
    DeviceList,
    SecureSettings,
    consume_pairing_secret,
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

    def test_a_replace_also_repairs_a_damaged_device_list(self, tmp_path):
        directory = secure_channel_dir(tmp_path)
        load_or_create_agent_key(directory)
        (directory / "devices.json").write_text("{not json", encoding="utf-8")

        assert _run(tmp_path, "key", "replace", "--yes") == 0

        assert _device_keys(tmp_path) == set()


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

    @pytest.mark.parametrize("refused", [True, False])
    def test_the_code_says_when_no_browser_can_use_it(self, tmp_path, capsys, refused):
        _pair(tmp_path)
        SecureSettings(secure_channel_dir(tmp_path)).set_refuse_browsers(refused)

        assert _run(tmp_path, "devices", "add", "--no-wait") == 0

        assert capsys.readouterr().out.count("Browsers are refused") == int(refused)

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


def _strict(prefix: Path) -> bool:
    return SecureSettings(secure_channel_dir(prefix)).strict_mode


def _refuses_browsers(prefix: Path) -> bool:
    return SecureSettings(secure_channel_dir(prefix)).refuse_browsers


class TestMode:
    def test_the_command_turns_strict_mode_off_and_on(self, tmp_path):
        assert _run(tmp_path, "mode", "compatible") == 0
        assert _strict(tmp_path) is False

        with pytest.raises(SystemExit) as on:
            main(["mode", "strict", "--yes", "--prefix", str(tmp_path)])
        assert (on.value.code, _strict(tmp_path)) == (0, True)

    def test_a_computer_with_no_chosen_mode_is_strict_and_strict_asks_nothing(
        self, tmp_path, not_a_terminal, capsys
    ):
        assert _run(tmp_path, "mode") == 0
        assert "Strict mode" in capsys.readouterr().out

        assert _run(tmp_path, "mode", "strict") == 0

        assert _strict(tmp_path) is True
        # Browsers stay allowed: the user did not turn the mode on.
        assert _refuses_browsers(tmp_path) is False

    @pytest.mark.parametrize(
        "damaged",
        [b"{not json", b"[]", b"null", b"\xff\xfe{"],
        ids=["not json", "not an object", "json null", "not utf-8"],
    )
    def test_a_damaged_settings_file_reads_as_strict_and_the_command_can_still_leave_it(
        self, tmp_path, damaged, capsys
    ):
        settings_file = secure_channel_dir(tmp_path) / "settings.json"
        settings_file.parent.mkdir()
        settings_file.write_bytes(damaged)
        assert _strict(tmp_path) is True

        assert _run(tmp_path, "mode", "compatible") == 0

        settings = SecureSettings(secure_channel_dir(tmp_path))
        # Only the value asked for changes; browsers stay refused, as the
        # damaged file read.
        assert (settings.strict_mode, settings.refuse_browsers) == (False, True)
        assert settings_file.with_name("settings.json.bak").read_bytes() == damaged
        # The user learns why browsers are still refused.
        assert "settings.json.bak" in capsys.readouterr().out

    def test_allowing_browsers_on_a_damaged_settings_file_says_strict_mode_stays(
        self, tmp_path, capsys
    ):
        settings_file = secure_channel_dir(tmp_path) / "settings.json"
        settings_file.parent.mkdir()
        settings_file.write_bytes(b"{not json")
        args = _build_parser().parse_args(
            ["devices", "browsers", "allow", "--prefix", str(tmp_path)]
        )

        assert run(args) == 0

        settings = SecureSettings(secure_channel_dir(tmp_path))
        assert (settings.strict_mode, settings.refuse_browsers) == (True, False)
        assert "mobaide-agent mode compatible" in capsys.readouterr().out

    def test_strict_mode_with_no_enrolled_device_needs_a_confirmation(
        self, tmp_path, not_a_terminal
    ):
        # Strict mode with no enrolled device locks every device out.
        _run(tmp_path, "mode", "compatible")

        assert _run(tmp_path, "mode", "strict") == 2

        assert _strict(tmp_path) is False

    def test_strict_mode_with_an_enrolled_device_needs_no_confirmation(
        self, tmp_path, not_a_terminal
    ):
        _run(tmp_path, "mode", "compatible")
        _enrol(tmp_path, "Phone")

        assert _run(tmp_path, "mode", "strict") == 0

        assert _strict(tmp_path) is True

    @pytest.mark.parametrize(
        ("flags", "terminal", "answer", "refused", "asked"),
        [
            (["--yes"], True, "n", True, False),
            ([], False, None, True, False),
            ([], True, "", True, True),
            ([], True, "n", False, True),
            (["--keep-browsers"], True, "", False, False),
        ],
        ids=["--yes", "not a terminal", "enter", "no", "--keep-browsers"],
    )
    def test_turning_strict_mode_on_also_refuses_browsers_unless_the_user_says_no(
        self, tmp_path, monkeypatch, flags, terminal, answer, refused, asked
    ):
        _run(tmp_path, "mode", "compatible")
        _enrol(tmp_path, "Phone")
        DeviceList(secure_channel_dir(tmp_path)).enrol(
            device_key=KeyPair.generate().public_key.hex(),
            name="Firefox",
            platform="web",
            device_id="9b2d7c41-0000-4000-8000-000000000001",
        )
        questions: list[str] = []
        monkeypatch.setattr("sys.stdin.isatty", lambda: terminal)
        monkeypatch.setattr("builtins.input", lambda question: questions.append(question) or answer)

        assert _run(tmp_path, "mode", "strict", *flags) == 0

        assert (_strict(tmp_path), _refuses_browsers(tmp_path)) == (True, refused)
        assert len(questions) == (1 if asked else 0)
        # The question counts the browsers that lose access, not the phone.
        assert all("[Y/n]" in q and "1 enrolled browser " in q for q in questions)

    def test_strict_mode_asks_nothing_about_browsers_that_are_refused_already(
        self, tmp_path, monkeypatch
    ):
        _run(tmp_path, "mode", "compatible")
        _enrol(tmp_path, "Phone")
        SecureSettings(secure_channel_dir(tmp_path)).set_refuse_browsers(True)
        questions: list[str] = []
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda question: questions.append(question) or "n")

        assert _run(tmp_path, "mode", "strict") == 0

        assert (_strict(tmp_path), _refuses_browsers(tmp_path), questions) == (True, True, [])


class TestNoEnrolledDevice:
    """A person at the computer learns that no device can connect, and how to
    change it."""

    _TEXT = "No device can connect to this computer"

    @pytest.mark.parametrize(
        "argv", [["mode"], ["mode", "strict"], ["devices"]], ids=["mode", "mode strict", "devices"]
    )
    @pytest.mark.parametrize("paired", [True, False], ids=["paired", "a checkout"])
    def test_a_strict_computer_names_the_command_that_enrols_one(
        self, tmp_path, capsys, argv, paired
    ):
        if paired:
            _pair(tmp_path)

        assert _run(tmp_path, *argv) == 0

        out = capsys.readouterr().out
        assert self._TEXT in out
        assert "mobaide-agent devices add" in out

    def test_removing_the_last_device_says_so_and_removing_another_does_not(
        self, tmp_path, capsys
    ):
        _pair(tmp_path)
        phone, browser = _enrol(tmp_path, "Phone"), _enrol(tmp_path, "Browser")

        _run(tmp_path, "devices", "remove", browser[:12], "--yes")
        after_one = capsys.readouterr().out
        _run(tmp_path, "devices", "remove", phone[:12], "--yes")
        after_both = capsys.readouterr().out

        assert self._TEXT not in after_one
        assert self._TEXT in after_both
        assert "mobaide-agent devices add" in after_both

    @pytest.mark.parametrize("argv", [["mode"], ["devices"]], ids=["mode", "devices"])
    def test_a_compatible_computer_does_not_say_that_none_can_connect(
        self, tmp_path, capsys, argv
    ):
        _run(tmp_path, "mode", "compatible")
        capsys.readouterr()

        assert _run(tmp_path, *argv) == 0

        assert self._TEXT not in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("argv", "enrolled"),
        [
            (["mode"], 0),
            (["devices"], 0),
            # Removed from the account: the list stays.
            (["mode"], 2),
            (["devices"], 2),
            (["devices", "remove", "1", "--yes"], 2),
        ],
    )
    def test_a_computer_without_an_account_names_the_command_that_pairs_it(
        self, tmp_path, capsys, argv, enrolled
    ):
        """There `devices add` only sends the user on to `show-qr`."""
        _pair(tmp_path)
        blank_relay_credentials(tmp_path / "mobaide_agent" / ".env", clear_agent_id=True)
        for number in range(enrolled):
            _enrol(tmp_path, f"Phone {number}")

        assert _run(tmp_path, *argv) == 0

        out = capsys.readouterr().out
        assert "not paired with a Mobaide account" in out
        assert "mobaide-agent show-qr" in out
        assert "mobaide-agent devices add" not in out
        if argv == ["devices"] and enrolled:
            assert "Phone 0" in out

    def test_compatible_mode_names_it_too(self, tmp_path, capsys):
        _pair(tmp_path)
        blank_relay_credentials(tmp_path / "mobaide_agent" / ".env", clear_agent_id=True)

        assert _run(tmp_path, "mode", "compatible") == 0

        out = capsys.readouterr().out
        assert "Compatible mode" in out
        assert "mobaide-agent show-qr" in out
        assert "mobaide-agent devices add" not in out
class TestPreviews:
    @pytest.mark.parametrize(
        ("flags", "terminal", "answer", "code", "allowed"),
        [
            ([], True, "y", 0, True),
            ([], True, "", 2, False),
            ([], False, "y", 2, False),
            (["--yes"], False, "", 0, True),
            ([], True, KeyboardInterrupt, 2, False),
        ],
        ids=["yes", "enter", "not a terminal", "--yes", "Ctrl+C"],
    )
    def test_allowing_previews_in_strict_mode_shows_the_exposure_and_needs_a_yes(
        self, tmp_path, monkeypatch, flags, terminal, answer, code, allowed
    ):
        SecureSettings(secure_channel_dir(tmp_path)).set_strict_mode(True)
        questions: list[str] = []

        def ask(question: str) -> str:
            questions.append(question)
            if answer is KeyboardInterrupt:
                raise answer
            return answer

        monkeypatch.setattr("sys.stdin.isatty", lambda: terminal)
        monkeypatch.setattr("builtins.input", ask)

        assert _run(tmp_path, "previews", "allow", *flags) == code

        # The choice of compatible mode does not change.
        stored = {"previews_allowed_strict": True} if allowed else {}
        assert load_settings(tmp_path / SETTINGS_FILE_NAME) == stored
        assert len(questions) == (1 if terminal else 0)
        assert all("not end-to-end encrypted" in question for question in questions)

    def test_the_command_changes_the_mode_of_now_and_shows_the_state(self, tmp_path, capsys):
        def shown(*argv: str) -> str:
            assert _run(tmp_path, "previews", *argv) == 0
            return capsys.readouterr().out

        SecureSettings(secure_channel_dir(tmp_path)).set_strict_mode(False)
        assert "Previews are allowed" in shown()
        assert "Previews are off" in shown("refuse")

        SecureSettings(secure_channel_dir(tmp_path)).set_strict_mode(True)
        assert "Previews are off" in shown()
        assert "Previews are allowed" in shown("allow", "--yes")
        assert "Previews are off" in shown("refuse")

        assert load_settings(tmp_path / SETTINGS_FILE_NAME) == {
            "previews_allowed": False, "previews_allowed_strict": False,
        }
