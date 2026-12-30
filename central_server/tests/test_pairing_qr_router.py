"""End-to-end tests for ``POST /api/pairing/initiate`` and
``POST /api/pairing/claim``.

The router uses three pieces of app state that the default
``conftest.py`` ``app`` fixture does not configure:

* ``app.state.config`` must carry the release public key (its fingerprint
  goes into the QR) and the relay pairing key (it signs the credential
  push) for the 503 fail-closed pattern; we substitute a per-test config.
* ``app.state.pairing_ws_registry`` is a ``PairingWsRegistry`` —
  required because the claim handler dispatches the signed push into it.

The WS endpoint itself (``WS /ws/pairing/{nonce}``) is exercised end-to-
end in the integration suite; here we focus on the REST flow's
correctness invariants (state machine, replay, expiry, fp mismatch,
re-pair branching).
"""
from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient

from central_server.auth.dependencies import DEVICE_REVOKED_DETAIL
from central_server.auth.rate_limit import ResendRateLimiter
from central_server.config import CentralServerConfig
from central_server.pairing.qr_signer import compute_trust_key_fp, hash_pairing_nonce
from central_server.pairing.ws_handlers import PairingWsRegistry

from tests.conftest import AsgiWebSocket
from tests.test_user_events import _make_user_client

_CLAIM_DEV_UUID = "11111111-1111-4111-8111-111111111111"
_NEW_DEV_UUID = "22222222-2222-4222-8222-222222222222"
_SHARED_DEV_UUID = "33333333-3333-4333-8333-333333333333"


def _ed25519_keypair_b64() -> tuple[str, str]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    return (
        base64.b64encode(private.private_bytes_raw()).decode(),
        base64.b64encode(public.public_bytes_raw()).decode(),
    )


def _override_config(app, **changes) -> None:
    """Replace app.state.config with a copy carrying the given overrides.

    Mirrors the pattern in ``test_trust_key_endpoint.py``: the
    ``CentralServerConfig`` dataclass is frozen, so we rebuild it by
    splatting ``__dict__`` and applying changes.
    """
    base = app.state.config.__dict__
    app.state.config = CentralServerConfig(**{**base, **changes})


@pytest.fixture
async def qr_app(app):
    """Wrap the conftest ``app`` with QR-pairing-specific state."""
    _release_priv_b64, pub_b64 = _ed25519_keypair_b64()
    pairing_priv_b64, pairing_pub_b64 = _ed25519_keypair_b64()
    _override_config(
        app,
        manifest_signing_public_key_b64=pub_b64,
        relay_pairing_private_key_b64=pairing_priv_b64,
        public_base_url="https://relay.test",
    )
    app.state.pairing_ws_registry = PairingWsRegistry()
    # The release key's fingerprint goes into the QR; the relay pairing key
    # signs the credential push.
    app.state._test_pub_b64 = pub_b64
    app.state._test_pairing_pub_b64 = pairing_pub_b64
    yield app


def _verify_with_the_relay_pairing_key(app, push: dict) -> None:
    """Raise unless the push verifies under the relay pairing key: agents
    accept the credential push from no other key."""
    canonical = json.dumps(
        {k: v for k, v in push.items() if k != "signature_b64"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    Ed25519PublicKey.from_public_bytes(
        base64.b64decode(app.state._test_pairing_pub_b64)
    ).verify(base64.b64decode(push["signature_b64"]), canonical)


class TestInitiate:
    async def test_returns_payload_when_keys_configured(
        self, client, qr_app
    ):
        resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "alpha", "os": "Linux"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert "nonce" in body
        assert "expires_at" in body
        assert "qr_payload" in body
        # The pairing WS URL is no longer returned by the server — the
        # agent derives it from RELAY_SERVER_URL + nonce. Pin the absence
        # so a regression that re-introduces a server-side ws_url field
        # gets caught here.
        assert "ws_url" not in body
        # trust_key_fp matches the configured public key fingerprint.
        assert body["trust_key_fp"] == compute_trust_key_fp(
            qr_app.state._test_pub_b64
        )
        # The QR payload format is pinned to MOBA1|relay|nonce|fp|exp.
        parts = body["qr_payload"].split("|")
        assert parts[0] == "MOBA1"
        assert len(parts) == 5
        assert parts[2] == body["nonce"]
        assert parts[3] == body["trust_key_fp"]
        # exp_unix is integer-parseable.
        assert int(parts[4]) > 0

    async def test_returns_503_when_the_relay_pairing_key_is_missing(
        self, client, qr_app
    ):
        _override_config(qr_app, relay_pairing_private_key_b64=None)

        resp = await client.post(
            "/api/pairing/initiate", json={"hostname": "alpha"},
        )

        assert resp.status_code == 503
        assert "RELAY_PAIRING_PRIVATE_KEY" in resp.json()["detail"]

    async def test_metadata_persisted_for_claim_handler(
        self, client, qr_app
    ):
        # The claim handler reads agent_metadata.current_agent_id off the
        # row to distinguish first-pair from re-pair.
        resp = await client.post(
            "/api/pairing/initiate",
            json={
                "hostname": "alpha",
                "os": "Linux",
                "current_agent_id": "agent-old-id",
            },
        )
        assert resp.status_code == 200
        nonce = resp.json()["nonce"]

        meta = await qr_app.state.db.lookup_pairing_token_metadata(nonce)
        assert meta is not None
        decoded = json.loads(meta["agent_metadata"])
        assert decoded["current_agent_id"] == "agent-old-id"
        assert decoded["hostname"] == "alpha"


async def _count_pairing_tokens(db) -> int:
    cur = await db.conn.execute("SELECT COUNT(*) FROM pairing_tokens")
    (count,) = await cur.fetchone()
    return count


class TestInitiateRateLimiting:
    """The per-IP hourly cap on the anonymous initiate endpoint.

    ``qr_app`` leaves ``pairing_initiate_ip_limiter`` unwired, so the rest
    of this module exercises the falls-open branch. ASGITransport reports
    one synthetic ``request.client.host``, so every call through ``client``
    shares one IP key.
    """

    async def test_the_per_ip_cap_returns_429_with_retry_after(
        self, client, qr_app
    ):
        qr_app.state.pairing_initiate_ip_limiter = ResendRateLimiter(
            cooldown_seconds=0, hourly_cap=2
        )
        for _ in range(2):
            resp = await client.post(
                "/api/pairing/initiate", json={"hostname": "alpha"},
            )
            assert resp.status_code == 200, resp.text

        resp = await client.post(
            "/api/pairing/initiate", json={"hostname": "alpha"},
        )

        assert resp.status_code == 429, resp.text
        assert resp.headers.get("Retry-After")
        detail = resp.json()["detail"]
        assert detail["error"] == "pairing_initiate_rate_limited"
        assert detail["retry_after_seconds"] > 0
        assert resp.headers["Retry-After"] == str(detail["retry_after_seconds"])
        # The refused call never reached the handler's insert.
        assert await _count_pairing_tokens(qr_app.state.db) == 2

    async def test_another_ip_keeps_its_own_quota(self, client, qr_app):
        qr_app.state.pairing_initiate_ip_limiter = ResendRateLimiter(
            cooldown_seconds=0, hourly_cap=1
        )
        resp = await client.post(
            "/api/pairing/initiate", json={"hostname": "alpha"},
        )
        assert resp.status_code == 200, resp.text
        resp = await client.post(
            "/api/pairing/initiate", json={"hostname": "alpha"},
        )
        assert resp.status_code == 429, resp.text

        other_transport = ASGITransport(app=qr_app, client=("203.0.113.7", 4242))
        async with AsyncClient(
            transport=other_transport, base_url="https://test"
        ) as other:
            resp = await other.post(
                "/api/pairing/initiate", json={"hostname": "beta"},
            )

        assert resp.status_code == 200, resp.text


class TestClaim:
    async def _initiate_nonce(self, client) -> str:
        resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "alpha", "os": "Linux"},
        )
        assert resp.status_code == 200
        return resp.json()["nonce"]

    async def test_first_pair_creates_agent(
        self, client, qr_app, api_auth_headers
    ):
        nonce = await self._initiate_nonce(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
                "friendly_name": "lab-host",
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["agent_friendly_name"] == "lab-host"
        # New agent row exists in the DB and is owned by the viewer.
        agent = await qr_app.state.db.get_agent(body["agent_id"])
        assert agent is not None
        owner = await qr_app.state.db.get_user_by_email("viewer@test.local")
        assert agent["owner_user_id"] == owner["id"]

    async def test_replay_returns_410(
        self, client, qr_app, api_auth_headers
    ):
        nonce = await self._initiate_nonce(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)
        body = {
            "nonce": nonce,
            "trust_key_fp": fp,
            "mobile_device_id": _CLAIM_DEV_UUID,
        }
        first = await client.post(
            "/api/pairing/claim", json=body, headers=api_auth_headers,
        )
        assert first.status_code == 200

        second = await client.post(
            "/api/pairing/claim", json=body, headers=api_auth_headers,
        )

        assert second.status_code == 410

    async def test_expired_nonce_returns_410(
        self, client, qr_app, api_auth_headers
    ):
        from datetime import datetime, timezone

        from central_server.db.database import _hash_token

        nonce = await self._initiate_nonce(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)
        # Force-expire the row.
        past = datetime(1970, 1, 1, tzinfo=timezone.utc).isoformat()
        await qr_app.state.db.conn.execute(
            "UPDATE pairing_tokens SET expires_at = ? WHERE token_hash = ?",
            (past, _hash_token(nonce)),
        )
        await qr_app.state.db.conn.commit()

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 410

    async def test_trust_key_fp_mismatch_returns_400(
        self, client, qr_app, api_auth_headers
    ):
        nonce = await self._initiate_nonce(client)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": "0" * 64,  # well-formed but wrong
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 400
        assert "trust_key_fp" in resp.json()["detail"]

    async def test_503_when_signing_keys_missing(
        self, client, qr_app, api_auth_headers
    ):
        nonce = await self._initiate_nonce(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)
        _override_config(qr_app, relay_pairing_private_key_b64=None)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 503

    async def test_response_does_not_leak_token(
        self, client, qr_app, api_auth_headers
    ):
        # A non-leak invariant: PairingClaimResponse intentionally has no
        # token field. The token reaches the agent only over the
        # pairing WS push.
        nonce = await self._initiate_nonce(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 200
        body = resp.json()
        assert "agent_token" not in body
        assert "token" not in body

    async def test_response_carries_ws_delivered_flag(
        self, client, qr_app, api_auth_headers
    ):
        # The mobile uses ``ws_delivered`` to refine the timeout-error copy
        # when the just-paired agent never comes online. With no WS waiter
        # registered for this nonce (no agent is listening on the pairing
        # WS in this test setup), the dispatch attempt returns False and
        # the credentials are staged in claimed_token_raw for the agent's
        # next reconnect to recover. The response must surface this state.
        nonce = await self._initiate_nonce(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 200
        body = resp.json()
        assert "ws_delivered" in body, (
            "PairingClaimResponse must include the ws_delivered field — "
            "the mobile uses it to distinguish 'dispatched to agent WS' "
            "from 'staged for agent recovery' when building the "
            "pairing-failed diagnostic message"
        )
        # No waiter registered → dispatch returns False → ws_delivered=False.
        assert body["ws_delivered"] is False


class TestClaimRepair:
    async def test_same_owner_rotates_token(
        self, client, qr_app, api_auth_headers, registered_agent
    ):
        # registered_agent is owned by the viewer per conftest.
        agent_id, original_raw = registered_agent
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        init_resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "h", "current_agent_id": agent_id},
        )
        nonce = init_resp.json()["nonce"]

        claim_resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert claim_resp.status_code == 200
        assert claim_resp.json()["agent_id"] == agent_id
        # The original token must NOT verify after rotation.
        assert (
            await qr_app.state.db.verify_agent_token(agent_id, original_raw)
            is False
        )

    async def test_different_owner_claim_is_rejected(
        self, client, qr_app, api_auth_headers, registered_agent
    ):
        # registered_agent is owned by viewer@test.local. A *different*
        # user scanning the re-pair QR must NOT be able to take the agent
        # over — knowing the agent_id is not authority. The claim is
        # rejected with 409 and ownership + the prior owner's tokens are
        # left untouched (no transfer, no cascade).
        agent_id, _ = registered_agent

        prior_owner = await qr_app.state.db.get_user_by_email(
            "viewer@test.local"
        )
        await qr_app.state.db.store_refresh_token(
            raw_token="prior-refresh-raw",
            mobile_device_id="prior-dev",
            agent_id=agent_id,
            expire_minutes=60,
        )

        # Create a NEW user account and authenticate as them.
        await qr_app.state.auth_service.register_user(
            "transfer@test.local", "transferpw123"
        )
        new_user = await qr_app.state.db.get_user_by_email(
            "transfer@test.local"
        )
        _uid, _role, new_token, _scheduled = await qr_app.state.auth_service.login_user(
            "transfer@test.local", "transferpw123"
        )
        new_headers = {"Authorization": f"Bearer {new_token}"}
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        # Initiate carrying the victim's agent_id (anonymous, forgeable),
        # then claim as the different user.
        init_resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "h", "current_agent_id": agent_id},
        )
        nonce = init_resp.json()["nonce"]

        claim_resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _NEW_DEV_UUID,
            },
            headers=new_headers,
        )

        assert claim_resp.status_code == 409
        # Ownership did NOT move.
        assert (
            await qr_app.state.db.get_agent_owner(agent_id)
            == prior_owner["id"]
        )
        # No cascade ran: the prior owner's refresh token still validates.
        assert (
            await qr_app.state.db.validate_and_consume_refresh(
                "prior-refresh-raw"
            )
            is not None
        )
        assert prior_owner["id"] != new_user["id"]


class TestClaimThatLosesTheNonce:
    """A claim that loses the nonce CAS to a concurrent claim (double tap,
    client retry) answers 410 and leaves the agent's credentials alone."""

    async def _agent_count(self, db) -> int:
        cursor = await db.conn.execute("SELECT COUNT(*) FROM agents")
        return (await cursor.fetchone())[0]

    async def test_a_losing_re_pair_keeps_the_agent_token(
        self, client, qr_app, api_auth_headers, registered_agent, monkeypatch
    ):
        agent_id, original_raw = registered_agent
        db = qr_app.state.db
        init_resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "h", "current_agent_id": agent_id},
        )
        nonce = init_resp.json()["nonce"]
        real_claim = db.claim_pairing_nonce_by_hash

        async def winner_claims_first(**kwargs):
            # The concurrent claim lands its CAS first; it rotates nothing
            # here, so the agent's stored token is still the original.
            assert await real_claim(
                **{**kwargs, "claimed_token_raw": "winner-token"}
            )
            return await real_claim(**kwargs)

        monkeypatch.setattr(db, "claim_pairing_nonce_by_hash", winner_claims_first)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 410
        assert await db.verify_agent_token(agent_id, original_raw) is True
        assert await self._agent_count(db) == 1

    async def test_a_losing_first_pair_leaves_no_agent_row(
        self, client, qr_app, api_auth_headers, monkeypatch
    ):
        db = qr_app.state.db
        nonce = await TestClaim._initiate_nonce(self, client)
        before = await self._agent_count(db)

        async def lose(**_kwargs):
            return False

        monkeypatch.setattr(db, "claim_pairing_nonce_by_hash", lose)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 410
        assert await self._agent_count(db) == before

    async def test_a_winning_re_pair_stores_the_pushed_token(
        self, client, qr_app, api_auth_headers, registered_agent
    ):
        agent_id, original_raw = registered_agent
        db = qr_app.state.db
        init_resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "h", "current_agent_id": agent_id},
        )
        nonce = init_resp.json()["nonce"]
        queue = await qr_app.state.pairing_ws_registry.register_waiter(
            hash_pairing_nonce(nonce)
        )

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 200
        push = json.loads((await queue.get()).decode("utf-8"))
        assert push["agent_id"] == agent_id
        assert await db.verify_agent_token(agent_id, push["agent_token"]) is True
        assert await db.verify_agent_token(agent_id, original_raw) is False


class TestClaimWsDispatch:
    async def test_claim_dispatches_signed_payload_when_waiter_registered(
        self, client, qr_app, api_auth_headers
    ):
        # Pre-register a waiter, then run the claim. The signed payload
        # must land on the queue and verify under the relay pairing key.
        nonce = await TestClaim._initiate_nonce(self, client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)
        queue = await qr_app.state.pairing_ws_registry.register_waiter(
            hash_pairing_nonce(nonce)
        )

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 200
        # When a waiter is registered the dispatch succeeds and the
        # response must surface that — the mobile uses ``ws_delivered=True``
        # to refine its diagnostic copy (no need to mention the "credentials
        # were staged for recovery" remediation when the agent already
        # received the push at claim time).
        assert resp.json()["ws_delivered"] is True
        # Payload is queued.
        raw = await queue.get()
        push = json.loads(raw.decode("utf-8"))
        assert push["type"] == "claim_completed"
        assert push["agent_id"] == resp.json()["agent_id"]
        assert push["agent_token"]
        assert push["signature_b64"]
        _verify_with_the_relay_pairing_key(qr_app, push)

    async def test_a_reconnect_gets_the_staged_push_signed_with_the_relay_pairing_key(
        self, client, qr_app, api_auth_headers
    ):
        # No agent waits at claim time, so the credentials are staged. The
        # agent's next connect gets them from the WS recovery branch, which
        # signs the push again.
        nonce = await TestClaim._initiate_nonce(self, client)
        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["ws_delivered"] is False

        with TestClient(qr_app).websocket_connect(f"/ws/pairing/{nonce}") as ws:
            assert ws.receive_json() == {"type": "ready"}
            push = json.loads(ws.receive_bytes())

        assert push["agent_id"] == resp.json()["agent_id"]
        _verify_with_the_relay_pairing_key(qr_app, push)

    async def test_claim_relay_url_matches_persisted_value(
        self, client, qr_app, api_auth_headers
    ):
        # The relay_url echoed in the dispatch push MUST equal the
        # value persisted at initiate time. Before this fix the claim
        # handler recomputed it from ``request.base_url`` per request,
        # which can disagree with what initiate stored when the proxy
        # configuration differs between requests (or doesn't forward
        # X-Forwarded-Proto consistently). After the fix the column
        # is the single source of truth across initiate / claim /
        # WS recovery.
        nonce = await TestClaim._initiate_nonce(self, client)
        persisted = await qr_app.state.db.lookup_pairing_token_metadata(nonce)
        assert persisted is not None
        persisted_relay = persisted["relay_url"]
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        queue = await qr_app.state.pairing_ws_registry.register_waiter(
            hash_pairing_nonce(nonce)
        )
        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )
        assert resp.status_code == 200

        raw = await queue.get()
        push = json.loads(raw.decode("utf-8"))
        assert push["relay_url"] == persisted_relay, (
            f"dispatch path's relay_url ({push['relay_url']!r}) "
            f"diverged from the persisted value ({persisted_relay!r}); "
            f"the WS recovery branch reads the same column, so any "
            f"divergence here means dispatch and recovery deliver "
            f"different payloads to the agent — the original "
            f"strict-equality failure mode."
        )

    async def test_recovery_uses_persisted_relay_url(
        self, client, qr_app, api_auth_headers
    ):
        # WS-recovery branch regression: when ``read_and_clear_claimed_credentials``
        # returns a row that carries a persisted ``relay_url``, the
        # router MUST echo that value (not recompute it from the WS
        # request context).
        nonce = await TestClaim._initiate_nonce(self, client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)
        # Claim without registering a waiter so ``claimed_token_raw``
        # stays in the row for the recovery path to read.
        claim_resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )
        assert claim_resp.status_code == 200

        consumed = await qr_app.state.db.read_and_clear_claimed_credentials(
            nonce
        )
        assert consumed is not None
        # Pin: the row carries the persisted relay_url. Without this
        # the recovery branch falls through to
        # ``_resolve_public_base_url_from_app(websocket)`` which is
        # what caused the cross-path mismatch.
        assert consumed["relay_url"] == "https://relay.test", (
            f"expected persisted relay_url to flow through "
            f"read_and_clear_claimed_credentials; got "
            f"{consumed.get('relay_url')!r}"
        )


async def _open_pairing_socket(app, nonce: str) -> AsgiWebSocket:
    sock = AsgiWebSocket(app, f"/ws/pairing/{nonce}", "")
    assert (await sock.sent())["type"] == "websocket.accept"
    assert json.loads((await sock.sent())["text"]) == {"type": "ready"}
    return sock


class TestAgentDropMidWait:
    """The agent never sends on its pairing socket, yet its close must end the
    endpoint and free the nonce at once, not when the TTL runs out."""

    async def test_a_reconnect_to_the_same_nonce_is_accepted_and_gets_the_claim(
        self, client, qr_app, api_auth_headers
    ):
        nonce = await TestClaim._initiate_nonce(self, client)

        first = await _open_pairing_socket(qr_app, nonce)
        first.client_closes()
        await first.endpoint_ended()

        # A waiter still held for the dropped socket would refuse this as a
        # 4001 duplicate before accept.
        again = await _open_pairing_socket(qr_app, nonce)
        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["ws_delivered"] is True

        push = json.loads((await again.sent())["bytes"])
        assert push["agent_id"] == resp.json()["agent_id"]
        _verify_with_the_relay_pairing_key(qr_app, push)
        assert await again.sent() == {
            "type": "websocket.close", "code": 1000, "reason": "claim delivered",
        }
        await again.endpoint_ended()


class TestDeliveredNonceIsSingleUse:
    """Anyone who holds the nonce (QR text, printed pairing link) can open its
    socket, so a claim the agent already received must not be handed out again."""

    async def test_a_socket_opened_after_delivery_is_closed_without_the_token(
        self, client, qr_app, api_auth_headers
    ):
        nonce = await TestClaim._initiate_nonce(self, client)
        agent = await _open_pairing_socket(qr_app, nonce)
        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=api_auth_headers,
        )
        assert resp.json()["ws_delivered"] is True
        push = json.loads((await agent.sent())["bytes"])
        assert push["agent_id"] == resp.json()["agent_id"]
        assert await agent.sent() == {
            "type": "websocket.close", "code": 1000, "reason": "claim delivered",
        }
        await agent.endpoint_ended()

        other = await _open_pairing_socket(qr_app, nonce)
        assert await other.sent() == {
            "type": "websocket.close", "code": 4410, "reason": "Nonce already delivered",
        }
        await other.endpoint_ended()

        cur = await qr_app.state.db.conn.execute(
            "SELECT claimed_token_raw FROM pairing_tokens WHERE token_hash = ?",
            (hash_pairing_nonce(nonce),),
        )
        (staged,) = await cur.fetchone()
        assert staged is None


class TestClaimDeviceReassignment:
    """End-to-end coverage of the last-login-wins ``mobile_device_id``
    handover through ``POST /api/pairing/claim``.

    The DB-layer handover is unit-tested in ``test_database.py``; this
    pins the router path (``upsert_mobile_device`` always succeeds, the
    claim proceeds to completion) at the endpoint, not just the helper.
    It uses a first-pair nonce (no ``current_agent_id``) so the
    agent-ownership guard — which still 409s and is covered by
    ``test_different_owner_claim_is_rejected`` — stays out of the way.
    """

    async def _other_user_id(self, qr_app) -> str:
        await qr_app.state.auth_service.register_user(
            "prior@test.local", "priorpw123"
        )
        prior = await qr_app.state.db.get_user_by_email("prior@test.local")
        return prior["id"]

    async def _initiate_first_pair(self, client) -> str:
        resp = await client.post(
            "/api/pairing/initiate",
            json={"hostname": "alpha", "os": "Linux"},
        )
        assert resp.status_code == 200
        return resp.json()["nonce"]

    async def test_claim_hands_over_device_with_live_session(
        self, client, qr_app, api_auth_headers, viewer_user
    ):
        # Last-login-wins at the HTTP boundary: even a device pinned to a
        # prior user by a live refresh token is handed over on claim. The
        # claim succeeds end-to-end — the device moves, the prior owner's
        # refresh token dies, the nonce is consumed, an agent is created.
        prior_id = await self._other_user_id(qr_app)
        prior_agent_id, _ = await qr_app.state.db.register_agent(
            "prior-agent", prior_id
        )
        await qr_app.state.db.upsert_mobile_device(
            device_id=_SHARED_DEV_UUID, user_id=prior_id, name="prior phone"
        )
        await qr_app.state.db.store_refresh_token(
            raw_token="prior-live-refresh",
            mobile_device_id=_SHARED_DEV_UUID,
            agent_id=prior_agent_id,
            expire_minutes=60,
        )

        nonce = await self._initiate_first_pair(client)
        fp = compute_trust_key_fp(qr_app.state._test_pub_b64)

        resp = await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": fp,
                "mobile_device_id": _SHARED_DEV_UUID,
                "mobile_device_name": "viewer phone",
            },
            headers=api_auth_headers,
        )

        assert resp.status_code == 200, resp.text
        # The device moved to the viewer and left the prior owner.
        assert await qr_app.state.db.list_user_devices(prior_id) == []
        viewer_devices = await qr_app.state.db.list_user_devices(
            viewer_user["id"]
        )
        assert [d["device_id"] for d in viewer_devices] == [_SHARED_DEV_UUID]
        # The prior owner's live session died with the handover.
        assert await qr_app.state.db.validate_and_consume_refresh(
            "prior-live-refresh"
        ) is None
        # The pairing ran to completion: nonce consumed, agent created
        # for the viewer.
        meta = await qr_app.state.db.lookup_pairing_token_metadata(nonce)
        assert meta is not None
        assert meta["consumed_at"] is not None
        agent = await qr_app.state.db.get_agent(resp.json()["agent_id"])
        assert agent is not None
        assert agent["owner_user_id"] == viewer_user["id"]


class TestFirstPairingConversion:
    """``_complete_pairing`` stamps ``users.first_paired_at`` exactly once per
    account and hands the id to the ads uploader — independent of the trust
    pin, which resets when an account drops to zero agents."""

    async def _claim(self, client, qr_app, headers):
        resp = await client.post(
            "/api/pairing/initiate", json={"hostname": "alpha", "os": "Linux"}
        )
        assert resp.status_code == 200
        return await client.post(
            "/api/pairing/claim",
            json={
                "nonce": resp.json()["nonce"],
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": _CLAIM_DEV_UUID,
            },
            headers=headers,
        )

    async def test_first_pair_marks_the_account_and_schedules_the_conversion(
        self, client, qr_app, api_auth_headers
    ):
        uploader = MagicMock()
        qr_app.state.ads_uploader = uploader
        db = qr_app.state.db
        owner = await db.get_user_by_email("viewer@test.local")

        first = await self._claim(client, qr_app, api_auth_headers)
        assert first.status_code == 200, first.text
        marker = (await db.get_user_by_id(owner["id"]))["first_paired_at"]
        assert marker is not None
        uploader.schedule_first_pairing.assert_called_once_with(owner["id"])

        second = await self._claim(client, qr_app, api_auth_headers)
        assert second.status_code == 200, second.text
        assert (await db.get_user_by_id(owner["id"]))["first_paired_at"] == marker
        uploader.schedule_first_pairing.assert_called_once()

    async def test_pairing_again_after_removing_every_agent_is_not_a_first_pairing(
        self, client, qr_app, api_auth_headers
    ):
        uploader = MagicMock()
        qr_app.state.ads_uploader = uploader
        db = qr_app.state.db
        owner = await db.get_user_by_email("viewer@test.local")

        first = await self._claim(client, qr_app, api_auth_headers)
        assert first.status_code == 200, first.text
        marker = (await db.get_user_by_id(owner["id"]))["first_paired_at"]
        await db.delete_agent(first.json()["agent_id"])
        assert await db.count_agents_for_owner(owner["id"]) == 0

        again = await self._claim(client, qr_app, api_auth_headers)
        assert again.status_code == 200, again.text
        row = await db.get_user_by_id(owner["id"])
        # The pin was reset and re-taken; the marker never moved.
        assert row["trust_key_fp"] is not None
        assert row["first_paired_at"] == marker
        uploader.schedule_first_pairing.assert_called_once()

    async def test_first_pair_broadcasts_the_account_event_once(
        self, client, qr_app, api_auth_headers
    ):
        qr_app.state.ads_uploader = MagicMock()
        owner = await qr_app.state.db.get_user_by_email("viewer@test.local")
        listener = _make_user_client(owner["id"])
        qr_app.state.routing.register_user_client(owner["id"], listener)

        first = await self._claim(client, qr_app, api_auth_headers)
        assert first.status_code == 200, first.text
        assert json.loads(listener.send_queue.get_nowait()) == {
            "type": "account.first_agent_paired",
            "payload": {"agent_id": first.json()["agent_id"]},
        }

        second = await self._claim(client, qr_app, api_auth_headers)
        assert second.status_code == 200, second.text
        assert listener.send_queue.empty()

    async def test_broadcast_failure_does_not_fail_the_pairing(
        self, client, qr_app, api_auth_headers, monkeypatch
    ):
        uploader = MagicMock()
        qr_app.state.ads_uploader = uploader
        monkeypatch.setattr(
            "central_server.pairing.router.broadcast_user_event",
            MagicMock(side_effect=RuntimeError("boom")),
        )

        resp = await self._claim(client, qr_app, api_auth_headers)

        assert resp.status_code == 200, resp.text
        uploader.schedule_first_pairing.assert_called_once()


class TestClaimForARevokedOrForeignDevice:
    """The claim registers ``mobile_device_id`` like the agent-token mint,
    so it shares the mint guard: a device-bound session cannot claim for
    another device, and a session from before a device's revoke cannot
    bring it back. The guard runs before the nonce CAS, so a refused claim
    leaves the nonce open for a valid retry.
    """

    async def _claim(self, client, qr_app, headers, device_id: str):
        init = await client.post(
            "/api/pairing/initiate", json={"hostname": "alpha"}
        )
        nonce = init.json()["nonce"]
        return nonce, await self._claim_nonce(client, qr_app, headers, nonce, device_id)

    async def _claim_nonce(self, client, qr_app, headers, nonce, device_id: str):
        return await client.post(
            "/api/pairing/claim",
            json={
                "nonce": nonce,
                "trust_key_fp": compute_trust_key_fp(qr_app.state._test_pub_b64),
                "mobile_device_id": device_id,
            },
            headers=headers,
        )

    async def test_bound_session_cannot_claim_for_another_device(
        self, client, qr_app, viewer_user
    ):
        login = await client.post(
            "/api/auth/login",
            json={
                "email": "viewer@test.local",
                "password": "viewerpass123",
                "device_id": _CLAIM_DEV_UUID,
            },
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        nonce, refused = await self._claim(client, qr_app, headers, _NEW_DEV_UUID)
        retry = await self._claim_nonce(client, qr_app, headers, nonce, _CLAIM_DEV_UUID)

        assert refused.status_code == 401
        assert retry.status_code == 200, retry.text
        devices = await qr_app.state.db.list_user_devices(viewer_user["id"])
        assert [d["device_id"] for d in devices] == [_CLAIM_DEV_UUID]

    async def test_session_from_before_the_revoke_cannot_claim_for_the_device(
        self, client, qr_app, api_auth_headers, viewer_user
    ):
        db = qr_app.state.db
        await db.upsert_mobile_device(
            device_id=_CLAIM_DEV_UUID, user_id=viewer_user["id"], name="Pixel"
        )
        await db.revoke_mobile_device(_CLAIM_DEV_UUID, viewer_user["id"])

        _nonce, resp = await self._claim(client, qr_app, api_auth_headers, _CLAIM_DEV_UUID)

        assert resp.status_code == 403
        assert await db.list_user_devices(viewer_user["id"]) == []

    async def test_claim_is_refused_when_the_revoke_lands_mid_claim(
        self, client, qr_app, api_auth_headers, viewer_user, monkeypatch
    ):
        db = qr_app.state.db
        user_id = viewer_user["id"]
        await db.upsert_mobile_device(device_id=_CLAIM_DEV_UUID, user_id=user_id, name="Pixel")
        upsert = db.upsert_mobile_device

        async def revoke_then_upsert(**kwargs):
            await db.revoke_mobile_device(_CLAIM_DEV_UUID, user_id)
            return await upsert(**kwargs)

        monkeypatch.setattr(db, "upsert_mobile_device", revoke_then_upsert)

        _nonce, resp = await self._claim(client, qr_app, api_auth_headers, _CLAIM_DEV_UUID)

        assert resp.status_code == 403
        assert resp.json()["detail"] == DEVICE_REVOKED_DETAIL
        # The upsert cleared the revoke's revoked_at; the claim restored it.
        assert await db.list_user_devices(user_id) == []
        assert await db.list_agents_for_user(user_id) == []
