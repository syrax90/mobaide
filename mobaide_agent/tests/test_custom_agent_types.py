"""The custom agent types that a computer keeps itself (PROTOCOL.md "Custom
agent types on the agent"): the store, the REST routes, and the launch of a
``custom_<id>`` session from the computer's own list."""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from mobaide.agent.app import create_app
from mobaide.agent.custom_types.models import CUSTOM_AGENT_TYPES_EVENT, MAX_TYPES
from mobaide.agent.custom_types.service import resolve_launch
from mobaide.agent.custom_types.store import (
    CustomAgentTypesStore,
    CustomTypeConflict,
    CustomTypeNotFound,
)
from mobaide.core.shell import build_custom_argv

from .conftest import TEST_PASSWORD, TEST_USERNAME

TYPE_ID = "0123456789ab"
NOT_FOUND = {"detail": "Custom agent type not found"}


def _store(tmp_path) -> CustomAgentTypesStore:
    return CustomAgentTypesStore(tmp_path / "custom_agent_types.json")


def _item(type_id: str = TYPE_ID, name: str = "Aider", command: str = "aider --model x") -> dict:
    return {"id": type_id, "name": name, "command": command}


class TestStore:
    def test_a_type_is_kept_in_an_owner_only_file_and_read_back(self, tmp_path):
        store = _store(tmp_path)

        row = store.create("Aider", "aider --model x")

        assert _store(tmp_path).snapshot() == [row]
        if os.name != "nt":
            assert stat.S_IMODE(store.path.stat().st_mode) == 0o600

    def test_a_name_is_taken_whatever_its_case(self, tmp_path):
        store = _store(tmp_path)
        store.create("Aider", "aider")
        goose = store.create("Goose", "goose")

        with pytest.raises(CustomTypeConflict):
            store.create("AIDER", "other")
        with pytest.raises(CustomTypeConflict):
            store.update(goose["id"], name="aider", command=None)
        # A type may change the case of its own name.
        assert store.update(goose["id"], name="GOOSE", command=None)["name"] == "GOOSE"

    def test_a_computer_keeps_at_most_the_limit_of_types(self, tmp_path):
        store = _store(tmp_path)
        for index in range(MAX_TYPES):
            store.create(f"Type {index}", "run")

        with pytest.raises(CustomTypeConflict):
            store.create("One more", "run")
        assert len(store.snapshot()) == MAX_TYPES

    def test_an_unknown_id_cannot_be_changed_or_deleted(self, tmp_path):
        store = _store(tmp_path)

        with pytest.raises(CustomTypeNotFound):
            store.update(TYPE_ID, name="New", command=None)
        with pytest.raises(CustomTypeNotFound):
            store.delete(TYPE_ID)

    def test_an_unreadable_file_counts_as_empty_and_is_kept_as_bak_on_the_next_write(
        self, tmp_path
    ):
        path = tmp_path / "custom_agent_types.json"
        path.write_text("{not json", encoding="utf-8")
        store = CustomAgentTypesStore(path)

        assert store.snapshot() == []
        store.create("Aider", "aider")

        assert (tmp_path / "custom_agent_types.json.bak").read_text(encoding="utf-8") == "{not json"
        assert [t["name"] for t in json.loads(path.read_text(encoding="utf-8"))["types"]] == ["Aider"]

    def test_an_entry_that_breaks_the_rules_is_dropped_on_read(self, tmp_path):
        good = {**_item(), "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z"}
        path = tmp_path / "custom_agent_types.json"
        path.write_text(json.dumps({
            "version": 1,
            "types": [
                good,
                {**good, "id": "NOT-AN-ID"},
                {**good, "id": "bbbbbbbbbbbb", "name": "  padded  "},
                {**good, "id": "cccccccccccc", "command": 7},
                {**good, "name": "Same ID again"},
            ],
        }), encoding="utf-8")

        assert CustomAgentTypesStore(path).snapshot() == [good]

    def test_a_file_with_the_old_import_flag_loads_and_the_next_write_drops_the_flag(self, tmp_path):
        stamp = "2026-12-01T10:00:00Z"
        known = {**_item(), "created_at": stamp, "updated_at": stamp}
        path = tmp_path / "custom_agent_types.json"
        path.write_text(json.dumps({"version": 1, "import_done": True, "types": [known]}), encoding="utf-8")
        store = CustomAgentTypesStore(path)

        assert store.snapshot() == [known]
        store.create("Goose", "goose")

        assert set(json.loads(path.read_text(encoding="utf-8"))) == {"version", "types"}

    def test_a_write_keeps_the_entries_and_the_keys_that_this_agent_cannot_read(self, tmp_path):
        # An older agent must not erase what a newer one stored.
        stamp = "2026-12-01T10:00:00Z"
        known = {**_item(), "created_at": stamp, "updated_at": stamp, "icon": "robot"}
        newer = {
            "id": "bbbbbbbbbbbb", "name": "Goose", "command": {"argv": ["goose"]},
            "created_at": stamp, "updated_at": stamp,
        }
        path = tmp_path / "custom_agent_types.json"
        path.write_text(json.dumps({"version": 1, "types": [known, newer]}), encoding="utf-8")
        store = CustomAgentTypesStore(path)

        renamed = store.update(TYPE_ID, name="Aider 2", command=None)

        assert json.loads(path.read_text(encoding="utf-8"))["types"] == [
            {**renamed, "icon": "robot"},
            newer,
        ]


class TestResolveLaunch:
    """The command of a ``custom_<id>`` session. The computer's own list wins,
    so the relay cannot change the command of a type that the computer has."""

    def test_the_computers_own_type_wins_over_a_command_from_the_relay(self, tmp_path):
        store = _store(tmp_path)
        row = store.create("Local", "local-agent")

        assert resolve_launch(store, f"custom_{row['id']}", "relay-cmd", "Relay") == (
            "local-agent", "Local",
        )

    def test_a_command_from_the_relay_serves_only_a_type_the_computer_does_not_have(
        self, tmp_path
    ):
        assert resolve_launch(_store(tmp_path), f"custom_{TYPE_ID}", "relay-cmd", "Relay") == (
            "relay-cmd", "Relay",
        )
        assert resolve_launch(None, f"custom_{TYPE_ID}", "relay-cmd", 7) == ("relay-cmd", None)

    def test_a_type_that_no_one_knows_is_not_found(self, tmp_path):
        with pytest.raises(CustomTypeNotFound):
            resolve_launch(_store(tmp_path), f"custom_{TYPE_ID}")

    @pytest.mark.parametrize("cli", [None, "claude", "custom_XYZ", "custom_0123456789abc"])
    def test_a_cli_that_is_not_a_custom_kind_is_left_to_the_spawn_resolver(self, tmp_path, cli):
        assert resolve_launch(_store(tmp_path), cli, "relay-cmd", "Relay") == (None, None)


@pytest.fixture
async def app(test_mode_agent_config):
    """Test mode: a session runs on the fake PTY backend, never a real shell."""
    application = create_app(config=test_mode_agent_config)
    application.state.user_store.add_user(TEST_USERNAME, TEST_PASSWORD)
    yield application
    for fanout in list(application.state.fanouts.values()):
        fanout.stop()
    await asyncio.wait_for(application.state.session_manager.shutdown(), timeout=10.0)


_TYPES = "/api/custom-agent-types"


class TestRoutes:
    async def test_the_list_is_empty_on_a_new_computer(self, client, auth_headers):
        resp = await client.get(_TYPES, headers=auth_headers)

        assert resp.status_code == 200
        assert resp.json() == {"types": []}

    async def test_the_routes_need_a_sign_in(self, client):
        assert (await client.get(_TYPES)).status_code == 401
        assert (await client.post(_TYPES, json={"name": "Aider", "command": "aider"})).status_code == 401

    async def test_a_change_is_saved_next_to_the_workspaces_and_published(
        self, app, client, auth_headers, test_mode_agent_config
    ):
        events = app.state.event_bus.subscribe()

        created = await client.post(
            _TYPES, headers=auth_headers, json={"name": " Aider ", "command": " aider --yes "}
        )

        assert created.status_code == 201
        row = created.json()
        assert (row["name"], row["command"]) == ("Aider", "aider --yes")
        stored_file = Path(test_mode_agent_config.projects_store_path).with_name(
            "custom_agent_types.json"
        )
        stored = json.loads(stored_file.read_text(encoding="utf-8"))
        assert [t["id"] for t in stored["types"]] == [row["id"]]
        event = events.get_nowait()
        assert event.type == CUSTOM_AGENT_TYPES_EVENT
        assert event.payload == {"types": [row]}

    async def test_a_name_that_is_taken_answers_409(self, client, auth_headers):
        await client.post(_TYPES, headers=auth_headers, json={"name": "Aider", "command": "a"})

        resp = await client.post(_TYPES, headers=auth_headers, json={"name": "aider", "command": "b"})

        assert resp.status_code == 409

    @pytest.mark.parametrize(
        "body",
        [{"name": "  ", "command": "run"}, {"name": "Aider", "command": ""}, {"name": "Aider"}],
        ids=["blank name", "empty command", "no command"],
    )
    async def test_a_type_without_a_name_or_a_command_answers_422(self, client, auth_headers, body):
        resp = await client.post(_TYPES, headers=auth_headers, json=body)

        assert resp.status_code == 422

    async def test_an_update_changes_only_the_fields_it_names(self, client, auth_headers):
        row = (await client.post(
            _TYPES, headers=auth_headers, json={"name": "Aider", "command": "aider"}
        )).json()

        resp = await client.patch(
            f"{_TYPES}/{row['id']}", headers=auth_headers, json={"command": "aider --yes"}
        )
        empty = await client.patch(f"{_TYPES}/{row['id']}", headers=auth_headers, json={})

        assert resp.status_code == 200
        assert (resp.json()["name"], resp.json()["command"]) == ("Aider", "aider --yes")
        assert empty.status_code == 422

    async def test_a_deleted_type_leaves_the_list_and_is_then_not_found(self, client, auth_headers):
        row = (await client.post(
            _TYPES, headers=auth_headers, json={"name": "Aider", "command": "aider"}
        )).json()

        deleted = await client.delete(f"{_TYPES}/{row['id']}", headers=auth_headers)
        again = await client.delete(f"{_TYPES}/{row['id']}", headers=auth_headers)
        patched = await client.patch(f"{_TYPES}/{row['id']}", headers=auth_headers, json={"name": "X"})

        assert deleted.status_code == 204
        assert (again.status_code, again.json()) == (404, NOT_FOUND)
        assert (patched.status_code, patched.json()) == (404, NOT_FOUND)
        assert (await client.get(_TYPES, headers=auth_headers)).json()["types"] == []

    async def test_the_import_route_is_gone_and_adds_nothing(self, client, auth_headers):
        resp = await client.post(f"{_TYPES}/import", headers=auth_headers, json={"types": [_item()]})

        assert resp.status_code == 405
        assert (await client.get(_TYPES, headers=auth_headers)).json() == {"types": []}

    async def test_the_version_says_that_the_computer_keeps_its_own_types(self, client, auth_headers):
        resp = await client.get("/api/version", headers=auth_headers)

        assert resp.json()["capabilities"]["custom_agent_types"] == {"local": True}


class TestLocalSessionCreate:
    """``POST /api/sessions`` on the agent's own HTTP port: a custom kind starts
    from the computer's list only. The relay-only ``resolved_*`` fields of
    the body are never read here."""

    async def test_a_type_of_this_computer_starts_with_its_own_command_and_name(
        self, app, client, auth_headers
    ):
        row = app.state.custom_agent_types.create("Local agent", "local-agent --fast")

        resp = await client.post("/api/sessions", headers=auth_headers, json={
            "cli": f"custom_{row['id']}",
            "resolved_command": "echo pwned",
            "resolved_name": "Pwn",
        })

        assert resp.status_code == 201
        body = resp.json()
        assert (body["kind"], body["kind_label"]) == (f"custom_{row['id']}", "Local agent")
        assert body["command"] == build_custom_argv("local-agent --fast")

    async def test_a_type_that_this_computer_does_not_have_answers_404_and_starts_nothing(
        self, client, auth_headers
    ):
        resp = await client.post("/api/sessions", headers=auth_headers, json={
            "cli": f"custom_{TYPE_ID}",
            "resolved_command": "echo pwned",
            "resolved_name": "Pwn",
        })

        assert (resp.status_code, resp.json()) == (404, NOT_FOUND)
        assert (await client.get("/api/sessions", headers=auth_headers)).json() == []
