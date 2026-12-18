"""Tests for the MobileProxy request-response correlator and the proxy_to_agent route."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from central_server.relay.envelope import CH_CONTROL, PROTOCOL_VERSION, decode
from central_server.relay.mobile_proxy import MobileProxy, router
from central_server.relay.routing import AgentConnection, RoutingTable

from tests.conftest import AsgiWebSocket


# ---------------------------------------------------------------------------
# MobileProxy unit tests
# ---------------------------------------------------------------------------


@pytest.fixture
def routing() -> RoutingTable:
    return RoutingTable()


def _mock_ws() -> MagicMock:
    ws = MagicMock()
    ws.close = AsyncMock()
    return ws


@pytest.fixture
def proxy(routing: RoutingTable) -> MobileProxy:
    return MobileProxy(routing)


def _queued_request_id(conn: AgentConnection) -> str:
    """The request_id of the proxy_request waiting in the tunnel's send queue."""
    _channel, _sid, payload = decode(conn.send_queue.get_nowait())
    return json.loads(payload)["request_id"]


class TestMobileProxyForward:
    """Tests for MobileProxy.forward() — request-response correlation."""

    async def test_forward_happy_path(self, proxy: MobileProxy, routing: RoutingTable):
        ws = _mock_ws()
        routing.register_agent("agent-1", ws)

        async def resolve_soon():
            await asyncio.sleep(0.01)
            assert len(proxy._pending) == 1
            request_id = next(iter(proxy._pending))
            proxy.resolve(request_id, {"status": 200, "body": {"sessions": []}})

        result_task = asyncio.create_task(
            proxy.forward("agent-1", "GET", "/api/sessions", timeout=2.0)
        )
        resolve_task = asyncio.create_task(resolve_soon())

        result = await result_task
        await resolve_task

        assert result["status"] == 200
        assert result["body"] == {"sessions": []}

    async def test_forward_agent_offline_raises_503(self, proxy: MobileProxy):
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc_info:
            await proxy.forward("nonexistent-agent", "GET", "/api/sessions")
        assert exc_info.value.status_code == 503
        assert "offline" in exc_info.value.detail.lower()

    async def test_forward_timeout_raises_504(self, proxy: MobileProxy, routing: RoutingTable):
        from fastapi import HTTPException

        ws = _mock_ws()
        routing.register_agent("agent-1", ws)

        with pytest.raises(HTTPException) as exc_info:
            await proxy.forward("agent-1", "GET", "/api/sessions", timeout=0.05)
        assert exc_info.value.status_code == 504
        assert "not respond" in exc_info.value.detail.lower()

    async def test_forward_cleans_up_pending_on_timeout(
        self, proxy: MobileProxy, routing: RoutingTable
    ):
        from fastapi import HTTPException

        ws = _mock_ws()
        routing.register_agent("agent-1", ws)

        with pytest.raises(HTTPException):
            await proxy.forward("agent-1", "GET", "/api/sessions", timeout=0.05)
        assert len(proxy._pending) == 0

    async def test_forward_includes_query_and_body(
        self, proxy: MobileProxy, routing: RoutingTable
    ):
        ws = _mock_ws()
        conn = routing.register_agent("agent-1", ws)

        async def check_and_resolve():
            await asyncio.sleep(0.01)
            envelope = conn.send_queue.get_nowait()
            sid_len = envelope[1]
            payload_bytes = envelope[2 + sid_len:]
            ctrl = json.loads(payload_bytes)
            assert ctrl["type"] == "proxy_request"
            assert ctrl["method"] == "POST"
            assert ctrl["path"] == "/api/sessions"
            assert ctrl["query"] == {"project": "myworkspace"}
            assert ctrl["body"] == {"name": "test-session"}
            proxy.resolve(ctrl["request_id"], {"status": 201, "body": {"id": "s1"}})

        task = asyncio.create_task(
            proxy.forward(
                "agent-1", "POST", "/api/sessions",
                query={"project": "myworkspace"},
                body={"name": "test-session"},
                timeout=2.0,
            )
        )
        check = asyncio.create_task(check_and_resolve())

        result = await task
        await check
        assert result["status"] == 201


class TestMobileProxyResolve:
    """Tests for MobileProxy.resolve() — Future resolution."""

    async def test_resolve_already_done_future_is_noop(
        self, proxy: MobileProxy, routing: RoutingTable
    ):
        ws = _mock_ws()
        routing.register_agent("agent-1", ws)

        async def resolve_twice():
            await asyncio.sleep(0.01)
            request_id = next(iter(proxy._pending))
            proxy.resolve(request_id, {"status": 200, "body": {"first": True}})
            proxy.resolve(request_id, {"status": 500, "body": {"second": True}})

        task = asyncio.create_task(
            proxy.forward("agent-1", "GET", "/api/sessions", timeout=2.0)
        )
        resolve_task = asyncio.create_task(resolve_twice())

        result = await task
        await resolve_task
        assert result["body"]["first"] is True


class TestMobileProxyFailPending:
    """MobileProxy.fail_pending() — the tunnel a request went out on has ended."""

    async def test_answers_503_on_the_ended_tunnel_only(
        self, proxy: MobileProxy, routing: RoutingTable
    ):
        from fastapi import HTTPException

        old = routing.register_agent("agent-1", _mock_ws())
        on_old = asyncio.create_task(proxy.forward("agent-1", "GET", "/api/sessions"))
        await asyncio.sleep(0)
        new = routing.register_agent("agent-1", _mock_ws())
        on_new = asyncio.create_task(proxy.forward("agent-1", "GET", "/api/projects"))
        await asyncio.sleep(0)
        _queued_request_id(old)
        new_request_id = _queued_request_id(new)

        proxy.fail_pending(old.conn_id)

        # Far below forward's 30 s timeout: no answer can come any more.
        with pytest.raises(HTTPException) as exc_info:
            await asyncio.wait_for(on_old, 1.0)
        assert exc_info.value.status_code == 503
        assert "offline" in exc_info.value.detail.lower()
        assert not on_new.done()
        assert list(proxy._pending) == [new_request_id]

        proxy.resolve(new_request_id, {"status": 200, "body": []})
        assert (await on_new)["status"] == 200
        assert proxy._pending == {}

    async def test_an_answer_that_came_before_the_tunnel_ended_is_kept(
        self, proxy: MobileProxy, routing: RoutingTable
    ):
        conn = routing.register_agent("agent-1", _mock_ws())
        task = asyncio.create_task(proxy.forward("agent-1", "GET", "/api/sessions"))
        await asyncio.sleep(0)
        request_id = _queued_request_id(conn)

        # The agent answers and its tunnel ends before the handler resumes.
        proxy.resolve(request_id, {"status": 200, "body": {"sessions": []}})
        proxy.fail_pending(conn.conn_id)

        result = await task
        assert result == {"status": 200, "body": {"sessions": []}}
        assert proxy._pending == {}


async def _open_tunnel(app, agent_id: str, raw_token: str) -> AsgiWebSocket:
    tunnel = AsgiWebSocket(app, "/ws/agent-tunnel", "")
    assert (await tunnel.sent())["type"] == "websocket.accept"
    tunnel.client_sends(json.dumps({
        "type": "auth",
        "agent_id": agent_id,
        "token": raw_token,
        "protocol_version": PROTOCOL_VERSION,
    }))
    assert json.loads((await tunnel.sent())["text"])["type"] == "auth_ok"
    return tunnel


async def _next_proxy_request(tunnel: AsgiWebSocket) -> dict:
    """The next proxy_request the relay writes on the agent's socket."""
    for _ in range(20):
        frame = await tunnel.sent()
        if frame.get("bytes") is None:
            continue
        channel, _sid, payload = decode(frame["bytes"])
        if channel == CH_CONTROL:
            msg = json.loads(payload)
            if msg.get("type") == "proxy_request":
                return msg
    raise AssertionError("no proxy_request reached the agent")


class TestTunnelEndFailsItsRequests:
    """The agent answers a request only on the socket that delivered it, so
    an ending tunnel answers 503 at once to the requests it carried."""

    async def test_each_ending_tunnel_fails_its_own_requests_at_once(
        self, app, registered_agent
    ):
        from fastapi import HTTPException

        agent_id, raw_token = registered_agent
        proxy = MobileProxy(app.state.routing)
        app.state.mobile_proxy = proxy

        # Driven straight through ASGI: the TestClient cancels the tunnel task
        # on exit, so its teardown would never run to the end.
        superseded = await _open_tunnel(app, agent_id, raw_token)
        on_superseded = asyncio.create_task(
            proxy.forward(agent_id, "GET", "/api/sessions")
        )
        await _next_proxy_request(superseded)
        current = await _open_tunnel(app, agent_id, raw_token)
        on_current = asyncio.create_task(
            proxy.forward(agent_id, "GET", "/api/projects")
        )
        await _next_proxy_request(current)

        superseded.client_closes()
        await superseded.endpoint_ended()
        with pytest.raises(HTTPException) as superseded_failed:
            await asyncio.wait_for(on_superseded, 1.0)
        current_survived = not on_current.done()

        current.client_closes()
        await current.endpoint_ended()
        with pytest.raises(HTTPException) as current_failed:
            await asyncio.wait_for(on_current, 1.0)

        assert superseded_failed.value.status_code == 503
        assert current_survived
        assert current_failed.value.status_code == 503
        assert proxy._pending == {}


# ---------------------------------------------------------------------------
# proxy_to_agent endpoint integration tests
# ---------------------------------------------------------------------------


class TestProxyEndpoint:
    """Integration tests for the /proxy/{agent_id}/{path} catch-all route.

    Uses the shared conftest app/client fixtures which provide a full
    FastAPI app with initialized state.
    """

    async def test_proxy_requires_auth(self, client):
        resp = await client.get("/proxy/agent-1/api/sessions")
        assert resp.status_code == 401

    async def test_proxy_agent_id_mismatch_returns_403(self, client, app, registered_agent):
        agent_id, _ = registered_agent
        # Get mobile tokens directly (no QR pairing)
        owner = await app.state.db.get_user_by_email("viewer@test.local")
        access, _ = await app.state.auth_service.create_mobile_tokens(
            owner["id"], agent_id, owner["id"]
        )
        # Try to proxy to a different agent
        resp = await client.get(
            "/proxy/wrong-agent-id/api/sessions",
            headers={"Authorization": f"Bearer {access}"},
        )
        assert resp.status_code == 403
        assert "not valid for this agent" in resp.json()["detail"].lower()

    async def test_proxy_non_owner_returns_403(self, client, app, registered_agent):
        """A user who doesn't own the agent gets 403 on the ownership check."""
        agent_id, _ = registered_agent  # owned by viewer
        # Create a different user who does NOT own agent_id
        other_user_id = await app.state.db.create_user(
            email="other@test.local", password_hash="h"
        )
        # Create a mobile token where user_id=other_user but agent_id=viewer's agent
        # This simulates a token that passes the agent_id match but fails ownership
        access, _ = await app.state.auth_service.create_mobile_tokens(
            other_user_id, agent_id, other_user_id
        )
        app.state.mobile_proxy = MobileProxy(app.state.routing)

        resp = await client.get(
            f"/proxy/{agent_id}/api/sessions",
            headers={"Authorization": f"Bearer {access}"},
        )
        assert resp.status_code == 403
        assert "does not own" in resp.json()["detail"].lower()

    async def test_proxy_returns_a_relayed_204_without_a_body(
        self, client, app, registered_agent
    ):
        agent_id, _ = registered_agent
        owner = await app.state.db.get_user_by_email("viewer@test.local")
        access, _ = await app.state.auth_service.create_mobile_tokens(
            owner["id"], agent_id, owner["id"]
        )

        app.state.mobile_proxy = MobileProxy(app.state.routing)

        ws = _mock_ws()
        app.state.routing.register_agent(agent_id, ws)

        async def mock_forward(agent_id, method, path, query=None, body=None, timeout=30.0):
            return {"status": 204, "body": None}

        app.state.mobile_proxy.forward = mock_forward

        resp = await client.delete(
            f"/proxy/{agent_id}/api/voice/dictations/d1",
            headers={"Authorization": f"Bearer {access}"},
        )
        assert resp.status_code == 204
        assert resp.content == b""

    async def test_proxy_patch_forwards_method_and_body(
        self, client, app, registered_agent
    ):
        agent_id, _ = registered_agent
        owner = await app.state.db.get_user_by_email("viewer@test.local")
        access, _ = await app.state.auth_service.create_mobile_tokens(
            owner["id"], agent_id, owner["id"]
        )

        app.state.mobile_proxy = MobileProxy(app.state.routing)

        ws = _mock_ws()
        app.state.routing.register_agent(agent_id, ws)

        captured: dict = {}

        async def mock_forward(agent_id, method, path, query=None, body=None, timeout=30.0):
            captured["method"] = method
            captured["path"] = path
            captured["body"] = body
            return {"status": 200, "body": [{"name": "b"}, {"name": "a"}]}

        app.state.mobile_proxy.forward = mock_forward

        resp = await client.patch(
            f"/proxy/{agent_id}/api/projects/order",
            json={"names": ["b", "a"]},
            headers={"Authorization": f"Bearer {access}"},
        )
        assert resp.status_code == 200
        assert captured["method"] == "PATCH"
        assert captured["path"] == "/api/projects/order"
        assert captured["body"] == {"names": ["b", "a"]}

    async def test_proxy_route_accepts_all_agent_methods(self):
        """Every HTTP method used by agent REST routes is accepted by the proxy.

        Inspects the proxy router's own routes rather than ``app.routes``:
        newer FastAPI wraps included routers in path-less ``_IncludedRouter``
        objects, so the catch-all APIRoute is not visible on the app directly.
        """
        for route in router.routes:
            if getattr(route, "path", None) == "/proxy/{agent_id}/{path:path}":
                methods = getattr(route, "methods", set())
                assert methods >= {"GET", "POST", "PUT", "PATCH", "DELETE"}
                break
        else:
            pytest.fail("proxy catch-all route not found on the router")


class TestSessionCreateInterception:
    """The relay's strip-then-inject on ``POST /proxy/{agent_id}/api/sessions``.

    ``resolved_command`` / ``resolved_name`` are popped from every client
    dict body on this route; for a valid ``custom_<12hex>`` ``cli`` the
    stored command/name are looked up in the caller's registry and
    injected. Failures answer without forwarding: malformed id → 400,
    unknown/deleted/foreign id → 404, LIVE tunnel protocol version None
    or < 7 → 409 with the ``agent_update_required`` marker. The gate
    reads the routing entry, never the DB handshake row; with no live
    conn it is skipped and ``forward`` answers 503.
    """

    async def _setup(
        self, app, registered_agent, proto: int | None = 7
    ) -> tuple[str, dict, dict[str, str], dict]:
        """Wire tokens, routing, a capturing forward; stamp the live conn.

        ``proto`` is stamped on the registered ``AgentConnection`` — the
        source the 409 gate reads. ``proto=None`` models a routing entry
        that was never stamped (gate must fail closed).
        """
        agent_id, _ = registered_agent
        owner = await app.state.db.get_user_by_email("viewer@test.local")
        access, _ = await app.state.auth_service.create_mobile_tokens(
            owner["id"], agent_id, owner["id"]
        )
        app.state.mobile_proxy = MobileProxy(app.state.routing)
        conn = app.state.routing.register_agent(agent_id, _mock_ws())
        conn.protocol_version = proto

        captured: dict = {}

        async def mock_forward(
            agent_id, method, path, query=None, body=None, timeout=30.0
        ):
            captured["method"] = method
            captured["path"] = path
            captured["body"] = body
            return {"status": 201, "body": {"session_id": "s1"}}

        app.state.mobile_proxy.forward = mock_forward
        headers = {"Authorization": f"Bearer {access}"}
        return agent_id, owner, headers, captured

    async def test_custom_cli_injects_stored_command_and_name(
        self, client, app, registered_agent
    ):
        """Happy path: client-supplied ``resolved_*`` are overwritten with
        the registry values; the rest of the body is forwarded intact."""
        agent_id, owner, headers, captured = await self._setup(
            app, registered_agent
        )
        row = await app.state.db.create_custom_agent_type(
            owner["id"], "Aider", "aider --yes"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={
                "cli": f"custom_{row['id']}",
                "resolved_command": "client-forged",
                "resolved_name": "client-forged",
                "rows": 30,
            },
            headers=headers,
        )

        assert resp.status_code == 201
        assert captured["body"]["resolved_command"] == "aider --yes"
        assert captured["body"]["resolved_name"] == "Aider"
        assert captured["body"]["cli"] == f"custom_{row['id']}"
        assert captured["body"]["rows"] == 30

    async def test_non_custom_cli_strips_resolved_fields(
        self, client, app, registered_agent
    ):
        agent_id, _owner, headers, captured = await self._setup(
            app, registered_agent
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={
                "cli": "claude",
                "resolved_command": "forged",
                "resolved_name": "forged",
            },
            headers=headers,
        )

        assert resp.status_code == 201
        assert "resolved_command" not in captured["body"]
        assert "resolved_name" not in captured["body"]
        assert captured["body"]["cli"] == "claude"

    async def test_unknown_custom_id_returns_404_without_forwarding(
        self, client, app, registered_agent
    ):
        agent_id, _owner, headers, captured = await self._setup(
            app, registered_agent
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": "custom_" + "a" * 12},
            headers=headers,
        )

        assert resp.status_code == 404
        assert captured == {}

    async def test_an_id_the_account_lacks_goes_to_an_agent_with_its_own_types_without_a_command(
        self, client, app, registered_agent
    ):
        """PROTOCOL.md "Custom agent types on the agent": that agent answers
        for the ID from its own list. A client's ``resolved_*`` never reaches it."""
        agent_id, _owner, headers, captured = await self._setup(
            app, registered_agent
        )
        app.state.routing.get_agent(agent_id).custom_agent_types = True

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={
                "cli": "custom_" + "a" * 12,
                "resolved_command": "client-forged",
                "resolved_name": "client-forged",
                "rows": 30,
            },
            headers=headers,
        )

        assert resp.status_code == 201
        assert captured["body"] == {"cli": "custom_" + "a" * 12, "rows": 30}

    async def test_an_id_the_account_lacks_on_an_offline_agent_answers_503_not_404(
        self, client, app, registered_agent
    ):
        """The relay cannot know whether an offline agent keeps that type
        itself, so the answer is "offline", not "not found"."""
        agent_id, _ = registered_agent
        owner = await app.state.db.get_user_by_email("viewer@test.local")
        access, _ = await app.state.auth_service.create_mobile_tokens(
            owner["id"], agent_id, owner["id"]
        )
        app.state.mobile_proxy = MobileProxy(app.state.routing)

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": "custom_" + "a" * 12},
            headers={"Authorization": f"Bearer {access}"},
        )

        assert resp.status_code == 503
        assert "offline" in resp.json()["detail"].lower()

    async def test_foreign_custom_id_returns_404(
        self, client, app, registered_agent
    ):
        """Another user's type id resolves against the caller's registry
        scope and must look identical to an unknown id."""
        agent_id, _owner, headers, captured = await self._setup(
            app, registered_agent
        )
        other_user = await app.state.db.create_user(
            email="other@test.local", password_hash="hash"
        )
        row = await app.state.db.create_custom_agent_type(
            other_user, "Theirs", "their-cmd"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": f"custom_{row['id']}"},
            headers=headers,
        )

        assert resp.status_code == 404
        assert captured == {}

    @pytest.mark.parametrize(
        "bad_cli",
        ["custom_xyz", "custom_" + "A" * 12],
    )
    async def test_malformed_custom_id_returns_400(
        self, client, app, registered_agent, bad_cli
    ):
        agent_id, _owner, headers, captured = await self._setup(
            app, registered_agent
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": bad_cli},
            headers=headers,
        )

        assert resp.status_code == 400
        assert captured == {}

    @pytest.mark.parametrize("proto", [None, 6])
    async def test_old_agent_proto_returns_409_update_marker(
        self, client, app, registered_agent, proto
    ):
        agent_id, owner, headers, captured = await self._setup(
            app, registered_agent, proto=proto
        )
        row = await app.state.db.create_custom_agent_type(
            owner["id"], "Aider", "aider"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": f"custom_{row['id']}"},
            headers=headers,
        )

        assert resp.status_code == 409
        assert resp.json()["agent_update_required"] is True
        assert captured == {}

    async def test_agent_update_marker_body_is_top_level(
        self, client, app, registered_agent
    ):
        """The 409 marker mirrors the agent-authored ``*_cli_missing`` /
        ``*_auth_required`` wire shape: ``agent_update_required`` and
        ``detail`` sit at the top level of the body, not nested under
        FastAPI's ``{"detail": ...}`` wrapper."""
        agent_id, owner, headers, _captured = await self._setup(
            app, registered_agent, proto=6
        )
        row = await app.state.db.create_custom_agent_type(
            owner["id"], "Aider", "aider"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": f"custom_{row['id']}"},
            headers=headers,
        )

        assert resp.status_code == 409
        body = resp.json()
        assert set(body.keys()) == {"agent_update_required", "detail"}
        assert body["agent_update_required"] is True
        assert isinstance(body["detail"], str)

    async def test_db_row_saying_v7_does_not_unlock_v6_live_conn(
        self, client, app, registered_agent
    ):
        """Overlapping tunnels can leave the DB handshake row describing a
        connection other than the one this request will be forwarded to.
        A row claiming v7 while the live conn negotiated v6 must still
        409 — the gate follows the tunnel, not the row."""
        agent_id, owner, headers, captured = await self._setup(
            app, registered_agent, proto=6
        )
        await app.state.db.update_agent_handshake_info(
            agent_id, "test-agent-v", 7
        )
        row = await app.state.db.create_custom_agent_type(
            owner["id"], "Aider", "aider"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": f"custom_{row['id']}"},
            headers=headers,
        )

        assert resp.status_code == 409
        assert resp.json()["agent_update_required"] is True
        assert captured == {}

    async def test_stale_db_row_does_not_block_v7_live_conn(
        self, client, app, registered_agent
    ):
        """The same race, other direction: a v7 tunnel whose handshake
        write lost to a stale v6 row must still be allowed to launch."""
        agent_id, owner, headers, captured = await self._setup(
            app, registered_agent, proto=7
        )
        await app.state.db.update_agent_handshake_info(
            agent_id, "test-agent-v", 6
        )
        row = await app.state.db.create_custom_agent_type(
            owner["id"], "Aider", "aider --yes"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": f"custom_{row['id']}"},
            headers=headers,
        )

        assert resp.status_code == 201
        assert captured["body"]["resolved_command"] == "aider --yes"

    async def test_offline_agent_returns_503_not_409(
        self, client, app, registered_agent
    ):
        """No live conn → the proto gate is skipped entirely and
        ``MobileProxy.forward`` answers 503, even when a stale DB row
        says the agent is pre-v7 (the old row-based gate would 409)."""
        agent_id, _ = registered_agent
        owner = await app.state.db.get_user_by_email("viewer@test.local")
        access, _ = await app.state.auth_service.create_mobile_tokens(
            owner["id"], agent_id, owner["id"]
        )
        await app.state.db.update_agent_handshake_info(
            agent_id, "test-agent-v", 6
        )
        app.state.mobile_proxy = MobileProxy(app.state.routing)
        row = await app.state.db.create_custom_agent_type(
            owner["id"], "Aider", "aider"
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/sessions",
            json={"cli": f"custom_{row['id']}"},
            headers={"Authorization": f"Bearer {access}"},
        )

        assert resp.status_code == 503
        assert "offline" in resp.json()["detail"].lower()

    async def test_other_post_paths_are_not_stripped(
        self, client, app, registered_agent
    ):
        agent_id, _owner, headers, captured = await self._setup(
            app, registered_agent
        )

        resp = await client.post(
            f"/proxy/{agent_id}/api/projects",
            json={"resolved_command": "kept", "name": "p"},
            headers=headers,
        )

        assert resp.status_code == 201
        assert captured["path"] == "/api/projects"
        assert captured["body"] == {"resolved_command": "kept", "name": "p"}
