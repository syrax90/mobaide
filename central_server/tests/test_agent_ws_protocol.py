"""Cover the protocol-version handshake on ``/ws/agent-tunnel``:

* Compatible ``protocol_version`` -> ``auth_ok`` carrying server version
  fields and (optional) manifest pointer, and the negotiated version
  stamped on the live routing entry.
* Unsupported ``protocol_version`` -> ``incompatible`` text frame followed
  by close code ``PROTOCOL_INCOMPATIBLE_CLOSE_CODE`` (4002), no agent
  registration.
* The reported agent version and capabilities persisted on the agent row.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from central_server import __version__
from central_server.manifest.store import ManifestStore, canonical_json
from central_server.relay import mobile_ws
from central_server.relay.envelope import (
    MIN_CLIENT_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
)
from central_server.relay.routing import (
    WS_CLOSE_AGENT_TRANSIENT_OFFLINE,
    MobileClient,
    UserClient,
)

from tests.conftest import AsgiWebSocket


class TestAgentTunnelProtocolHandshake:
    @pytest.mark.parametrize("version", [6, 7, 10])
    def test_unsupported_protocol_version_closes_with_4002(
        self, app, registered_agent, version,
    ):
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": version,
            }))
            # Server first sends the textual ``incompatible`` frame …
            incompat = json.loads(ws.receive_text())
            assert incompat["type"] == "incompatible"
            assert incompat["min_client_version"] == 8
            assert incompat["server_protocol_versions"] == [8, 9]
            # … then closes with the protocol-incompatible code.
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_text()
            assert excinfo.value.code == 4002

        # The agent must NOT have been registered in routing — the 4002
        # close happens *before* register_agent in the production code.
        assert app.state.routing.is_agent_online(agent_id) is False

    def test_incompatible_payload_carries_manifest_url_hint(
        self, app, registered_agent,
    ):
        """The 4002 rejection JSON must include a relative ``manifest_url``
        pointing at the HTTPS-bootstrap endpoint so a wire-incompatible
        agent can self-heal without operator intervention.

        The path stays relative — the agent resolves it against the
        relay's own HTTPS origin (the trust anchor is the manifest
        signature). Future relocations of the endpoint only need a
        server-side change.
        """
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": 99,
            }))
            incompat = json.loads(ws.receive_text())
            assert incompat["type"] == "incompatible"
            # Exact path — this is the contract the agent's
            # ``_resolve_manifest_url_with_hint`` validates against
            # ``hint.startswith("/")``.
            assert incompat["manifest_url"] == "/api/v1/agent/manifest.json"

    @pytest.mark.parametrize("version", [8, 9])
    def test_compatible_protocol_version_emits_auth_ok_with_version_fields(
        self, app, registered_agent, version,
    ):
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": version,
                "agent_version": "0.1.0",
                "capabilities": {},
            }))
            resp = json.loads(ws.receive_text())
            assert resp["type"] == "auth_ok"
            assert resp["server_version"] == __version__
            assert resp["server_protocol_versions"] == list(
                SUPPORTED_PROTOCOL_VERSIONS,
            )
            assert resp["min_client_protocol_version"] == MIN_CLIENT_PROTOCOL_VERSION
            assert resp["capabilities"] == {"plaintext_streams": True, "rich_answers": True}
            # No manifest_store wired -> manifest fields stay null.
            assert resp["latest_agent_version"] is None
            assert resp["manifest_body"] is None
            assert resp["manifest_signature"] is None

    def test_auth_ok_carries_the_rich_answers_kill_switch(self, app, registered_agent):
        app.state.config = dataclasses.replace(app.state.config, rich_answers_enabled=False)
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            resp = json.loads(ws.receive_text())

        assert resp["type"] == "auth_ok"
        assert resp["capabilities"] == {"plaintext_streams": True, "rich_answers": False}

    def test_handshake_stamps_negotiated_version_on_routing_entry(
        self, app, registered_agent,
    ):
        """The live ``AgentConnection`` carries the tunnel's own negotiated
        version — the source the relay's custom-kind 409 gate reads
        instead of the DB handshake row, which an overlapping tunnel can
        leave describing the other connection."""
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

            conn = app.state.routing.get_agent(agent_id)
            assert conn is not None
            assert conn.protocol_version == PROTOCOL_VERSION

    def test_missing_protocol_version_defaults_to_incompatible(
        self, app, registered_agent,
    ):
        # The legacy default (``protocol_version=1``) the parser falls back to
        # for a missing field is no longer in ``SUPPORTED_PROTOCOL_VERSIONS``, so
        # a pre-handshake build with no ``protocol_version`` is rejected here.
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
            }))
            incompat = json.loads(ws.receive_text())
            assert incompat["type"] == "incompatible"

    def test_auth_ok_carries_manifest_body_when_store_populated(
        self, app, registered_agent, tmp_path,
    ):
        agent_id, raw_token = registered_agent
        private = Ed25519PrivateKey.generate()
        body = {
            "version": "0.9.9",
            "tarball_url": "file:///tmp/agent.tar.gz",
            "tarball_sha256": "0" * 64,
            "wheel_url": "file:///tmp/agent.whl",
            "wheel_sha256": "1" * 64,
            "released_at": "2026-04-26T00:00:00+00:00",
        }
        sig_b64 = base64.b64encode(private.sign(canonical_json(body))).decode()
        store = ManifestStore(tmp_path / "manifest.json")
        store.write(body, sig_b64)
        app.state.manifest_store = store

        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            resp = json.loads(ws.receive_text())
            assert resp["type"] == "auth_ok"
            assert resp["latest_agent_version"] == "0.9.9"
            assert resp["manifest_body"] == body
            assert resp["manifest_signature"] == sig_b64


class TestHandshakeVersionPersisted:
    """The auth handshake is the SoT for the agent's reported version.
    Cover the end-to-end DB write triggered by a successful auth, the
    COALESCE-preserves-existing semantic on a follow-up auth that omits
    the field, and the string-validation guard against non-string
    ``agent_version`` payloads.
    """

    async def test_reauth_without_agent_version_preserves_stored_value(
        self, app, registered_agent, db,
    ):
        """Regression: a follow-up reconnect whose auth payload omits
        ``agent_version`` must not wipe the value persisted by an
        earlier handshake — the agent's relay reconnect logic relies
        on this COALESCE semantic so an in-progress upgrade where the
        binary briefly forgets to send the field doesn't erase the
        last good value the dashboard is showing.
        """
        agent_id, raw_token = registered_agent
        client = TestClient(app)

        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
                "agent_version": "0.3.0",
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
                # No agent_version field at all.
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

        agent = await db.get_agent(agent_id)
        assert agent["agent_version"] == "0.3.0"
        assert agent["agent_protocol_version"] == PROTOCOL_VERSION

    async def test_non_string_agent_version_does_not_clobber(
        self, app, registered_agent, db,
    ):
        """The string-validation guard in agent_ws coerces a non-string
        (or empty-string) ``agent_version`` to None before calling
        ``update_agent_handshake_info``, so COALESCE preserves whatever
        was stored before. This test starts from a clean row (NULL) to
        prove the write itself skips the field — the value stays NULL
        rather than being persisted as ``"5"`` or ``""``.
        """
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
                "agent_version": 5,  # int, not a string
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

        agent = await db.get_agent(agent_id)
        assert agent["agent_version"] is None
        # Protocol version is still captured because it has its own
        # ``_coerce_int`` path, not the string guard.
        assert agent["agent_protocol_version"] == PROTOCOL_VERSION

    async def test_successful_auth_populates_last_seen_at(
        self, app, registered_agent, db,
    ):
        """Regression for the coalesced-write perf change: the connect
        path used to call ``touch_agent_last_seen`` separately before
        the version persistence; now ``update_agent_handshake_info``
        bumps ``last_seen_at`` itself in the same UPDATE+commit. Verify
        end-to-end that a fresh agent (``last_seen_at IS NULL`` after
        ``register_agent``) gets its ``last_seen_at`` populated by the
        auth handshake alone — no other write site on the connect path.
        """
        agent_id, raw_token = registered_agent

        before = await db.get_agent(agent_id)
        assert before is not None
        assert before["last_seen_at"] is None

        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
                "agent_version": "0.3.0",
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

        after = await db.get_agent(agent_id)
        assert after["last_seen_at"] is not None
        assert after["agent_version"] == "0.3.0"
        assert after["agent_protocol_version"] == PROTOCOL_VERSION


class TestAgentUninstallHandshake:
    """A removed agent with an uninstall request gets the command as its
    auth reply; the ``uninstall`` capability in the auth message is
    persisted for the clients' checkbox."""

    async def test_removed_agent_with_request_gets_agent_uninstall(
        self, app, registered_agent, db,
    ):
        agent_id, raw_token = registered_agent
        await db.record_uninstall_request(agent_id)
        await db.delete_agent(agent_id)

        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
            }))
            assert json.loads(ws.receive_text()) == {"type": "agent_uninstall"}
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_text()
            assert excinfo.value.code == 4001

        assert app.state.routing.is_agent_online(agent_id) is False

    @pytest.mark.parametrize(
        ("version", "reply"),
        [(9, {"type": "agent_uninstall"}), (8, None)],
        ids=["still v9", "went back to v8"],
    )
    async def test_an_unlink_reaches_a_removed_agent_only_while_it_unlinks(
        self, app, registered_agent, client, api_auth_headers, version, reply,
    ):
        """An agent of version 8 would delete itself from its host. The owner
        only took the agent out of the account."""
        agent_id, raw_token = registered_agent
        relay = TestClient(app)

        def authenticate(ws, protocol_version: int) -> None:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": protocol_version,
            }))

        with relay.websocket_connect("/ws/agent-tunnel") as ws:
            authenticate(ws, 9)
            assert json.loads(ws.receive_text())["type"] == "auth_ok"
        resp = await client.delete(f"/api/agents/{agent_id}", headers=api_auth_headers)
        assert resp.status_code == 204

        with relay.websocket_connect("/ws/agent-tunnel") as ws:
            authenticate(ws, version)
            if reply is not None:
                assert json.loads(ws.receive_text()) == reply
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_text()
            assert excinfo.value.code == 4001

    async def test_wrong_token_for_removed_agent_is_a_plain_auth_failure(
        self, app, registered_agent, db,
    ):
        agent_id, _ = registered_agent
        await db.record_uninstall_request(agent_id)
        await db.delete_agent(agent_id)

        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": "guessed-token",
                "protocol_version": PROTOCOL_VERSION,
            }))
            with pytest.raises(WebSocketDisconnect) as excinfo:
                ws.receive_text()
            assert excinfo.value.code == 4001
            assert excinfo.value.reason == "Invalid agent credentials"

    @pytest.mark.parametrize(
        ("capabilities", "expected"),
        [
            ({"uninstall": True}, 1),
            ({"uninstall": "true"}, 0),
        ],
    )
    async def test_uninstall_capability_is_persisted_only_when_true(
        self, app, registered_agent, db, capabilities, expected,
    ):
        agent_id, raw_token = registered_agent
        client = TestClient(app)
        with client.websocket_connect("/ws/agent-tunnel") as ws:
            ws.send_text(json.dumps({
                "type": "auth",
                "agent_id": agent_id,
                "token": raw_token,
                "protocol_version": PROTOCOL_VERSION,
                "capabilities": capabilities,
            }))
            assert json.loads(ws.receive_text())["type"] == "auth_ok"

        assert (await db.get_agent(agent_id))["supports_uninstall"] == expected


class TestAgentDeviceOrdersHandshake:
    """Clients send and queue no device order to an agent whose list entry
    lacks ``supports_device_orders`` (PROTOCOL.md, "Secure channel device
    management", Capability), so the flag must follow the build that last
    connected."""

    async def test_capability_reaches_the_agent_list_and_a_reconnect_without_it_clears_it(
        self, app, registered_agent, client, api_auth_headers,
    ):
        agent_id, raw_token = registered_agent
        relay = TestClient(app)
        listed = []
        for capabilities in (
            {"secure_channel": True, "device_orders": True},
            {"secure_channel": True},
        ):
            with relay.websocket_connect("/ws/agent-tunnel") as ws:
                ws.send_text(json.dumps({
                    "type": "auth",
                    "agent_id": agent_id,
                    "token": raw_token,
                    "protocol_version": PROTOCOL_VERSION,
                    "capabilities": capabilities,
                }))
                assert json.loads(ws.receive_text())["type"] == "auth_ok"
            resp = await client.get("/api/agents", headers=api_auth_headers)
            by_id = {a["agent_id"]: a for a in resp.json()}
            listed.append(by_id[agent_id]["supports_device_orders"])

        assert listed == [True, False]


class TestAgentUninstallOrderHandshake:
    """A phone offers the uninstall order only for an agent whose list entry
    has ``supports_uninstall_order``, so the flag must follow the build that
    last connected (PROTOCOL.md, "Unlink and uninstall")."""

    async def test_capability_reaches_the_agent_list_apart_from_the_old_one_and_a_downgrade_clears_it(
        self, app, registered_agent, client, api_auth_headers,
    ):
        agent_id, raw_token = registered_agent
        relay = TestClient(app)
        listed = []
        for version, capabilities in (
            (9, {"uninstall_order": True}),
            (8, {"uninstall": True}),
            (9, {"uninstall_order": "true"}),
        ):
            with relay.websocket_connect("/ws/agent-tunnel") as ws:
                ws.send_text(json.dumps({
                    "type": "auth",
                    "agent_id": agent_id,
                    "token": raw_token,
                    "protocol_version": version,
                    "capabilities": capabilities,
                }))
                assert json.loads(ws.receive_text())["type"] == "auth_ok"
            resp = await client.get("/api/agents", headers=api_auth_headers)
            by_id = {a["agent_id"]: a for a in resp.json()}
            listed.append((
                by_id[agent_id]["supports_uninstall_order"],
                by_id[agent_id]["supports_uninstall"],
            ))

        assert listed == [(True, False), (False, True), (False, False)]


class TestAgentApprovalTicketsHandshake:
    """An approving phone makes a ticket only for an agent whose list entry
    has ``supports_approval_tickets``, and sends an add order to the others
    (PROTOCOL.md, "Secure channel device approval", Capability). So the flag
    must follow the build that last connected, apart from the order flag."""

    async def test_capability_reaches_the_agent_list_apart_from_device_orders_and_a_downgrade_clears_it(
        self, app, registered_agent, client, api_auth_headers,
    ):
        agent_id, raw_token = registered_agent
        relay = TestClient(app)
        listed = []
        for capabilities in (
            {"device_orders": True, "approval_tickets": True},
            {"device_orders": True},
            {"approval_tickets": True},
            {"device_orders": True, "approval_tickets": "true"},
        ):
            with relay.websocket_connect("/ws/agent-tunnel") as ws:
                ws.send_text(json.dumps({
                    "type": "auth",
                    "agent_id": agent_id,
                    "token": raw_token,
                    "protocol_version": PROTOCOL_VERSION,
                    "capabilities": capabilities,
                }))
                assert json.loads(ws.receive_text())["type"] == "auth_ok"
            resp = await client.get("/api/agents", headers=api_auth_headers)
            by_id = {a["agent_id"]: a for a in resp.json()}
            listed.append((
                by_id[agent_id]["supports_device_orders"],
                by_id[agent_id]["supports_approval_tickets"],
            ))

        assert listed == [(True, True), (True, False), (False, True), (True, False)]


class _PeerSocket:
    """A mobile or user socket; a stalled one finishes a close only once
    released, as a peer that stopped reading and then reads again."""

    def __init__(self, *, stalled: bool = False) -> None:
        self.stalled = stalled
        self.release = asyncio.Event()
        self.closed: tuple[int, str] | None = None

    async def close(self, code: int, reason: str = "") -> None:
        if self.stalled:
            await self.release.wait()
        self.closed = (code, reason)


async def _until_peer_closed(peer: _PeerSocket) -> None:
    while peer.closed is None:
        await asyncio.sleep(0.01)


def _status_notices(user_client: UserClient) -> list[dict]:
    notices = []
    while not user_client.send_queue.empty():
        envelope = json.loads(user_client.send_queue.get_nowait())
        if envelope["type"] == "agent.status_changed":
            notices.append(envelope["payload"])
    return notices


async def _start_tunnel(app, agent_id: str, raw_token: str) -> AsgiWebSocket:
    tunnel = AsgiWebSocket(app, "/ws/agent-tunnel", "")
    assert (await tunnel.sent())["type"] == "websocket.accept"
    tunnel.client_sends(json.dumps({
        "type": "auth",
        "agent_id": agent_id,
        "token": raw_token,
        "protocol_version": PROTOCOL_VERSION,
    }))
    return tunnel


async def _last_seen(app, owner_id: str, agent_id: str):
    rows = await app.state.db.list_agents_for_user(owner_id)
    return {r["agent_id"]: r for r in rows}[agent_id]["last_seen_at"]


class TestTunnelTeardown:
    """Driven straight through ASGI: the TestClient cancels the tunnel task on
    exit, so its teardown would never run to the end."""

    async def test_a_stalled_mobile_holds_up_neither_the_others_nor_the_offline_notice(
        self, app, registered_agent, viewer_user, monkeypatch
    ):
        monkeypatch.setattr(mobile_ws, "_DESYNC_CLOSE_TIMEOUT_S", 0.05)
        agent_id, raw_token = registered_agent
        routing = app.state.routing
        owner = UserClient(
            user_id=viewer_user["id"], device_id="log-1", websocket=_PeerSocket()
        )
        routing.register_user_client(viewer_user["id"], owner)
        tunnel = await _start_tunnel(app, agent_id, raw_token)
        assert json.loads((await tunnel.sent())["text"])["type"] == "auth_ok"
        stalled, reading = _PeerSocket(stalled=True), _PeerSocket()
        routing.register_mobile(agent_id, "events", MobileClient("d1", stalled))
        routing.register_mobile(
            agent_id, "session_io:s1", MobileClient("d2", reading)
        )
        _status_notices(owner)
        conn = routing.get_agent(agent_id)

        tunnel.client_closes()
        await tunnel.endpoint_ended()

        assert reading.closed == (WS_CLOSE_AGENT_TRANSIENT_OFFLINE, "Agent disconnected")
        assert stalled.closed is None
        assert routing.get_agent(agent_id) is None
        assert routing.get_all_mobile_for_agent(agent_id) == []
        assert _status_notices(owner) == [{"agent_id": agent_id, "online": False}]
        assert await _last_seen(app, viewer_user["id"], agent_id) == (
            conn.last_heartbeat.isoformat()
        )

        # The close outlived the bound: the phone still gets it once it reads.
        stalled.release.set()
        await asyncio.wait_for(_until_peer_closed(stalled), 1.0)
        assert stalled.closed == (WS_CLOSE_AGENT_TRANSIENT_OFFLINE, "Agent disconnected")


class TestHandshakeFailureAfterRegistration:
    """A handshake that fails after the agent entered routing must still run
    the teardown, or the agent stays listed online with no tunnel behind it."""

    @pytest.mark.parametrize(
        "failing_call", ["get_agent_owner", "update_agent_handshake_info"]
    )
    async def test_the_agent_leaves_routing_and_its_mobiles_get_4012(
        self, app, registered_agent, viewer_user, monkeypatch, failing_call
    ):
        agent_id, raw_token = registered_agent
        routing = app.state.routing
        owner = UserClient(
            user_id=viewer_user["id"], device_id="log-1", websocket=_PeerSocket()
        )
        routing.register_user_client(viewer_user["id"], owner)
        # A mobile that outlived the previous tunnel.
        leftover = _PeerSocket()
        routing.register_mobile(agent_id, "events", MobileClient("d1", leftover))

        async def fail(*args, **kwargs):
            raise RuntimeError("agent closed during the handshake")

        monkeypatch.setattr(app.state.db, failing_call, fail)
        before = await _last_seen(app, viewer_user["id"], agent_id)

        tunnel = await _start_tunnel(app, agent_id, raw_token)
        with pytest.raises(RuntimeError, match="during the handshake"):
            await tunnel.endpoint_ended()

        assert routing.get_agent(agent_id) is None
        assert routing.is_agent_online(agent_id) is False
        assert leftover.closed == (WS_CLOSE_AGENT_TRANSIENT_OFFLINE, "Agent disconnected")
        assert routing.get_all_mobile_for_agent(agent_id) == []
        assert before is None
        assert await _last_seen(app, viewer_user["id"], agent_id) is not None
        # The owner is known only once its lookup succeeded.
        expected = (
            [] if failing_call == "get_agent_owner"
            else [{"agent_id": agent_id, "online": False}]
        )
        assert _status_notices(owner) == expected

    async def test_a_failed_auth_ok_send_unregisters_the_agent(
        self, app, registered_agent, monkeypatch
    ):
        agent_id, raw_token = registered_agent
        routing = app.state.routing
        real_send_text = WebSocket.send_text

        async def send_text(self, data: str) -> None:
            if json.loads(data).get("type") == "auth_ok":
                raise RuntimeError("agent closed during the handshake")
            await real_send_text(self, data)

        monkeypatch.setattr(WebSocket, "send_text", send_text)

        tunnel = await _start_tunnel(app, agent_id, raw_token)
        with pytest.raises(RuntimeError, match="during the handshake"):
            await tunnel.endpoint_ended()

        assert routing.get_agent(agent_id) is None
