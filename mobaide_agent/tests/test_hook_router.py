"""Tests for the local-only ``/internal/hook`` endpoint.

The endpoint hands Claude Code ``http`` hooks to the addressed session's
attention gate. It is reachable only from loopback and only with the per-agent
``app.state.hook_token``; it routes by the ``session_id`` query param and
classifies by the ``hook`` query param, both baked into each session's hook URL
at spawn.

Routing and classification are all this layer does — whether a hook becomes a
user-visible alert is the gate's decision, covered in ``test_attention_gate.py``.
These tests inject lightweight :class:`_FakeSession` stand-ins straight into
``app.state.session_manager._sessions`` (the same dict ``get_session`` reads) so
nothing spawns a real PTY.
"""
from __future__ import annotations

from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from mobaide.core.attention_gate import HookKind


class _FakeSession:
    """Records ``on_claude_hook`` calls without owning a real PTY.

    ``app.state.session_manager.get_session`` only does a dict lookup, and the
    hook handler only calls ``on_claude_hook`` on the result, so this is a
    faithful stand-in for the routing/guard behaviour under test.
    """

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.hooks: list[tuple[HookKind, dict[str, Any]]] = []

    def on_claude_hook(self, kind: HookKind, payload: dict[str, Any]) -> None:
        self.hooks.append((kind, payload))

    async def stop(self, force: bool = False) -> None:
        # The ``app`` fixture's teardown runs ``session_manager.shutdown()``,
        # which calls ``stop(force=True)`` on every registered session. A
        # no-op keeps these injected stand-ins compatible with that path.
        return None


def _register(app, *session_ids: str) -> dict[str, _FakeSession]:
    sessions = {sid: _FakeSession(sid) for sid in session_ids}
    app.state.session_manager._sessions.update(sessions)
    return sessions


def _hook_token(app) -> str:
    return app.state.hook_token


def _kinds(session: _FakeSession) -> list[HookKind]:
    return [kind for kind, _ in session.hooks]


async def _loopback_client(app, host: str = "127.0.0.1") -> AsyncClient:
    """An ``AsyncClient`` whose ASGI ``request.client.host`` is ``host``.

    httpx's ``ASGITransport`` defaults to ``("127.0.0.1", 123)`` which already
    passes the loopback guard; the explicit ``client`` arg lets the
    non-loopback test drive the 403 path.
    """
    transport = ASGITransport(app=app, client=(host, 12345))
    return AsyncClient(transport=transport, base_url="http://test")


class TestHookGuards:
    async def test_non_loopback_source_is_forbidden(self, app):
        _register(app, "s1")
        async with await _loopback_client(app, host="10.0.0.5") as c:
            resp = await c.post(
                "/internal/hook",
                params={"session_id": "s1", "token": _hook_token(app), "hook": "stop"},
                json={"hook_event_name": "Stop"},
            )
        assert resp.status_code == 403

    async def test_wrong_token_is_forbidden(self, app, client):
        sessions = _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={
                "session_id": "s1", "token": "not-the-real-token", "hook": "stop",
            },
            json={"hook_event_name": "Stop"},
        )
        assert resp.status_code == 403
        # The guard must reject before mutating any session state.
        assert sessions["s1"].hooks == []

    async def test_empty_token_is_forbidden(self, app, client):
        _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "s1", "token": "", "hook": "stop"},
            json={"hook_event_name": "Stop"},
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize(
        ("valid", "status", "routed"),
        [(True, 200, [HookKind.STOP]), (False, 403, [])],
        ids=["right-token", "wrong-token"],
    )
    async def test_token_in_the_header_is_checked_like_the_one_in_the_url(
        self, app, client, valid, status, routed,
    ):
        # A chat session's hook URL carries no token (``chat_hook_settings``):
        # the CLI sends it in this header.
        sessions = _register(app, "s1")
        token = _hook_token(app) if valid else "not-the-real-token"
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "s1", "hook": "stop"},
            headers={"X-Mobaide-Hook-Token": token},
            json={"hook_event_name": "Stop"},
        )
        assert resp.status_code == status
        assert _kinds(sessions["s1"]) == routed


class TestHookKindRouting:
    @pytest.mark.parametrize("kind", list(HookKind))
    async def test_every_baked_kind_routes(self, app, client, kind):
        sessions = _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={
                "session_id": "s1", "token": _hook_token(app), "hook": kind.value,
            },
            json={"hook_event_name": "Notification"},
        )
        assert resp.status_code == 200
        assert _kinds(sessions["s1"]) == [kind]


    async def test_payload_reaches_the_session_verbatim(self, app, client):
        # The gate's whole decision is payload fields, so the handler must not
        # filter or reshape them.
        sessions = _register(app, "s1")
        body = {
            "hook_event_name": "Stop",
            "prompt_id": "p-1",
            "stop_hook_active": False,
            "background_tasks": [{"status": "running"}],
        }
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "s1", "token": _hook_token(app), "hook": "stop"},
            json=body,
        )
        assert resp.status_code == 200
        assert sessions["s1"].hooks == [(HookKind.STOP, body)]

    @pytest.mark.parametrize(
        ("event_name", "kind"),
        [
            ("Notification", HookKind.PERMISSION),
            ("Stop", HookKind.STOP),
            ("UserPromptSubmit", HookKind.PROMPT_SUBMIT),
            ("SessionEnd", HookKind.END),
        ],
    )
    async def test_settings_without_the_param_fall_back_to_the_event_name(
        self, app, client, event_name, kind,
    ):
        # A session spawned before the agent upgraded has no ``hook`` param in
        # its URLs and must keep working for the rest of its life.
        sessions = _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "s1", "token": _hook_token(app)},
            json={"hook_event_name": event_name},
        )
        assert resp.status_code == 200
        assert _kinds(sessions["s1"]) == [kind]


class TestHookNoOps:
    async def test_unknown_session_id_is_200_noop(self, app, client):
        # No session registered under this id — a late hook after cleanup is
        # normal and must not error.
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "ghost", "token": _hook_token(app), "hook": "stop"},
            json={"hook_event_name": "Stop"},
        )
        assert resp.status_code == 200

    async def test_unknown_hook_param_is_200_noop(self, app, client):
        # An unroutable kind must not silently fall back to the event name: a
        # future hook we deliberately do not handle would then be mis-alerted.
        sessions = _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={
                "session_id": "s1", "token": _hook_token(app), "hook": "subagent_stop",
            },
            json={"hook_event_name": "Stop"},
        )
        assert resp.status_code == 200
        assert sessions["s1"].hooks == []


    async def test_non_json_body_does_not_500(self, app, client):
        # A malformed body must be treated as an unknown event (no
        # hook_event_name) → 200 no-op, never a 500 that would block Claude.
        sessions = _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "s1", "token": _hook_token(app)},
            content=b"not json",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 200
        assert sessions["s1"].hooks == []

    @pytest.mark.parametrize("body", [["Stop"], None])
    async def test_non_object_json_body_routes_with_an_empty_payload(
        self, app, client, body,
    ):
        # The kind comes from the URL, so a body that is valid JSON but not an
        # object still routes — normalized to ``{}`` rather than blowing up on
        # the first ``.get``.
        sessions = _register(app, "s1")
        resp = await client.post(
            "/internal/hook",
            params={"session_id": "s1", "token": _hook_token(app), "hook": "stop"},
            json=body,
        )
        assert resp.status_code == 200
        assert sessions["s1"].hooks == [(HookKind.STOP, {})]


class TestMultiSessionCorrelation:
    """A hook addressed to session A must reach A only.

    Session correlation is solved by baking the literal ``session_id`` into
    each session's hook URL (here, the query param). With two concurrent
    sessions registered, the endpoint must route purely on that id and never
    touch the other session.
    """

    async def test_hook_for_a_reaches_a_only(self, app, client):
        sessions = _register(app, "session-A", "session-B")

        resp = await client.post(
            "/internal/hook",
            params={
                "session_id": "session-A",
                "token": _hook_token(app),
                "hook": "permission",
            },
            json={"hook_event_name": "Notification"},
        )

        assert resp.status_code == 200
        assert _kinds(sessions["session-A"]) == [HookKind.PERMISSION]
        # The crux: session B must be completely untouched.
        assert sessions["session-B"].hooks == []


class _AdoptedSession(_FakeSession):
    """A terminal session that an earlier agent process started and this one
    took over (``PERSIST_TERMINAL_SESSIONS``). Its hooks still send the token
    of the process that started it."""

    def __init__(self, session_id: str, adopted_hook_token: str | None) -> None:
        super().__init__(session_id)
        self.adopted_hook_token = adopted_hook_token


class TestAdoptedSessionToken:
    """The token of an agent process that is gone opens the endpoint for the
    session that was started with it, and for nothing else."""

    @pytest.fixture
    def sessions(self, app) -> dict[str, _FakeSession]:
        sessions: dict[str, _FakeSession] = {
            "kept": _AdoptedSession("kept", "token-of-the-old-process"),
            "other-kept": _AdoptedSession("other-kept", "token-of-an-older-process"),
            "new": _FakeSession("new"),
        }
        app.state.session_manager._sessions.update(sessions)
        return sessions

    async def _post(self, client, session_id: str, token: str, **kwargs):
        return await client.post(
            "/internal/hook",
            params={"session_id": session_id, "token": token, "hook": "stop"},
            json={"hook_event_name": "Stop"},
            **kwargs,
        )

    async def test_the_old_token_is_accepted_for_its_own_session(
        self, app, client, sessions,
    ):
        resp = await self._post(client, "kept", "token-of-the-old-process")

        assert resp.status_code == 200
        assert _kinds(sessions["kept"]) == [HookKind.STOP]

    @pytest.mark.parametrize("session_id", ["other-kept", "new", "ghost", ""])
    async def test_the_old_token_opens_no_other_session(
        self, app, client, sessions, session_id,
    ):
        resp = await self._post(client, session_id, "token-of-the-old-process")

        assert resp.status_code == 403
        assert all(session.hooks == [] for session in sessions.values())

    async def test_this_process_token_still_works_for_a_kept_session(
        self, app, client, sessions,
    ):
        resp = await self._post(client, "kept", _hook_token(app))

        assert resp.status_code == 200
        assert _kinds(sessions["kept"]) == [HookKind.STOP]

    async def test_a_kept_session_without_a_recorded_token_accepts_no_empty_one(
        self, app, client,
    ):
        sessions = {"kept": _AdoptedSession("kept", None)}
        app.state.session_manager._sessions.update(sessions)

        resp = await self._post(client, "kept", "")

        assert resp.status_code == 403
        assert sessions["kept"].hooks == []

    async def test_the_old_token_does_not_lift_the_loopback_guard(self, app, sessions):
        async with await _loopback_client(app, host="10.0.0.5") as remote:
            resp = await self._post(remote, "kept", "token-of-the-old-process")

        assert resp.status_code == 403
        assert sessions["kept"].hooks == []

    async def test_session_end_removes_the_hook_file_from_the_kept_folder(
        self, app, client, sessions, tmp_path,
    ):
        from mobaide.core import hook_settings

        port = app.state.config.port
        app.state.hooks_dir = tmp_path / "run" / f"hooks-{port}"
        hook_file = hook_settings.write_session_hooks(
            "kept", port, "token-of-the-old-process", hooks_dir=app.state.hooks_dir,
        )

        resp = await client.post(
            "/internal/hook",
            params={"session_id": "kept", "token": "token-of-the-old-process", "hook": "end"},
            json={"hook_event_name": "SessionEnd"},
        )

        assert resp.status_code == 200
        assert not hook_file.exists()
