"""Tests for the ``mobaide-agent`` pairing CLI verbs, the removed ``pair``
included.

The full ``--wait`` happy path (HTTP initiate + WebSocket claim
delivery) is integration-shaped and out of scope here; these tests
focus on the argv-parsing dispatch, the early-exit error paths the
operator most commonly hits (no .env, blank RELAY_SERVER_URL, no
trust key), and the env-rewrite behaviour of ``re-pair``.
"""
from __future__ import annotations

import argparse
import base64
import io
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import mobaide.__main__ as _main
from mobaide.__main__ import (
    _report_permission_denied,
    _run_pair_qr,
    _run_re_pair,
    _run_show_qr,
    _run_show_trust_fp,
    main,
)
from mobaide.agent._env_writer import env_path_for_prefix
from mobaide.agent.pairing_qr import (
    PAIRING_WEB_ORIGIN_ENV,
    PendingPairing,
    compute_trust_key_fp,
    format_pairing_link,
    load_pending_pairing,
    parse_qr_payload,
    parse_qr_payload_v2,
    save_pending_pairing,
)
from mobaide.agent.pairing_ws import PairingWsError
from mobaide.agent.trust_store import record_manifest_trust
from mobaide.agent.unlink import erase_link, is_unlinked
from mobaide.agent.updater import InstallLayout
from mobaide.secure_channel.store import (
    AGENT_KEY_FILE,
    DeviceList,
    SecureSettings,
    consume_pairing_secret,
    load_agent_key,
    secure_channel_dir,
)

_REAL_LOCAL_AGENT_HEALTH = _main._local_agent_health


@pytest.fixture(autouse=True)
def _no_local_agent(monkeypatch):
    """No test may reach whatever agent really listens on this host's PORT."""
    monkeypatch.setattr(_main, "_local_agent_health", lambda _env_kv: None)


def _shown_code(lines: list[str], payload: str) -> str:
    """The one version 2 code line printed for the relay's ``payload``."""
    codes = [line for line in lines if line.startswith("MOBA2|")]
    assert len(codes) == 1, lines
    relay, shown = parse_qr_payload(payload), parse_qr_payload_v2(codes[0])
    assert shown is not None
    assert (shown.relay_url, shown.nonce, shown.trust_key_fp, shown.exp_unix) == (
        relay.relay_url, relay.nonce, relay.trust_key_fp, relay.exp_unix,
    )
    assert payload not in lines
    return codes[0]


def _ns(**overrides) -> argparse.Namespace:
    defaults = {
        "prefix": None,
        "no_restart": True,
        "print": False,
        "wait": False,
        "require_pending": False,
        "fresh": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _seed_env(prefix: Path, **kv: str) -> Path:
    env_file = env_path_for_prefix(prefix)
    env_file.parent.mkdir(parents=True, exist_ok=True)
    body = "JWT_SECRET_KEY=test-secret\n"
    for key, value in kv.items():
        body += f"{key}={value}\n"
    env_file.write_text(body, encoding="utf-8")
    return env_file


def _seed_trust_key(prefix: Path) -> str:
    """Pin a valid Ed25519 public key under ``<prefix>/trust/``."""
    pub_b64 = base64.b64encode(
        Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    ).decode()
    trust_dir = prefix / "trust"
    trust_dir.mkdir(parents=True, exist_ok=True)
    (trust_dir / "central_server.pub").write_text(
        pub_b64 + "\n", encoding="utf-8",
    )
    return pub_b64


def _seed_pending(prefix: Path, trust_key_fp: str = "ee" * 32) -> str:
    """Write a pending-pairing file whose nonce is still far from expiry.

    ``load_pending_pairing`` drops an expired payload, so the exp has to sit
    well past any plausible test-run clock.
    """
    payload = f"MOBA1|https://relay.test|show-qr-nonce|{trust_key_fp}|2999999999"
    save_pending_pairing(
        InstallLayout(prefix=prefix),
        PendingPairing(
            nonce="show-qr-nonce",
            expires_at="2999-01-01T00:00:00+00:00",
            trust_key_fp=trust_key_fp,
            ws_url="wss://relay.test/ws/pairing/show-qr-nonce",
            relay_url="https://relay.test",
            qr_payload=payload,
        ),
    )
    return payload


def _seed_pairing_key(prefix: Path, monkeypatch) -> None:
    """Store a relay pairing key as a verified manifest would, and keep the
    refresh offline: ``pair-qr`` shows no QR while no pairing key is known."""
    pairing_key = base64.b64encode(
        Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    ).decode()
    record_manifest_trust(
        InstallLayout(prefix=prefix),
        {
            "released_at": "2026-06-01T00:00:00+00:00",
            "trust": {"relay_pairing_public_keys": [pairing_key]},
        },
    )
    monkeypatch.setattr(
        "mobaide.agent.update_check.refresh_manifest_trust",
        AsyncMock(return_value=False),
    )


class TestRunPairQrEarlyExits:
    def test_missing_env_returns_2(self, tmp_path, capsys):
        # No .env file at all → exit 2 with an init-env hint.
        rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 2
        err = capsys.readouterr().err
        assert "init-env" in err

    def test_blank_relay_server_url_returns_2(self, tmp_path, capsys):
        _seed_env(tmp_path, RELAY_SERVER_URL="")

        rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 2
        assert "RELAY_SERVER_URL" in capsys.readouterr().err

    def test_no_trust_key_returns_4(self, tmp_path, capsys, monkeypatch):
        # .env is fine but the trust key has not been pinned.
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        # Defensive: kill any host env override for the trust key so the
        # test relies on the file-based check (which is what the agent
        # sees in production).
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)

        rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 4
        err = capsys.readouterr().err
        # The key is no longer fetched from the relay: only the installer,
        # which carries it, can restore it.
        assert "installer" in err
        assert "fetch-trust-key" not in err

    def test_initiate_network_failure_returns_3(
        self, tmp_path, capsys, monkeypatch
    ):
        import urllib.error

        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_trust_key(tmp_path)
        _seed_pairing_key(tmp_path, monkeypatch)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)

        # initiate_pairing's underlying urlopen raises URLError → exit 3.
        with patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError("DNS down"),
        ):
            rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 3
        assert "central server" in capsys.readouterr().err.lower()

    def test_initiate_rate_limited_names_the_limit_and_returns_3(
        self, tmp_path, capsys, monkeypatch
    ):
        import urllib.error

        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_trust_key(tmp_path)
        _seed_pairing_key(tmp_path, monkeypatch)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)

        with patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.HTTPError(
                "https://relay.test/api/pairing/initiate",
                429, "Too Many Requests", {"Retry-After": "120"},
                io.BytesIO(b""),
            ),
        ):
            rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 3
        err = capsys.readouterr().err
        assert "rate-limiting pairing requests" in err
        assert err.endswith("this network. Retry in 120s.\n")
        assert "cannot reach central server" not in err

    def test_render_prints_payload_line_and_browser_link(
        self, tmp_path, capsys, monkeypatch
    ):
        # A pending file whose fingerprint already matches the pinned trust
        # key short-circuits ``initiate_pairing``, so the render path runs
        # with no network at all.
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        pub_b64 = _seed_trust_key(tmp_path)
        _seed_pairing_key(tmp_path, monkeypatch)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)
        monkeypatch.delenv(PAIRING_WEB_ORIGIN_ENV, raising=False)
        payload = _seed_pending(
            tmp_path, trust_key_fp=compute_trust_key_fp(pub_b64)
        )

        with patch(
            "urllib.request.urlopen",
            side_effect=AssertionError(
                "a matching pending file must not trigger a new initiate"
            ),
        ):
            rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 0
        lines = capsys.readouterr().out.split("\n")
        code = _shown_code(lines, payload)
        assert format_pairing_link(code) in lines


class TestRunPairQrManifestFetch:
    """Both modes read the relay pairing keys from the signed manifest of the
    relay before the QR is shown. The phone can scan the QR as soon as it is on
    screen: ``--wait`` checks the credential push itself, and with ``--print``
    the service does, so a QR that no key could verify is never offered."""

    @pytest.fixture
    def pinned(self, tmp_path, monkeypatch) -> str:
        """A prefix that can pair, with a QR already on disk: no initiate request."""
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        pub_b64 = _seed_trust_key(tmp_path)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)
        monkeypatch.delenv(PAIRING_WEB_ORIGIN_ENV, raising=False)
        _seed_pending(tmp_path, trust_key_fp=compute_trust_key_fp(pub_b64))
        return pub_b64

    def test_wait_fetches_the_pairing_keys_before_the_qr_is_shown(
        self, tmp_path, monkeypatch, pinned
    ):
        order: list[str] = []
        pairing_key = base64.b64encode(
            Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        ).decode()

        async def _fetch(layout, _relay_server_url):
            order.append("fetch")
            return record_manifest_trust(
                layout,
                {
                    "released_at": "2026-06-01T00:00:00+00:00",
                    "trust": {"relay_pairing_public_keys": [pairing_key]},
                },
            )

        monkeypatch.setattr(
            "mobaide.agent.update_check.refresh_manifest_trust", _fetch
        )
        monkeypatch.setattr(
            "mobaide.agent.pairing_qr.render_qr_to_terminal",
            lambda _payload: order.append("qr"),
        )

        with patch("mobaide.agent.pairing_ws.PairingWsClient") as mock_ws_cls:
            mock_ws_cls.return_value.wait_for_claim = AsyncMock(
                side_effect=PairingWsError("boom")
            )
            rc = _run_pair_qr(_ns(prefix=str(tmp_path), wait=True))

        assert rc == 6
        assert order == ["fetch", "qr"]
        # The wait trusts what the fetch stored, and not the release key.
        wait = mock_ws_cls.return_value.wait_for_claim
        assert tuple(wait.await_args.kwargs["trust_pub_keys_b64"]) == (pairing_key,)

    @pytest.mark.parametrize(
        "mode", [{"wait": True}, {"print": True}], ids=["wait", "print"]
    )
    def test_without_a_relay_pairing_key_no_nonce_or_qr_is_made_and_returns_7(
        self, tmp_path, monkeypatch, capsys, mode
    ):
        # A phone that scanned this QR would pair the account on the relay,
        # and neither this command nor the service could accept the
        # credentials it is sent. No pending file: a QR would need a new nonce.
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_trust_key(tmp_path)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)
        monkeypatch.setattr(
            "mobaide.agent.update_check.refresh_manifest_trust",
            AsyncMock(return_value=None),
        )
        shown: list[str] = []
        monkeypatch.setattr(
            "mobaide.agent.pairing_qr.render_qr_to_terminal", shown.append
        )

        with patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("no nonce may be made without a pairing key"),
        ), patch("mobaide.agent.pairing_ws.PairingWsClient") as mock_ws_cls:
            rc = _run_pair_qr(_ns(prefix=str(tmp_path), **mode))

        assert rc == 7
        assert shown == []
        assert capsys.readouterr().out == ""
        assert load_pending_pairing(InstallLayout(prefix=tmp_path)) is None
        mock_ws_cls.assert_not_called()


class TestRunShowQr:
    def test_already_paired_prints_no_link(self, tmp_path, capsys):
        # The early return is the one render site that must stay silent: an
        # agent that is already paired has no live nonce, so a printed link
        # would send the operator to a /pair screen that can only 410.
        _seed_env(
            tmp_path,
            RELAY_SERVER_URL="wss://relay.test",
            RELAY_AGENT_ID="already-paired-id",
            RELAY_AGENT_TOKEN="already-paired-token",
        )
        _seed_pending(tmp_path)

        rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 0
        out = capsys.readouterr().out
        assert "Already paired" in out
        # What the user wants is most often one more device.
        assert "mobaide-agent devices add" in out
        assert "mobaide-agent re-pair --fresh" in out
        assert "/pair#" not in out
        assert "MOBA" not in out

    def test_the_link_alone_carries_all_that_enrols_a_device(
        self, tmp_path, capsys, monkeypatch
    ):
        # A computer whose screen no camera can see: the user copies the link.
        monkeypatch.delenv(PAIRING_WEB_ORIGIN_ENV, raising=False)
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_pending(tmp_path)

        rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 0
        lines = capsys.readouterr().out.split("\n")
        link = next(line for line in lines if "/pair#" in line)
        fragment = link.split("#", 1)[1]
        code = parse_qr_payload_v2(
            base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4)).decode()
        )
        directory = secure_channel_dir(tmp_path)
        assert code.nonce == "show-qr-nonce"
        assert code.agent_key == load_agent_key(directory).public_key.hex()
        assert consume_pairing_secret(directory, code.pairing_secret) is True


class TestBrowsersRefused:
    """The printed link opens in a browser, which this computer would refuse."""

    @pytest.mark.parametrize("refused", [True, False])
    @pytest.mark.parametrize("command", ["show-qr", "pair-qr"])
    def test_the_code_says_who_can_use_it(
        self, tmp_path, capsys, monkeypatch, command, refused
    ):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        pub_b64 = _seed_trust_key(tmp_path)
        _seed_pairing_key(tmp_path, monkeypatch)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)
        _seed_pending(tmp_path, trust_key_fp=compute_trust_key_fp(pub_b64))
        SecureSettings(secure_channel_dir(tmp_path)).set_refuse_browsers(refused)

        if command == "show-qr":
            rc = _run_show_qr(_ns(prefix=str(tmp_path)))
        else:
            rc = _run_pair_qr(_ns(prefix=str(tmp_path), print=True))

        assert rc == 0
        assert ("Browsers are refused" in capsys.readouterr().out) is refused


def _damage_agent_key(prefix: Path) -> None:
    directory = secure_channel_dir(prefix)
    directory.mkdir(parents=True)
    (directory / AGENT_KEY_FILE).write_text("{not json", encoding="utf-8")


class TestUnusableAgentKey:
    """A code without the agent key would pair the computer with the account
    but enrol no device, so no code is shown."""

    def test_show_qr_shows_no_code_and_returns_8(self, tmp_path, capsys):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_pending(tmp_path)
        _damage_agent_key(tmp_path)

        assert _run_show_qr(_ns(prefix=str(tmp_path))) == 8

        shown = capsys.readouterr()
        assert "MOBA" not in shown.out
        assert "mobaide-agent key replace" in shown.err

    def test_pair_qr_shows_no_code_and_returns_8(self, tmp_path, capsys, monkeypatch):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        pub_b64 = _seed_trust_key(tmp_path)
        _seed_pairing_key(tmp_path, monkeypatch)
        monkeypatch.delenv("MOBAIDE_AGENT_TRUST_KEY", raising=False)
        _seed_pending(tmp_path, trust_key_fp=compute_trust_key_fp(pub_b64))
        _damage_agent_key(tmp_path)

        assert _run_pair_qr(_ns(prefix=str(tmp_path), print=True)) == 8

        shown = capsys.readouterr()
        assert "MOBA" not in shown.out
        assert "mobaide-agent key replace" in shown.err


class TestUnlinkedAgent:
    """The relay removed this agent from its account. The agent waits until a
    person at the computer runs one of the commands that pair."""

    @pytest.fixture
    def unlinked(self, tmp_path) -> Path:
        _seed_env(
            tmp_path,
            RELAY_SERVER_URL="wss://relay.test",
            RELAY_AGENT_ID="agent-1",
            RELAY_AGENT_TOKEN="token-1",
        )
        assert erase_link(tmp_path, "agent-1")
        return tmp_path

    def test_show_qr_lets_the_running_agent_pair_and_shows_its_code(
        self, unlinked, capsys, monkeypatch
    ):
        _agent_reports(monkeypatch, {"status": "ok", "pairing_pending": True})

        def agent_publishes(_seconds: float) -> None:
            assert not is_unlinked(unlinked), "the agent still waits"
            _seed_pending(unlinked)

        monkeypatch.setattr(_main.time, "sleep", agent_publishes)

        with _forbid_initiate():
            rc = _run_show_qr(_ns(prefix=str(unlinked)))

        assert rc == 0
        assert "MOBA2|" in capsys.readouterr().out

    def test_pair_qr_and_re_pair_end_the_wait_too(self, unlinked):
        # No trust key: pair-qr stops before it asks the relay for anything.
        assert _run_pair_qr(_ns(prefix=str(unlinked), print=True)) == 4
        assert not is_unlinked(unlinked)

        (unlinked / "run" / "unlinked").touch()
        assert _run_re_pair(_ns(prefix=str(unlinked), no_restart=True)) == 0
        assert not is_unlinked(unlinked)


class TestRemovedPair:
    """``mobaide-agent pair <CODE>``: the current apps still show it, so the
    user must get a clear answer."""

    @pytest.mark.parametrize("strict", [True, False], ids=["strict", "compatible"])
    @pytest.mark.parametrize(
        "arguments",
        [["WDJB-MJHT"], ["WDJB-MJHT", "--yes", "--force", "--no-restart"], []],
        ids=["code", "old options", "no code"],
    )
    def test_it_pairs_nothing_and_names_show_qr(
        self, tmp_path, capsys, strict, arguments
    ):
        env_file = _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        SecureSettings(secure_channel_dir(tmp_path)).set_strict_mode(strict)
        env_before = env_file.read_bytes()
        files_before = {path for path in tmp_path.rglob("*")}

        with patch(
            "socket.socket", side_effect=AssertionError("nothing goes to the relay")
        ), pytest.raises(SystemExit) as exit_info:
            main(["pair", *arguments, "--prefix", str(tmp_path)])

        assert exit_info.value.code == 2
        shown = capsys.readouterr()
        assert "removed" in shown.err
        assert "mobaide-agent show-qr" in shown.err
        assert env_file.read_bytes() == env_before
        assert {path for path in tmp_path.rglob("*")} == files_before


class TestRunShowTrustFp:
    def test_prints_the_pinned_fingerprint(self, tmp_path, capsys):
        pub_b64 = _seed_trust_key(tmp_path)

        rc = _run_show_trust_fp(argparse.Namespace(prefix=str(tmp_path)))

        assert rc == 0
        out = capsys.readouterr().out
        # The whole point of the verb is comparing this against the app,
        # so the digest has to be on its own first line.
        assert out.splitlines()[0] == compute_trust_key_fp(pub_b64)


class TestRunShowQrRequirePending:
    """The ``--require-pending`` flag (added for the install-time flow).

    The installer now starts the agent service BEFORE rendering the
    QR, and lets the running service's pairing-monitor be the single
    initiator of the pairing nonce. The installer then calls
    ``mobaide-agent show-qr --require-pending`` to render the existing
    pending file — never initiate a new one. Two concurrent
    /ws/pairing/{nonce} dials for the same nonce would race; the
    central server rejects the loser with WS close 4001.
    """

    def test_no_pending_with_flag_returns_7_and_does_not_initiate(
        self, tmp_path, capsys
    ):
        # No env, no pending file → exit 7. CRITICAL: must NOT call
        # initiate_pairing or open any network connection. Stub urlopen
        # to assert it's never reached.
        with patch(
            "urllib.request.urlopen",
            side_effect=AssertionError(
                "show-qr --require-pending must not initiate a nonce"
            ),
        ):
            rc = _run_show_qr(
                _ns(prefix=str(tmp_path), require_pending=True)
            )

        assert rc == 7
        err = capsys.readouterr().err
        assert "--require-pending" in err
        # Exit code is dedicated (7) so the installer can distinguish
        # this precondition failure from other show-qr exit codes.

    def test_pending_file_with_flag_renders_existing_payload(
        self, tmp_path, capsys
    ):
        # A pending file written by the service's pairing-monitor →
        # show-qr --require-pending renders it and exits 0 without
        # initiating anything.
        from mobaide.agent.pairing_qr import (
            PendingPairing,
            save_pending_pairing,
        )
        from mobaide.agent.updater import InstallLayout

        layout = InstallLayout(prefix=tmp_path)
        save_pending_pairing(
            layout,
            PendingPairing(
                nonce="installer-nonce",
                expires_at="2099-01-01T00:00:00+00:00",
                trust_key_fp="ee" * 32,
                ws_url="wss://relay.test/ws/pairing/installer-nonce",
                relay_url="https://relay.test",
                qr_payload=(
                    f"MOBA1|https://relay.test|installer-nonce|"
                    f"{'ee' * 32}|2999999999"
                ),
            ),
        )

        with patch(
            "urllib.request.urlopen",
            side_effect=AssertionError(
                "show-qr --require-pending must not initiate when "
                "pending file exists"
            ),
        ):
            rc = _run_show_qr(
                _ns(prefix=str(tmp_path), require_pending=True)
            )

        assert rc == 0
        out = capsys.readouterr().out
        assert "Pending pairing QR" in out
        # The installer shows this code, so a new install pairs on the
        # secure channel.
        _shown_code(
            out.split("\n"),
            f"MOBA1|https://relay.test|installer-nonce|{'ee' * 32}|2999999999",
        )


def _agent_reports(monkeypatch, health):
    monkeypatch.setattr(_main, "_local_agent_health", lambda _env_kv: health)


def _forbid_initiate():
    return patch(
        "mobaide.agent.pairing_monitor.initiate_pairing",
        side_effect=AssertionError("show-qr must not initiate its own nonce"),
    )


class TestRunShowQrAsksTheRunningAgent:
    """``show-qr`` checks the agent answering on PORT before rendering.

    After ``re-pair`` the operator may run ``show-qr`` while the service is
    still booting; a nonce initiated here would be replaced by the one the
    service initiates. And an agent that started before ``re-pair`` blanked
    the credentials keeps serving them, so a QR shown then is never answered.
    """

    def test_stale_paired_agent_refuses_to_render(self, tmp_path, capsys, monkeypatch):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_pending(tmp_path)
        _agent_reports(monkeypatch, {"status": "ok", "pairing_pending": False})

        rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 9
        captured = capsys.readouterr()
        assert "MOBA" not in captured.out
        assert "still paired" in captured.err
        assert "mobaide-agent re-pair" in captured.err

    def test_waits_for_the_service_to_publish_its_qr(self, tmp_path, capsys, monkeypatch):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _agent_reports(monkeypatch, {"status": "ok", "pairing_pending": True})
        published: list[str] = []
        monkeypatch.setattr(
            _main.time, "sleep", lambda _s: published.append(_seed_pending(tmp_path))
        )

        with _forbid_initiate():
            rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 0
        lines = capsys.readouterr().out.split("\n")
        assert "Waiting for the agent to publish its pairing QR" in lines[0]
        _shown_code(lines, published[0])

    def test_service_that_never_publishes_returns_7(self, tmp_path, capsys, monkeypatch):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _agent_reports(monkeypatch, {"status": "ok", "pairing_pending": True})
        monkeypatch.setattr(_main, "_SERVICE_PENDING_TIMEOUT_S", 0.0)

        with _forbid_initiate():
            rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 7
        assert "has not published a pairing QR" in capsys.readouterr().err

    def test_pairing_agent_with_pending_renders_without_waiting(
        self, tmp_path, capsys, monkeypatch
    ):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        payload = _seed_pending(tmp_path)
        _agent_reports(monkeypatch, {"status": "ok", "pairing_pending": True})

        rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 0
        out = capsys.readouterr().out
        _shown_code(out.split("\n"), payload)
        assert "Waiting" not in out

    def test_no_agent_answering_keeps_the_initiate_fall_through(
        self, tmp_path, capsys
    ):
        # Nothing on PORT -> unchanged behaviour: initiate from this process,
        # here stopping at the missing trust key.
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")

        rc = _run_show_qr(_ns(prefix=str(tmp_path)))

        assert rc == 4
        assert "trust key not pinned" in capsys.readouterr().err

    def test_require_pending_never_asks_the_agent(self, tmp_path, monkeypatch):
        _seed_env(tmp_path, RELAY_SERVER_URL="wss://relay.test")
        _seed_pending(tmp_path)
        monkeypatch.setattr(
            _main,
            "_local_agent_health",
            lambda _env_kv: pytest.fail("installer path must not probe the agent"),
        )

        assert _run_show_qr(_ns(prefix=str(tmp_path), require_pending=True)) == 0

    def test_relay_mode_off_never_asks_the_agent(self, tmp_path, monkeypatch):
        _seed_env(tmp_path)
        monkeypatch.setattr(
            _main,
            "_local_agent_health",
            lambda _env_kv: pytest.fail("no relay configured, nothing to pair"),
        )

        assert _run_show_qr(_ns(prefix=str(tmp_path))) == 2


class TestLocalAgentHealth:
    @pytest.fixture
    def serve(self):
        import http.server
        import threading

        servers = []

        def start(status: int, body: bytes) -> int:
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, format, *args):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.01},
                daemon=True,
            ).start()
            servers.append(server)
            return server.server_address[1]

        yield start
        for server in servers:
            server.shutdown()
            server.server_close()

    def test_returns_the_agent_health_body(self, serve):
        port = serve(200, b'{"status": "ok", "pairing_pending": true}')

        assert _REAL_LOCAL_AGENT_HEALTH({"PORT": str(port)}) == {
            "status": "ok",
            "pairing_pending": True,
        }

    @pytest.mark.parametrize(
        "status,body",
        [
            (200, b"<html>not an agent</html>"),
            (503, b'{"pairing_pending": true}'),
        ],
    )
    def test_ignores_answers_that_are_not_an_agent_health_body(
        self, serve, status, body
    ):
        port = serve(status, body)

        assert _REAL_LOCAL_AGENT_HEALTH({"PORT": str(port)}) is None

    def test_nothing_listening_returns_none(self):
        import socket

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        assert _REAL_LOCAL_AGENT_HEALTH({"PORT": str(port)}) is None

    @pytest.mark.parametrize("port", ["not-a-port", "70000"])
    def test_unusable_port_returns_none(self, port):
        assert _REAL_LOCAL_AGENT_HEALTH({"PORT": port}) is None


class TestRunRePair:
    def test_missing_env_returns_2(self, tmp_path, capsys):
        rc = _run_re_pair(_ns(prefix=str(tmp_path)))

        assert rc == 2
        assert "init-env" in capsys.readouterr().err

    def test_blanks_only_token_preserves_agent_id(self, tmp_path):
        # Re-pair preserves RELAY_AGENT_ID and blanks RELAY_AGENT_TOKEN
        # only. The boot autorun then carries the prior agent_id into the
        # next initiate request via ``current_agent_id`` so the server
        # takes the re-pair branch (transfer + cascade) instead of
        # registering a fresh agent.
        _seed_env(
            tmp_path,
            RELAY_SERVER_URL="wss://relay.test",
            RELAY_AGENT_ID="prior-agent",
            RELAY_AGENT_TOKEN="prior-token",
        )

        rc = _run_re_pair(_ns(prefix=str(tmp_path), no_restart=True))

        assert rc == 0
        env_text = env_path_for_prefix(tmp_path).read_text(encoding="utf-8")
        for line in env_text.splitlines():
            if line.startswith("RELAY_AGENT_ID="):
                # The agent_id is preserved so the boot autorun can drive
                # a re-pair claim against the existing agent row.
                assert line == "RELAY_AGENT_ID=prior-agent"
            if line.startswith("RELAY_AGENT_TOKEN="):
                assert line == "RELAY_AGENT_TOKEN="
        # Relay URL is preserved.
        assert "RELAY_SERVER_URL=wss://relay.test" in env_text

    def test_fresh_blanks_both_id_and_token(self, tmp_path):
        # --fresh forgets RELAY_AGENT_ID too, so the next claim first-pairs
        # as a brand-new agent instead of re-sending an id the relay no
        # longer has — the recovery path for the HTTP 404 "Re-pair target
        # agent does not exist" dead-end (agent removed / relay redeployed).
        _seed_env(
            tmp_path,
            RELAY_SERVER_URL="wss://relay.test",
            RELAY_AGENT_ID="dead-agent",
            RELAY_AGENT_TOKEN="prior-token",
        )

        rc = _run_re_pair(
            _ns(prefix=str(tmp_path), no_restart=True, fresh=True)
        )

        assert rc == 0
        env_text = env_path_for_prefix(tmp_path).read_text(encoding="utf-8")
        for line in env_text.splitlines():
            if line.startswith("RELAY_AGENT_ID="):
                assert line == "RELAY_AGENT_ID="
            if line.startswith("RELAY_AGENT_TOKEN="):
                assert line == "RELAY_AGENT_TOKEN="
        # Relay URL is preserved — only the agent identity is dropped.
        assert "RELAY_SERVER_URL=wss://relay.test" in env_text

    @pytest.mark.parametrize(("fresh", "kept"), [(False, 1), (True, 0)])
    def test_only_a_new_agent_identity_drops_the_enrolled_devices(
        self, tmp_path, fresh, kept
    ):
        _seed_env(
            tmp_path,
            RELAY_SERVER_URL="wss://relay.test",
            RELAY_AGENT_ID="prior-agent",
            RELAY_AGENT_TOKEN="prior-token",
        )
        devices = DeviceList(secure_channel_dir(tmp_path))
        devices.enrol(
            device_key="ab" * 32, name="Pixel 9", platform="android",
            device_id="0f8fad5b-d9cb-469f-a165-70867728950e",
        )

        assert _run_re_pair(_ns(prefix=str(tmp_path), no_restart=True, fresh=fresh)) == 0

        assert len(devices.all()) == kept

    def test_clears_pending_pairing_file(self, tmp_path):
        # Any cached pending nonce is dropped — the next show-qr must
        # initiate a fresh one.
        _seed_env(
            tmp_path,
            RELAY_SERVER_URL="wss://relay.test",
            RELAY_AGENT_ID="x",
            RELAY_AGENT_TOKEN="y",
        )
        # Pre-create a pending file.
        from mobaide.agent.pairing_qr import (
            PendingPairing,
            pending_pairing_path,
            save_pending_pairing,
        )
        from mobaide.agent.updater import InstallLayout

        layout = InstallLayout(prefix=tmp_path)
        save_pending_pairing(
            layout,
            PendingPairing(
                nonce="n1",
                expires_at="2099-01-01T00:00:00+00:00",
                trust_key_fp="ff" * 32,
                ws_url="wss://relay.test/ws/pairing/n1",
                relay_url="https://relay.test",
                qr_payload=f"MOBA1|https://relay.test|n1|{'ff' * 32}|2999999999",
            ),
        )
        assert pending_pairing_path(layout).exists()

        _run_re_pair(_ns(prefix=str(tmp_path), no_restart=True))

        assert not pending_pairing_path(layout).exists()


def _unknown_owner(_path: Path) -> str:
    raise KeyError(1234)


class TestPermissionDenied:
    """``mobaide-agent`` is on PATH for every account but the install belongs
    to one, so a PermissionError from a verb becomes advice and exit 13
    instead of a traceback."""

    _ENV_FILE = "/opt/mobaide/mobaide_agent/.env"

    @pytest.fixture
    def denied(self) -> PermissionError:
        return PermissionError(13, "Permission denied", self._ENV_FILE)

    @pytest.fixture
    def posix(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr("mobaide.__main__._current_user", lambda: "alice")

    @pytest.mark.usefixtures("posix")
    def test_main_exits_13_with_the_command_to_run_as_the_owner(
        self, monkeypatch, capsys, denied
    ):
        def refuse(_args: argparse.Namespace) -> int:
            raise denied

        monkeypatch.setattr("mobaide.__main__._run_re_pair", refuse)
        monkeypatch.setattr(Path, "owner", lambda self: "mobaide")

        with pytest.raises(SystemExit) as excinfo:
            main(["re-pair", "--prefix", "/opt/mobaide", "--fresh"])

        assert excinfo.value.code == 13
        err = capsys.readouterr().err
        assert f"mobaide-agent: permission denied: {self._ENV_FILE}" in err
        assert (
            "sudo -u mobaide mobaide-agent re-pair --prefix /opt/mobaide --fresh"
            in err
        )

    @pytest.mark.usefixtures("posix")
    def test_without_prefix_flag_asks_who_owns_the_default_install(
        self, monkeypatch, capsys, denied
    ):
        monkeypatch.setenv("MOBAIDE_AGENT_PREFIX", "/srv/mobaide")
        asked: list[Path] = []

        def owner(path: Path) -> str:
            asked.append(path)
            return "mobaide"

        monkeypatch.setattr(Path, "owner", owner)

        rc = _report_permission_denied(_ns(prefix=None), denied, ["show-qr"])

        assert rc == 13
        assert asked == [Path("/srv/mobaide")]
        assert "sudo -u mobaide mobaide-agent show-qr" in capsys.readouterr().err

    @pytest.mark.usefixtures("posix")
    @pytest.mark.parametrize(
        "owner",
        [lambda self: "alice", _unknown_owner],
        ids=["same-user", "unknown-owner"],
    )
    def test_without_another_owner_points_at_the_file(
        self, monkeypatch, capsys, denied, owner
    ):
        monkeypatch.setattr(Path, "owner", owner)

        rc = _report_permission_denied(
            _ns(prefix="/opt/mobaide"), denied, ["re-pair"]
        )

        assert rc == 13
        err = capsys.readouterr().err
        assert f"Check the ownership and permissions of {self._ENV_FILE}" in err
        assert "sudo" not in err

    def test_windows_asks_for_an_elevated_terminal(
        self, monkeypatch, capsys, denied
    ):
        monkeypatch.setattr(sys, "platform", "win32")

        rc = _report_permission_denied(
            _ns(prefix=r"C:\Program Files\MobaideAgent"), denied, ["re-pair"]
        )

        assert rc == 13
        err = capsys.readouterr().err
        assert f"mobaide-agent: permission denied: {self._ENV_FILE}" in err
        assert "elevated terminal" in err
        assert "sudo" not in err
