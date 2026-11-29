"""Tests for per-session Claude Code hook settings files.

``write_session_hooks`` writes a ``--settings`` file whose ``http`` hooks
POST to the agent's ``/internal/hook`` with the ``session_id``, ``token`` and
gate-facing ``hook`` kind baked literally into each URL — the mechanism that
makes multi-concurrent-session correlation independent of cwd and hook env-var
interpolation, and that classifies each hook without parsing its body.

Files live under a per-port temp dir so two agents on one host don't sweep
each other's files. These tests redirect that temp dir into ``tmp_path`` via
``monkeypatch`` so they never touch the real system temp directory.
"""
from __future__ import annotations

import json
import os
import shlex
import stat
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from mobaide.core import hook_settings

# Every ``(event, matcher)`` registration the settings file must carry, and the
# ``hook`` kind its URL must be baked with.
EXPECTED_REGISTRATIONS = {
    ("Notification", "permission_prompt"): "permission",
    ("Notification", "idle_prompt"): "idle",
    ("Stop", "*"): "stop",
    ("UserPromptSubmit", "*"): "prompt_submit",
    ("SessionEnd", "*"): "end",
    ("PreToolUse", "*"): "tool",
}


@pytest.fixture(autouse=True)
def _isolated_tempdir(monkeypatch, tmp_path):
    """Point ``hook_settings``' temp-dir lookup at an isolated ``tmp_path``."""
    monkeypatch.setattr(hook_settings.tempfile, "gettempdir", lambda: str(tmp_path))
    return tmp_path


def _load(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _registrations(doc: dict) -> dict[tuple[str, str], dict]:
    """Flatten ``hooks`` into ``(event, matcher) -> the single hook dict``."""
    flat: dict[tuple[str, str], dict] = {}
    for event, entries in doc["hooks"].items():
        for entry in entries:
            assert len(entry["hooks"]) == 1
            flat[(event, entry["matcher"])] = entry["hooks"][0]
    return flat


def _query(hook: dict) -> dict[str, list[str]]:
    return parse_qs(urlsplit(hook["url"]).query)


class TestWriteSessionHooks:

    def test_registered_events_stay_inside_the_frozen_allow_list(self):
        # Claude Code strips an unrecognised ``hooks.<Event>`` key with a
        # validation *warning*, and its startup path raises a blocking
        # invalid-settings dialog for any validation record whenever the process
        # is interactive — which a PTY session always is. Registering an event
        # newer than the oldest CLI we support would therefore hang every
        # session at a modal, and the startup-stall watchdog would not catch it
        # because the dialog renders far more than ``STARTUP_STALL_MIN_BYTES``.
        # Widening this set is a compatibility decision, not a refactor: read
        # ``REGISTERED_HOOK_EVENTS`` before touching either side.
        assert set(hook_settings.REGISTERED_HOOK_EVENTS) == {
            "Notification", "Stop", "UserPromptSubmit", "SessionEnd", "PreToolUse",
        }
        path = hook_settings.write_session_hooks("sid-1", port=9001, token="tok")
        assert set(_load(path)["hooks"]) <= set(hook_settings.REGISTERED_HOOK_EVENTS)

    def test_each_registration_bakes_its_own_hook_kind(self):
        # Sub-classification rides in the URL so it never depends on the body.
        # On a current CLI the two ``Notification`` matchers are mutually
        # exclusive — ``notification_type`` is required in the hook input schema
        # and supplies the match query, and matching is exact membership — so
        # exactly one registration fires per notification. The URL param covers
        # the case that is otherwise undecidable: upstream skips matcher
        # filtering entirely when an event carries no match query, and a CLI
        # that omits ``notification_type`` would then fire both registrations
        # with a body that carries no discriminator to tell them apart.
        path = hook_settings.write_session_hooks("sid-1", port=9001, token="tok")
        kinds = {
            key: _query(hook)["hook"]
            for key, hook in _registrations(_load(path)).items()
        }
        assert kinds == {key: [k] for key, k in EXPECTED_REGISTRATIONS.items()}

    def test_tool_heartbeat_covers_every_tool_and_fails_fast(self):
        # ``PreToolUse`` holds each tool call, of the main agent and of every
        # sub-agent, until the hook answers. The heartbeat carries no alert, so
        # an agent that does not answer must cost a tool call less time than it
        # costs a ``Stop``.
        path = hook_settings.write_session_hooks("sid-1", port=9001, token="tok")
        registrations = _registrations(_load(path))
        heartbeat = registrations[("PreToolUse", "*")]
        assert _query(heartbeat)["hook"] == ["tool"]
        assert heartbeat["timeout"] < registrations[("Stop", "*")]["timeout"]

    def test_every_url_bakes_session_id_and_token(self):
        # Each registration now carries its own hook dict, so the correlation
        # params have to be re-checked on all of them, not just the first.
        path = hook_settings.write_session_hooks("sid-abc", port=9100, token="tok-xyz")
        for hook in _registrations(_load(path)).values():
            parts = urlsplit(hook["url"])
            assert parts.hostname == "127.0.0.1"
            assert parts.port == 9100
            assert parts.path == "/internal/hook"
            query = parse_qs(parts.query)
            assert query["session_id"] == ["sid-abc"]
            assert query["token"] == ["tok-xyz"]

    def test_special_characters_are_percent_encoded_in_url(self):
        # A session id or token containing reserved chars must survive as a
        # single, correctly-decoded query value — not split the query string.
        path = hook_settings.write_session_hooks(
            "a&b=c d", port=9001, token="t/o k&z",
        )
        doc = _load(path)
        url = doc["hooks"]["Stop"][0]["hooks"][0]["url"]
        query = parse_qs(urlsplit(url).query)
        assert query["session_id"] == ["a&b=c d"]
        assert query["token"] == ["t/o k&z"]


    def test_distinct_ports_use_distinct_dirs(self, tmp_path):
        a = hook_settings.write_session_hooks("sid", port=9001, token="tok")
        b = hook_settings.write_session_hooks("sid", port=9002, token="tok")
        assert a.parent != b.parent
        assert a.parent == tmp_path / "mobaide_hooks_9001"
        assert b.parent == tmp_path / "mobaide_hooks_9002"


class TestWriteSessionHooksExtra:
    def test_extra_keys_merged_at_top_level_beside_hooks(self):
        path = hook_settings.write_session_hooks(
            "sid-1", port=9001, token="tok",
            extra={"fastMode": True, "ultracode": True},
        )
        doc = _load(path)
        assert doc["fastMode"] is True
        assert doc["ultracode"] is True
        # The merge augments the document — it must not displace ``hooks``.
        assert set(_registrations(doc)) == set(EXPECTED_REGISTRATIONS)


class TestWriteSessionHooksFailOpen:
    def test_fail_open_makes_every_hook_continue_on_failure(self):
        # In a Code Mode session a hook that fails or times out refuses the
        # tool call, so every hook must let Claude go on.
        path = hook_settings.write_session_hooks(
            "sid-1", port=9001, token="tok", fail_open=True,
        )
        registrations = _registrations(_load(path))
        assert set(registrations) == set(EXPECTED_REGISTRATIONS)
        assert all(hook["onFailure"] == "continue" for hook in registrations.values())

    def test_default_writes_no_on_failure_key(self):
        # ``onFailure`` needs Claude Code 2.1.295; an older CLI shows a
        # blocking invalid-settings dialog for a key it does not know.
        path = hook_settings.write_session_hooks("sid-1", port=9001, token="tok")
        for hook in _registrations(_load(path)).values():
            assert "onFailure" not in hook


class TestChatHookSettings:
    def test_registers_only_the_turn_hooks_for_the_session(self, tmp_path):
        # The ACP adapter reports a permission request and the agent's exit
        # itself, so ``Notification`` and ``SessionEnd`` must stay out: the
        # session reads neither. Each URL carries the session and its own kind,
        # as in a terminal session's file, and nothing is written to disk.
        doc = hook_settings.chat_hook_settings("a&b=c d", port=9100)

        registrations = _registrations(doc)
        assert {key: _query(hook)["hook"] for key, hook in registrations.items()} == {
            ("Stop", "*"): ["stop"],
            ("StopFailure", "*"): ["stop_failure"],
            ("UserPromptSubmit", "*"): ["prompt_submit"],
            ("PreToolUse", "*"): ["tool"],
        }
        for hook in registrations.values():
            parts = urlsplit(hook["url"])
            assert (parts.hostname, parts.port, parts.path) == ("127.0.0.1", 9100, "/internal/hook")
            assert parse_qs(parts.query)["session_id"] == ["a&b=c d"]
            assert "onFailure" not in hook
        assert list(tmp_path.iterdir()) == []

    def test_the_token_is_a_header_the_cli_fills_from_its_environment(self):
        # The adapter hands the object to the CLI as a ``--settings`` argument,
        # which every local user can read: a token in the URL, as in a terminal
        # session's file, would be public. The CLI expands ``$VAR`` in a header
        # only for a variable the hook lists in ``allowedEnvVars``.
        doc = hook_settings.chat_hook_settings("sid-1", port=9100)

        for hook in _registrations(doc).values():
            assert "token" not in _query(hook)
            assert hook["headers"] == {"X-Mobaide-Hook-Token": "$MOBAIDE_HOOK_TOKEN"}
            assert hook["allowedEnvVars"] == ["MOBAIDE_HOOK_TOKEN"]


class TestRemoveSessionHooks:
    def test_removes_existing_file(self):
        path = hook_settings.write_session_hooks("sid-1", port=9001, token="tok")
        assert path.exists()
        hook_settings.remove_session_hooks("sid-1", port=9001)
        assert not path.exists()


    def test_only_targets_the_named_session(self):
        keep = hook_settings.write_session_hooks("keep", port=9001, token="tok")
        drop = hook_settings.write_session_hooks("drop", port=9001, token="tok")
        hook_settings.remove_session_hooks("drop", port=9001)
        assert keep.exists()
        assert not drop.exists()


class TestSweepHooksDir:
    def test_removes_all_session_files_for_port(self):
        a = hook_settings.write_session_hooks("a", port=9001, token="tok")
        b = hook_settings.write_session_hooks("b", port=9001, token="tok")
        hook_settings.sweep_hooks_dir(port=9001)
        assert not a.exists()
        assert not b.exists()


    def test_does_not_touch_other_ports(self):
        keep = hook_settings.write_session_hooks("x", port=9002, token="tok")
        hook_settings.write_session_hooks("x", port=9001, token="tok")
        hook_settings.sweep_hooks_dir(port=9001)
        assert keep.exists()


# Every Junie event the config wires, and the gate kind its command posts. No
# ``SessionEnd``: Junie fires it on ``/restart`` too, and the relaunched Junie
# would run with the session's hooks gone.
EXPECTED_JUNIE_HOOKS = {
    "UserPromptSubmit": "prompt_submit",
    "PreToolUse": "tool",
    "PermissionRequest": "permission",
    "Stop": "stop",
    "StopFailure": "stop_failure",
}


def _junie_hooks(doc: dict) -> dict[str, dict]:
    """Flatten a Junie config into ``event -> the single hook dict``."""
    flat: dict[str, dict] = {}
    for event, entries in doc["hooks"].items():
        [entry] = entries
        [hook] = entry["hooks"]
        flat[event] = hook
    return flat


class TestWriteJunieSessionHooks:
    def test_each_event_runs_the_poster_with_its_session_and_kind(self):
        # The command is a shell line: a session id with spaces or shell
        # metacharacters must reach the poster as one argument.
        path = hook_settings.write_junie_session_hooks("a b;c", port=9100)

        hooks = _junie_hooks(_load(path))
        assert set(hooks) == set(EXPECTED_JUNIE_HOOKS)
        assert Path(hook_settings.JUNIE_HOOK_POST_SCRIPT).is_file()
        for event, hook in hooks.items():
            assert hook["type"] == "command"
            assert shlex.split(hook["command"]) == [
                sys.executable, "-I", hook_settings.JUNIE_HOOK_POST_SCRIPT,
                "9100", "a b;c", EXPECTED_JUNIE_HOOKS[event],
            ]

    def test_every_hook_is_async(self):
        # A sync ``PermissionRequest`` hook that exits 0 approves the action
        # with no dialog, and the poster always exits 0. Any entry without
        # ``async`` would let Junie run a command the user never approved.
        doc = hook_settings.junie_hook_config("sid-1", port=9100)

        for event, entries in doc["hooks"].items():
            for entry in entries:
                for hook in entry["hooks"]:
                    assert hook.get("async") is True, event

    @pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
    def test_file_is_owner_only_and_removed_with_the_session(self):
        # The session manager's cleanup and the startup sweep find the file by
        # the same path as a Claude settings file.
        path = hook_settings.write_junie_session_hooks("sid-1", port=9001)

        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        hook_settings.remove_session_hooks("sid-1", port=9001)
        assert not path.exists()


def _write_claude() -> Path:
    return hook_settings.write_session_hooks("sid-1", port=9001, token="tok")


def _write_junie() -> Path:
    return hook_settings.write_junie_session_hooks("sid-1", port=9001)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks and owners")
@pytest.mark.parametrize("write", [_write_claude, _write_junie], ids=["claude", "junie"])
class TestHooksDirectoryOwnership:
    """The hooks dir sits in the shared ``/tmp``. Its files name the commands
    Junie runs and the token URLs Claude posts to, so another local user must
    not be able to read or redirect them. The launchers treat ``OSError`` as
    "launch without hooks"."""

    def test_a_symlinked_hooks_dir_is_refused(self, tmp_path, write):
        elsewhere = tmp_path / "planted"
        elsewhere.mkdir()
        (tmp_path / "mobaide_hooks_9001").symlink_to(elsewhere, target_is_directory=True)

        with pytest.raises(OSError):
            write()

        assert list(elsewhere.iterdir()) == []

    def test_a_hooks_dir_of_another_user_is_refused(self, tmp_path, monkeypatch, write):
        hooks_dir = tmp_path / "mobaide_hooks_9001"
        hooks_dir.mkdir()
        other_uid = os.getuid() + 1
        monkeypatch.setattr(hook_settings.os, "getuid", lambda: other_uid)

        with pytest.raises(OSError):
            write()

        assert list(hooks_dir.iterdir()) == []

    def test_a_planted_symlink_in_place_of_the_file_is_not_followed(self, tmp_path, write):
        hooks_dir = tmp_path / "mobaide_hooks_9001"
        hooks_dir.mkdir(mode=0o700)
        victim = tmp_path / "victim"
        victim.write_text("keep", encoding="utf-8")
        (hooks_dir / "sid-1.json").symlink_to(victim)

        with pytest.raises(OSError):
            write()

        assert victim.read_text(encoding="utf-8") == "keep"


class TestKeptSessionsHooksDir:
    """An agent that keeps terminal sessions through its own restarts
    (``PERSIST_TERMINAL_SESSIONS``) passes a folder under its state prefix: a
    kept session still reads its file, and the temp folder of a service can
    go with the agent process."""

    @pytest.fixture
    def hooks_dir(self, tmp_path) -> Path:
        return hook_settings.persistent_hooks_dir(tmp_path / "state", 9001)

    def test_files_are_written_to_and_removed_from_that_folder(self, tmp_path, hooks_dir):
        claude = hook_settings.write_session_hooks(
            "claude-1", port=9001, token="tok", hooks_dir=hooks_dir,
        )
        junie = hook_settings.write_junie_session_hooks("junie-1", 9001, hooks_dir=hooks_dir)

        assert hooks_dir == tmp_path / "state" / "run" / "hooks-9001"
        assert (claude.parent, junie.parent) == (hooks_dir, hooks_dir)
        # Nothing goes to the temp folder any more.
        assert not (tmp_path / "mobaide_hooks_9001").exists()
        if sys.platform != "win32":
            assert stat.S_IMODE(os.stat(hooks_dir).st_mode) == 0o700
            assert stat.S_IMODE(os.stat(claude).st_mode) == 0o600

        hook_settings.remove_session_hooks("claude-1", 9001, hooks_dir=hooks_dir)

        assert not claude.exists()
        assert junie.exists()

    def test_the_start_sweep_keeps_the_files_of_sessions_that_were_taken_over(
        self, hooks_dir,
    ):
        kept = hook_settings.write_session_hooks(
            "kept", port=9001, token="tok", hooks_dir=hooks_dir,
        )
        orphan = hook_settings.write_session_hooks(
            "orphan", port=9001, token="tok", hooks_dir=hooks_dir,
        )
        elsewhere = hook_settings.write_session_hooks("kept", port=9001, token="tok")

        hook_settings.sweep_hooks_dir(9001, hooks_dir=hooks_dir, keep=frozenset({"kept"}))

        assert kept.exists()
        assert not orphan.exists()
        # The temp folder is another sweep's business.
        assert elsewhere.exists()
