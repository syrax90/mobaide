"""Unit guards for ``tests/e2e/manual_stack.py`` (the manual-testing rollout).

These do NOT boot the stack: they exercise pure helpers, so they never request
the session-scoped ``e2e_stack`` fixture and run without server/agent
subprocesses. Run just this file with::

    python -m pytest tests/e2e/test_manual_stack.py -v
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import shlex
import sys
import tarfile
import xml.dom.minidom as minidom
from pathlib import Path
from types import SimpleNamespace

import pytest

import manual_stack as ms
from agent_pairing import code_in

PROD_URL = "https://mobaide.com"
TEST_URL = "http://192.168.1.5:9000"
LOOPBACK_URL = "http://127.0.0.1:9000"
GOOGLE_LINE = "GOOGLE_IOS_CLIENT_ID = 1234-abc.apps.googleusercontent.com"
SIM_A = "F0036AE7-EF09-4999-A3F0-B7220D960A8F"
SIM_B = "1A486351-84A4-403F-BF9E-F1ED12366F59"


def test_debug_nsc_content_is_valid_xml():
    """The generated debug network-security-config must parse as XML.

    Regression guard: an XML comment may not contain the literal ``--`` (it is
    reserved for the ``-->`` terminator), which expat here — and Android's
    resource parser — reject. A CLI flag such as ``--revert`` left in the header
    comment silently broke ``gradlew :app:installDebug``.
    """
    minidom.parseString(ms.DEBUG_NSC_CONTENT)  # raises on malformed XML
    assert 'cleartextTrafficPermitted="true"' in ms.DEBUG_NSC_CONTENT
    assert ms.NSC_MARKER in ms.DEBUG_NSC_CONTENT


def _point_client_files_at(monkeypatch, tmp_path: Path) -> None:
    """Redirect the module's checkout paths into a throwaway tree."""
    android = tmp_path / "android"
    nsc = (
        android / "app" / "src" / "debug" / "res" / "xml"
        / "network_security_config.xml"
    )
    ios = tmp_path / "ios"
    monkeypatch.setattr(ms, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ms, "ANDROID_DIR", android)
    monkeypatch.setattr(ms, "LOCAL_PROPERTIES_PATH", android / "local.properties")
    monkeypatch.setattr(ms, "DEBUG_NSC_PATH", nsc)
    monkeypatch.setattr(ms, "IOS_DIR", ios)
    monkeypatch.setattr(ms, "LOCAL_XCCONFIG_PATH", ios / "Config" / "Local.xcconfig")


def _central_url(managed) -> str | None:
    return managed.current_url(ms._read_config_lines(managed.path))


def _seed_local_properties(extra: str = "sdk.dir=/opt/android-sdk\n") -> None:
    ms.LOCAL_PROPERTIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    ms.LOCAL_PROPERTIES_PATH.write_text(
        f"{extra}CENTRAL_SERVER_URL={PROD_URL}\n", encoding="utf-8"
    )


def test_stop_restores_previous_url_and_rebuild_hint_stays_quiet(monkeypatch, tmp_path):
    """up (sync) then stop (revert) restores the user's URL, and a re-up to the
    same URL does NOT re-fire the rebuild prompt (``baked_url`` tracking)."""
    _point_client_files_at(monkeypatch, tmp_path)
    _seed_local_properties()
    state = ms.default_state()
    noop = lambda: None  # noqa: E731

    # up #1: first build -> rebuild expected; the prod URL is remembered.
    assert ms.sync_android_files(state, TEST_URL, noop) is True
    assert _central_url(ms.ANDROID_URL_FILE) == TEST_URL
    assert state["android"]["previous_central_server_url"] == PROD_URL
    assert ms.DEBUG_NSC_PATH.exists()

    # stop: restore the checkout.
    ms.revert_android_files(state, noop)
    assert _central_url(ms.ANDROID_URL_FILE) == PROD_URL
    assert "sdk.dir=/opt/android-sdk" in ms.LOCAL_PROPERTIES_PATH.read_text()
    assert not ms.DEBUG_NSC_PATH.exists()

    # up #2 to the SAME URL: the installed app already has it -> no rebuild nag.
    assert ms.sync_android_files(state, TEST_URL, noop) is False
    assert state["android"]["previous_central_server_url"] == PROD_URL

    # stop again still restores the user's URL.
    ms.revert_android_files(state, noop)
    assert _central_url(ms.ANDROID_URL_FILE) == PROD_URL

    # a genuinely different URL still asks for a rebuild.
    assert ms.sync_android_files(state, "http://10.0.2.2:9001", noop) is True


def test_revert_leaves_foreign_url_alone(monkeypatch, tmp_path):
    """A CENTRAL_SERVER_URL the script never wrote (config profile / hand edit)
    must survive revert untouched."""
    _point_client_files_at(monkeypatch, tmp_path)
    ms.LOCAL_PROPERTIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    ms.LOCAL_PROPERTIES_PATH.write_text(
        "CENTRAL_SERVER_URL=https://someone-elses.example\n", encoding="utf-8"
    )
    state = ms.default_state()  # managed_url is None => not ours to revert

    ms.revert_android_files(state, lambda: None)

    assert _central_url(ms.ANDROID_URL_FILE) == "https://someone-elses.example"


def test_xcconfig_value_escapes_the_comment_slashes(monkeypatch, tmp_path):
    """xcconfig treats ``//`` as a comment even inside a value.

    An unescaped ``http://host`` silently truncates to ``http:``, which the app
    then rejects in favour of the production URL. The written line must carry
    the ``/$()/`` escape and round-trip back to the plain URL.
    """
    assert ms._xcconfig_escape(LOOPBACK_URL) == "http:/$()/127.0.0.1:9000"
    assert ms._xcconfig_parse(ms._xcconfig_escape(LOOPBACK_URL)) == LOOPBACK_URL

    _point_client_files_at(monkeypatch, tmp_path)
    ms.sync_ios_files(ms.default_state(), LOOPBACK_URL, lambda: None)

    written = ms.LOCAL_XCCONFIG_PATH.read_text(encoding="utf-8").splitlines()
    value_lines = [ln for ln in written if ms._CENTRAL_URL_RE.match(ln)]
    assert value_lines == ["CENTRAL_SERVER_URL = http:/$()/127.0.0.1:9000"]
    assert "//" not in value_lines[0]  # an unescaped pair would comment it out


def test_ios_sync_then_revert_preserves_hand_written_settings(monkeypatch, tmp_path):
    """Local.xcconfig legitimately holds a developer's Google client ids, so the
    sync/revert pair must merge one line rather than own the whole file."""
    _point_client_files_at(monkeypatch, tmp_path)
    ms.LOCAL_XCCONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    ms.LOCAL_XCCONFIG_PATH.write_text(
        f"{GOOGLE_LINE}\nCENTRAL_SERVER_URL = https:/$()/mobaide.com\n",
        encoding="utf-8",
    )
    state = ms.default_state()
    noop = lambda: None  # noqa: E731

    assert ms.sync_ios_files(state, LOOPBACK_URL, noop) is True
    assert _central_url(ms.IOS_URL_FILE) == LOOPBACK_URL
    assert state["ios"]["previous_central_server_url"] == PROD_URL

    ms.revert_ios_files(state, noop)
    assert _central_url(ms.IOS_URL_FILE) == PROD_URL
    assert GOOGLE_LINE in ms.LOCAL_XCCONFIG_PATH.read_text(encoding="utf-8")

    # Re-syncing the same URL must not re-fire the rebuild prompt.
    assert ms.sync_ios_files(state, LOOPBACK_URL, noop) is False
    assert ms.sync_ios_files(state, "http://127.0.0.1:9001", noop) is True


def test_ios_revert_removes_a_file_it_created_whole(monkeypatch, tmp_path):
    """With no pre-existing Local.xcconfig, stop must leave the checkout clean."""
    _point_client_files_at(monkeypatch, tmp_path)
    state = ms.default_state()
    noop = lambda: None  # noqa: E731

    ms.sync_ios_files(state, LOOPBACK_URL, noop)
    assert ms.LOCAL_XCCONFIG_PATH.exists()

    ms.revert_ios_files(state, noop)
    assert not ms.LOCAL_XCCONFIG_PATH.exists()


def test_ios_auto_prefers_loopback_where_android_prefers_the_lan():
    """The deliberate divergence: iOS ships no ATS exception, so only loopback
    carries cleartext REST. Android's ``auto`` keeps favouring the LAN IP."""
    args = argparse.Namespace(
        host="0.0.0.0", port=9000, ios_url="auto", android_url="auto"
    )
    assert ms.resolve_ios_url(args, "192.168.1.5") == LOOPBACK_URL
    assert ms.resolve_android_url(args, "192.168.1.5") == TEST_URL

    args.ios_url = "lan"
    assert ms.resolve_ios_url(args, "192.168.1.5") == TEST_URL

    # A specific-interface bind is the only reachable address; loopback is not.
    args.host, args.ios_url = "192.168.1.5", "auto"
    assert ms.resolve_ios_url(args, "10.0.0.1") == TEST_URL


def test_ios_revert_restores_an_inline_comment_verbatim(monkeypatch, tmp_path):
    """``//`` opens a comment anywhere in an xcconfig, so a developer may
    annotate their own line. Re-rendering from the parsed URL would fold the
    note into the value and escape its delimiter, writing back a broken
    setting — the original line has to come back byte for byte.
    """
    _point_client_files_at(monkeypatch, tmp_path)
    original = "CENTRAL_SERVER_URL = https:/$()/prod.example  // the real one"
    ms.LOCAL_XCCONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    ms.LOCAL_XCCONFIG_PATH.write_text(original + "\n", encoding="utf-8")
    state = ms.default_state()
    noop = lambda: None  # noqa: E731

    ms.sync_ios_files(state, LOOPBACK_URL, noop)
    # The comment must not leak into the remembered URL either.
    assert state["ios"]["previous_central_server_url"] == "https://prod.example"

    ms.revert_ios_files(state, noop)
    assert ms.LOCAL_XCCONFIG_PATH.read_text(encoding="utf-8").splitlines() == [original]


def test_shutdown_save_keeps_a_concurrent_installers_record(tmp_path):
    """The banner tells the operator to run `ios --install-app` from another
    shell while `up` is still streaming logs. `up` holds the pre-install state
    in memory, so its shutdown save must not put that back — doing so costs the
    next install a needless device-wide keychain reset.
    """
    # What the concurrent `ios --install-app` process wrote.
    on_disk = ms.default_state()
    on_disk["ios"]["installed_urls"] = {SIM_A: LOOPBACK_URL}
    on_disk["ios"]["enrolled"] = {SIM_A: "agent-1"}
    ms.save_state(tmp_path, on_disk)

    # What `up` still holds: it synced the URL but never installed anything.
    live = ms.default_state()
    live["ios"]["baked_url"] = LOOPBACK_URL

    ms.merge_external_install_state(tmp_path, live)
    ms.save_state(tmp_path, live)

    reloaded = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert reloaded["ios"]["installed_urls"] == {SIM_A: LOOPBACK_URL}
    assert reloaded["ios"]["enrolled"] == {SIM_A: "agent-1"}
    assert reloaded["ios"]["baked_url"] == LOOPBACK_URL  # up's own writes survive


def test_stop_restores_the_file_that_another_shell_took_over(monkeypatch, tmp_path):
    """`up --no-ios`, then `ios` in another shell: only state.json tells `up`
    about the iOS file. The Android file is its own."""
    _point_client_files_at(monkeypatch, tmp_path)
    _seed_local_properties()
    android_before = ms.LOCAL_PROPERTIES_PATH.read_bytes()
    ios_before = b"CENTRAL_SERVER_URL = https:/$()/prod.example  // the real one\n"
    ms.LOCAL_XCCONFIG_PATH.parent.mkdir(parents=True)
    ms.LOCAL_XCCONFIG_PATH.write_bytes(ios_before)
    noop = lambda: None  # noqa: E731
    live = ms.default_state()
    ms.sync_android_files(live, TEST_URL, lambda: ms.save_state(tmp_path, live))
    other_shell = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    ms.sync_ios_files(other_shell, LOOPBACK_URL, lambda: ms.save_state(tmp_path, other_shell))
    assert ms.LOCAL_XCCONFIG_PATH.read_bytes() != ios_before

    assert ms.merge_external_install_state(tmp_path, live) == {"ios"}
    ms.revert_android_files(live, noop)
    ms.revert_ios_files(live, noop)

    assert ms.LOCAL_XCCONFIG_PATH.read_bytes() == ios_before
    assert ms.LOCAL_PROPERTIES_PATH.read_bytes() == android_before


def test_web_install_reason_decision(tmp_path):
    """`up --web` re-runs `npm ci` exactly when the installed tree cannot be
    current: node_modules missing, or package-lock.json newer than the
    node_modules/.package-lock.json marker npm writes on every install. A tree
    with no lockfile at all must count as current, or the check would re-run
    `npm ci` on every boot forever."""
    assert ms.web_install_reason(tmp_path) is not None  # nothing installed

    node_modules = tmp_path / "node_modules"
    node_modules.mkdir()
    lock = tmp_path / "package-lock.json"
    installed = node_modules / ".package-lock.json"
    lock.write_text("{}", encoding="utf-8")
    installed.write_text("{}", encoding="utf-8")

    os.utime(lock, (1_000, 1_000))
    os.utime(installed, (2_000, 2_000))
    assert ms.web_install_reason(tmp_path) is None  # install postdates lockfile

    os.utime(lock, (3_000, 3_000))
    assert ms.web_install_reason(tmp_path) is not None  # lockfile changed since

    installed.unlink()
    assert ms.web_install_reason(tmp_path) is not None  # tree of unknown vintage

    lock.unlink()
    assert ms.web_install_reason(tmp_path) is None  # no lockfile: never loop


def test_build_web_env_targets_the_stack_and_sanitizes(monkeypatch):
    """The vite proxy must follow the actual server bind (wildcard -> loopback)
    and the login pre-fill must carry this stack's account, while stray shell
    exports never leak into the web child: a leftover MOBAIDE_WEB_PROXY_TARGET
    would point the proxy at a dead stack, leftover MOBAIDE_WEB_DEV_LOGIN_* would
    pre-fill someone else's credentials, and NODE_ENV=production would make
    `vite dev` misbehave."""
    monkeypatch.setenv("MOBAIDE_WEB_PROXY_TARGET", "http://stale:1")
    monkeypatch.setenv("MOBAIDE_WEB_DEV_LOGIN_EMAIL", "stale@test.local")
    monkeypatch.setenv("MOBAIDE_WEB_DEV_LOGIN_PASSWORD", "stale-pass")
    monkeypatch.setenv("NODE_ENV", "production")
    monkeypatch.setenv("MOBAIDE_ENV", "test")
    state = {"email": "dev@test.local", "password": "Qwe>1234"}

    env = ms.build_web_env(argparse.Namespace(host="0.0.0.0", port=9123), state)
    assert env["MOBAIDE_WEB_PROXY_TARGET"] == "http://127.0.0.1:9123"
    assert env["MOBAIDE_WEB_DEV_LOGIN_EMAIL"] == "dev@test.local"
    assert env["MOBAIDE_WEB_DEV_LOGIN_PASSWORD"] == "Qwe>1234"
    assert "NODE_ENV" not in env
    assert "MOBAIDE_ENV" not in env

    env = ms.build_web_env(argparse.Namespace(host="192.168.1.5", port=9123), state)
    assert env["MOBAIDE_WEB_PROXY_TARGET"] == "http://192.168.1.5:9123"


def test_open_web_client_is_best_effort(monkeypatch):
    """The tab is a convenience layered on a stack that is already READY, so it
    targets the pre-filled /login screen and a browser-less box (SSH, CI, a
    stripped container) must not turn a working stack into a failed boot."""
    monkeypatch.setattr(ms.sys, "platform", "linux")
    opened = []
    monkeypatch.setattr(ms.webbrowser, "open_new_tab", lambda url: opened.append(url) or True)
    assert ms.open_web_client("http://localhost:5180") is True
    assert opened == ["http://localhost:5180/login"]

    def explode(url):
        raise RuntimeError("no browser here")

    monkeypatch.setattr(ms.webbrowser, "open_new_tab", explode)
    assert ms.open_web_client("http://localhost:5180") is False


def test_open_web_client_hands_the_browser_a_pairing_link_and_never_logs_it(
    monkeypatch, capsys
):
    """On macOS `open` is used: webbrowser's osascript route can fail silently
    from a background shell. The link holds a pairing secret."""
    from mobaide.agent.pairing_qr import format_pairing_link

    monkeypatch.setattr(ms.sys, "platform", "darwin")
    calls = []
    monkeypatch.setattr(
        ms, "_run_tool",
        lambda cmd, **_: calls.append(cmd) or argparse.Namespace(returncode=0),
    )
    monkeypatch.setattr(ms.webbrowser, "open_new_tab", lambda url: pytest.fail(url))
    monkeypatch.setenv("MOBAIDE_AGENT_PAIR_WEB_ORIGIN", "http://localhost:5180")
    link = format_pairing_link("MOBA2|a code with a secret")

    assert ms.open_web_client("http://localhost:5180", "MOBA2|a code with a secret")
    assert calls == [["open", link]]
    shown = capsys.readouterr()
    assert link.partition("#")[2] not in shown.out + shown.err


def test_build_agent_env_fake_voice_is_opt_in_and_sanitized(monkeypatch, tmp_path):
    """Voice runs against the real model unless `up --fake-voice` asks for
    the generated one, and both switches are set explicitly (process env
    beats the agent's .env)."""
    monkeypatch.setenv("MOBAIDE_VOICE_FAKE", "1")
    monkeypatch.setenv("MOBAIDE_VOICE_DIR", str(tmp_path / "elsewhere"))
    state = {"jwt_secret_key": "secret"}

    plain = ms.build_parser().parse_args(["up"])
    assert plain.fake_voice is False
    env = ms.build_agent_env(state, plain, tmp_path / "agent", 9101)
    assert env["MOBAIDE_VOICE_FAKE"] == "0"
    assert env["MOBAIDE_VOICE_DIR"] == ""

    fake = ms.build_parser().parse_args(["up", "--fake-voice"])
    env = ms.build_agent_env(state, fake, tmp_path / "agent", 9101)
    assert env["MOBAIDE_VOICE_FAKE"] == "1"
    assert env["MOBAIDE_VOICE_DIR"] == ""


def test_projects_takes_only_json_the_agent_can_use(monkeypatch, tmp_path):
    """A bare path stopped the agent at boot with a traceback, and a workspace
    without a path was dropped without a word."""
    for bad in ("/tmp/my-app", '["/tmp/my-app"]', '{"MyApp": "/tmp/my-app"}', '{"MyApp": {}}'):
        with pytest.raises(SystemExit):
            ms.build_parser().parse_args(["up", "--projects", bad])

    args = ms.build_parser().parse_args(["up", "--projects", ms.PROJECTS_EXAMPLE])
    state = {"jwt_secret_key": "secret"}
    env = ms.build_agent_env(state, args, tmp_path / "agent", 9101)
    assert env["PROJECTS"] == ms.PROJECTS_EXAMPLE


def test_version_1_pairing_codes_are_opt_in_and_never_inherited(monkeypatch, tmp_path):
    """The stack agent shows the default version 2 code. A value left in the
    shell must not take the secure channel away from a plain `up`."""
    monkeypatch.setenv("MOBAIDE_AGENT_PAIRING_QR_VERSION", "1")
    state = {"jwt_secret_key": "secret"}

    plain = ms.build_parser().parse_args(["up"])
    env = ms.build_agent_env(state, plain, tmp_path / "agent", 9101)
    assert "MOBAIDE_AGENT_PAIRING_QR_VERSION" not in env

    v1 = ms.build_parser().parse_args(["up", "--pairing-qr-v1"])
    env = ms.build_agent_env(state, v1, tmp_path / "agent", 9101)
    assert env["MOBAIDE_AGENT_PAIRING_QR_VERSION"] == "1"


def test_agent_takes_its_identity_only_from_its_prefix(monkeypatch):
    """A pairing writes the identity into the prefix, as after an install. One
    from the shell would pair the agent without a scan, or as another agent."""
    monkeypatch.setenv("RELAY_AGENT_ID", "host-agent")
    monkeypatch.setenv("RELAY_AGENT_TOKEN", "host-token")
    monkeypatch.setenv("WSLENV", "USERPROFILE/p:RELAY_AGENT_TOKEN/u")
    args = ms.build_parser().parse_args(["up", "--port", "9123", "--host", "127.0.0.1"])

    env = ms.build_agent_env(ms.default_state(), args, Path("prefix"), 9101)
    assert env["MOBAIDE_AGENT_PREFIX"] == "prefix"
    assert not {"RELAY_AGENT_ID", "RELAY_AGENT_TOKEN"} & set(env)

    env = ms.build_wsl_agent_env(ms.default_state(), args, "/home/u/work", "172.20.0.1", 8765)
    assert env["RELAY_SERVER_URL"] == "ws://172.20.0.1:9123"
    assert not {"RELAY_AGENT_ID", "RELAY_AGENT_TOKEN"} & set(env)
    assert {"USERPROFILE/p", "MOBAIDE_AGENT_PREFIX/u", "MOBAIDE_ENV/u"} <= set(
        env["WSLENV"].split(":"))


def test_agent_prefix_trusts_the_relays_pairing_key_through_the_manifest(tmp_path):
    """An unpaired agent learns the relay pairing key only from a manifest that
    its pinned release key verifies. That key must be the one the relay signs
    the credential push with, or no QR claim is ever accepted."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    import mobaide
    from mobaide.agent.updater import InstallLayout
    from mobaide.manifest_signing import verify_signature

    prefix = tmp_path / ms.AGENT_DIR_NAME
    ms.prepare_agent_prefix(prefix, tmp_path, "ws://127.0.0.1:9123", keep_identity=False)
    relay = ms.pairing_relay_env(tmp_path, "release-token")
    manifest = ms.stack_signed_manifest(tmp_path)

    assert ms.paired_agent_id(prefix) is None
    pinned = InstallLayout(prefix=prefix).trust_public_key.read_text(
        encoding="utf-8").strip()
    assert pinned == relay["MANIFEST_SIGNING_PUBLIC_KEY"]
    verify_signature(manifest["body"], manifest["signature_b64"], pinned)
    pairing = Ed25519PrivateKey.from_private_bytes(
        base64.b64decode(relay["RELAY_PAIRING_PRIVATE_KEY"]))
    assert manifest["body"]["trust"]["relay_pairing_public_keys"] == [
        base64.b64encode(pairing.public_key().public_bytes_raw()).decode("ascii")]
    # The checkout's own version: the agent takes the trust data and installs
    # nothing from the placeholder URLs.
    assert manifest["body"]["version"] == mobaide.__version__
    # The same keys on the next run, as an app pins them per relay URL.
    assert ms.pairing_relay_env(tmp_path, "t2")[
        "RELAY_PAIRING_PRIVATE_KEY"] == relay["RELAY_PAIRING_PRIVATE_KEY"]


def test_fresh_keeps_only_the_release_key(tmp_path):
    """An app or browser that pinned it for this relay URL takes the codes of
    the new stack too."""
    state_dir = tmp_path / "state"
    ms.prepare_agent_prefix(
        state_dir / ms.AGENT_DIR_NAME, state_dir, "ws://127.0.0.1:9123", keep_identity=False)
    release_key = ms.pairing_relay_env(state_dir, "t1")["MANIFEST_SIGNING_PUBLIC_KEY"]
    ms.save_state(state_dir, ms.default_state())

    ms.wipe_state_dir(state_dir)

    assert [path.name for path in state_dir.iterdir()] == [ms.TRUST_KEY_NAME]
    assert ms.stack_trust_key(state_dir) == release_key
    if os.name != "nt":
        assert (state_dir / ms.TRUST_KEY_NAME).stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform == "win32", reason="runs the scripts for the distro in bash")
def test_wsl_scripts_prepare_a_prefix_that_keeps_its_pairing_across_runs(
    monkeypatch, tmp_path, capfd
):
    """The scripts that `up --wsl` runs inside the distro, run here. The next
    run may reach the relay on another address, with the same identity, and
    `devices --wsl` acts on that agent."""
    root = Path(ms.__file__).resolve().parents[2]
    monkeypatch.setenv("PYTHONPATH", str(root / "mobaide_agent"))
    monkeypatch.setattr(ms, "wsl_command", lambda _distro, _user, *argv: list(argv))
    work = tmp_path / "work"
    python = work / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    env_file = work / "agent" / "mobaide_agent" / ".env"
    target = {"distro": "Ubuntu", "work": str(work)}

    assert ms.wsl_paired_agent_id(target) is None
    ms.prepare_wsl_agent_prefix(target, tmp_path, "ws://172.20.0.1:9000", keep_identity=False)
    assert ms.wsl_paired_agent_id(target) is None
    with env_file.open("a", encoding="utf-8") as env:
        env.write("RELAY_AGENT_ID=agent-1\nRELAY_AGENT_TOKEN=tok\n")

    ms.prepare_wsl_agent_prefix(target, tmp_path, "ws://127.0.0.1:9001", keep_identity=True)
    assert ms.wsl_paired_agent_id(target) == "agent-1"
    assert ms.read_env_file(env_file)["RELAY_SERVER_URL"] == "ws://127.0.0.1:9001"
    trust_key = work / "agent" / "trust" / "central_server.pub"
    assert trust_key.read_text(encoding="utf-8").strip() == ms.stack_trust_key(tmp_path)

    (tmp_path / "state.json").write_text(
        json.dumps({**ms.default_state(), "runtime": {"wsl_agent": target}}), encoding="utf-8")
    args = ms.build_parser().parse_args(
        ["devices", "--state-dir", str(tmp_path), "--wsl", "add", "--no-wait"])
    assert ms.cmd_devices(args) == 0
    assert "|agent-1" in (code_in(capfd.readouterr().out) or "")

    ms.prepare_wsl_agent_prefix(target, tmp_path, "ws://127.0.0.1:9001", keep_identity=False)
    assert ms.wsl_paired_agent_id(target) is None


def test_agent_is_reused_only_when_the_stacks_device_can_reach_it():
    """Else the old agent leaves the account, so the apps show one agent and
    not one for each run, and the prefix pairs again."""
    removed = []
    client = SimpleNamespace(
        list_agents=lambda: [{"agent_id": "agent-1"}, {"agent_id": "users-own"}],
        delete_agent=removed.append,
    )
    state = {**ms.default_state(), "agent_id": "agent-1",
             "device": {"pinned": {"agent-1": "00" * 32, "gone": "00" * 32}}}

    assert ms.reuse_agent(client, state, "agent-1") is True
    assert (state["agent_id"], removed) == ("agent-1", [])

    # The server DB was replaced, so it does not know the agent in the prefix.
    assert ms.reuse_agent(client, dict(state), "gone") is False
    assert removed == ["agent-1"]

    # A state dir from before the stack paired its agent.
    removed.clear()
    before = {**state, "device": None}
    assert ms.reuse_agent(client, before, None) is False
    assert (before["agent_id"], removed) == (None, ["agent-1"])


def test_each_app_gets_an_enrolment_code_once_for_each_agent(monkeypatch, tmp_path):
    """A second code would ask the user to enrol a device that is enrolled. A
    launch that failed used no code, so the next one gets one again."""
    commands = []

    def fake_cli(prefix, *cli_args):
        commands.append((prefix, cli_args))
        return "Pairing code (copy this entire line):\nMOBA2|code\n"

    monkeypatch.setattr(ms, "agent_cli_output", fake_cli)
    state = {**ms.default_state(), "agent_id": "agent-1"}

    def code(device: str = SIM_A, launched: bool = True) -> str | None:
        codes = []
        ms.open_app(state, tmp_path, "ios", device,
                    lambda code: codes.append(code) or launched)
        return codes[0]

    assert code() is None  # no stack runs
    state["runtime"] = {"agent_pid": 1}
    assert code(launched=False) == "MOBA2|code"
    commands.clear()
    assert code() == "MOBA2|code"
    assert commands == [(tmp_path / ms.AGENT_DIR_NAME, ("devices", "add", "--no-wait"))]
    assert code() is None
    assert code(SIM_B) == "MOBA2|code"
    state["agent_id"] = "agent-2"
    assert code() == "MOBA2|code"
    # `up --unpaired`: the app pairs that agent itself.
    state["agent_id"] = "agent-3"
    state["runtime"]["unpaired_prefix"] = "x"
    assert code() is None


def _record_calls(monkeypatch) -> list:
    calls = []

    def fake_call(*, args, env, cwd):
        calls.append({"command": args, "env": env})
        return 6

    monkeypatch.setattr(ms, "load_deps", lambda **_: None)
    monkeypatch.setattr(ms.subprocess, "call", fake_call)
    return calls


@pytest.mark.parametrize("prefix_name", [ms.AGENT_DIR_NAME, ms.UNPAIRED_AGENT_DIR_NAME])
def test_devices_command_acts_on_the_paired_agent_of_the_run(
    monkeypatch, tmp_path, prefix_name
):
    """The stack agent, or under `up --unpaired` the agent that a scan paired."""
    prefix = tmp_path / prefix_name
    runtime = ({"unpaired_prefix": str(prefix)}
               if prefix_name == ms.UNPAIRED_AGENT_DIR_NAME else {})
    (tmp_path / "state.json").write_text(
        json.dumps({**ms.default_state(), "runtime": runtime}), encoding="utf-8")
    calls = _record_calls(monkeypatch)
    args = ms.build_parser().parse_args(
        ["devices", "--state-dir", str(tmp_path), "add", "--no-wait"])

    ms.prepare_agent_prefix(prefix, tmp_path, "ws://127.0.0.1:9123", keep_identity=False)
    with pytest.raises(SystemExit):
        ms.cmd_devices(args)
    assert calls == []

    with (prefix / "mobaide_agent" / ".env").open("a", encoding="utf-8") as env:
        env.write("RELAY_AGENT_ID=agent-1\nRELAY_AGENT_TOKEN=tok\n")
    assert ms.cmd_devices(args) == 6
    assert calls[0]["command"][1:] == [
        "-m", "mobaide", "devices", "add", "--no-wait", "--prefix", str(prefix)]
    assert calls[0]["env"]["MOBAIDE_AGENT_PREFIX"] == str(prefix)


def test_show_qr_renders_only_the_unpaired_agents_published_code(
    monkeypatch, tmp_path
):
    """`show-qr` renders the code the running agent published: a nonce of its
    own would race the agent's claim. Settings come from the run, never from
    the shell."""
    monkeypatch.setenv("MOBAIDE_AGENT_PAIRING_QR_VERSION", "1")
    monkeypatch.setenv("MOBAIDE_AGENT_PAIR_WEB_ORIGIN", "https://elsewhere.test")
    calls = _record_calls(monkeypatch)
    args = ms.build_parser().parse_args(["show-qr", "--state-dir", str(tmp_path)])
    prefix = str(tmp_path / ms.UNPAIRED_AGENT_DIR_NAME)

    def run_with(runtime: dict) -> dict:
        state = {**ms.default_state(), "runtime": runtime}
        (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
        assert ms.cmd_show_qr(args) == 6
        return calls[-1]

    with pytest.raises(SystemExit):
        ms.cmd_show_qr(args)
    assert calls == []

    call = run_with({"unpaired_prefix": prefix})
    assert call["command"][1:] == [
        "-m", "mobaide", "show-qr", "--require-pending", "--prefix", prefix]
    assert call["env"]["MOBAIDE_AGENT_PREFIX"] == prefix
    assert "MOBAIDE_AGENT_PAIRING_QR_VERSION" not in call["env"]
    assert "MOBAIDE_AGENT_PAIR_WEB_ORIGIN" not in call["env"]

    call = run_with({"unpaired_prefix": prefix, "pairing_qr_version": 1,
                     "web_port": 5180})
    assert call["env"]["MOBAIDE_AGENT_PAIRING_QR_VERSION"] == "1"
    assert call["env"]["MOBAIDE_AGENT_PAIR_WEB_ORIGIN"] == "http://localhost:5180"


def test_parse_adb_devices_skips_daemon_chatter():
    output = (
        "* daemon not running; starting now at tcp:5037\n"
        "* daemon started successfully\n"
        "List of devices attached\n"
        "emulator-5554\tdevice\n"
        "emulator-5556\toffline\n"
        "R58N12345\tunauthorized\n"
        "\n"
    )
    assert ms.parse_adb_devices(output) == {
        "emulator-5554": "device",
        "emulator-5556": "offline",
        "R58N12345": "unauthorized",
    }


def _fake_image(sdk: Path, api: str, tag: str, abi: str) -> None:
    image = sdk / "system-images" / api / tag / abi
    image.mkdir(parents=True)
    (image / "source.properties").write_text("Pkg.Revision=1\n", encoding="utf-8")


def test_pick_system_image_prefers_stable_4k_newest(tmp_path):
    """The layout found on a real Windows box: the newest image is a 16 KB-page
    one and a CANARY preview exists -- neither may win over a stable 4 KB one."""
    _fake_image(tmp_path, "android-36.1", "google_apis_playstore", "x86_64")
    _fake_image(tmp_path, "android-36.1", "google_apis_playstore_ps16k", "x86_64")
    _fake_image(tmp_path, "android-37.0", "google_apis_playstore_ps16k", "x86_64")
    _fake_image(tmp_path, "android-CANARY", "google_apis_playstore", "x86_64")
    _fake_image(tmp_path, "android-35", "google_apis", "x86_64")
    _fake_image(tmp_path, "android-36", "android-tv", "x86_64")
    (tmp_path / "system-images" / "android-38" / "google_apis" / "x86_64").mkdir(
        parents=True)  # half-downloaded: no source.properties

    assert ms.pick_system_image(tmp_path, "AMD64") == (
        "system-images;android-36.1;google_apis_playstore;x86_64")
    assert ms.pick_system_image(tmp_path, "arm64") is None  # wrong ABI only


def test_enable_hardware_keyboard_is_idempotent(tmp_path):
    config = tmp_path / "config.ini"
    config.write_text("hw.keyboard=no\nhw.lcd.density=420\n", encoding="utf-8")
    ms.enable_hardware_keyboard(config)
    ms.enable_hardware_keyboard(config)
    lines = config.read_text(encoding="utf-8").splitlines()
    assert lines.count("hw.keyboard=yes") == 1
    assert "hw.keyboard=no" not in lines
    assert "hw.lcd.density=420" in lines
    ms.enable_hardware_keyboard(tmp_path / "missing.ini")  # must not raise


def test_stop_without_a_running_stack_is_a_noop(tmp_path, capsys):
    """`stop` after a clean shutdown (runtime cleared) must not revert files a
    --keep-android run deliberately left in place."""
    (tmp_path / "state.json").write_text(
        json.dumps({**ms.default_state(), "runtime": {}}), encoding="utf-8")
    args = ms.build_parser().parse_args(["stop", "--state-dir", str(tmp_path)])
    args.state_dir = tmp_path
    assert ms.cmd_stop(args) == 0
    assert "nothing to stop" in capsys.readouterr().out


def test_teardown_leftovers_honors_the_keep_flags(monkeypatch, tmp_path):
    """A hard-killed run's cleanup restores only what that run synced and did
    not opt to keep, exactly as the run's own teardown would have."""
    _point_client_files_at(monkeypatch, tmp_path)
    _seed_local_properties()
    state = ms.default_state()
    ms.sync_android_files(state, TEST_URL, lambda: None)

    import psutil

    state["runtime"] = {"synced": ["android"], "keep": ["android"]}
    ms.teardown_leftovers(tmp_path / "state", state, psutil)
    assert _central_url(ms.ANDROID_URL_FILE) == TEST_URL
    assert state["runtime"] == {}

    # A crashed `up --no-android` never synced Android: an override an
    # earlier run left in place must survive its cleanup.
    state["runtime"] = {"synced": [], "keep": []}
    ms.teardown_leftovers(tmp_path / "state", state, psutil)
    assert _central_url(ms.ANDROID_URL_FILE) == TEST_URL

    state["runtime"] = {"synced": ["android"], "keep": []}
    ms.teardown_leftovers(tmp_path / "state", state, psutil)
    assert _central_url(ms.ANDROID_URL_FILE) == PROD_URL
    assert not ms.DEBUG_NSC_PATH.exists()


def test_recorded_live_process_requires_matching_create_time():
    """The ownership gate `stop` and the emulator teardown rely on: a live pid
    whose create time differs (a recycled pid) is never treated as ours."""
    import psutil

    me = psutil.Process()
    runtime = {"up_pid": me.pid, "up_create_time": me.create_time()}
    assert ms.recorded_live_process(runtime, "up", psutil).pid == me.pid
    runtime["up_create_time"] -= 3600
    assert ms.recorded_live_process(runtime, "up", psutil) is None
    assert ms.recorded_live_process({}, "up", psutil) is None


def test_failed_emulator_never_falls_back_to_an_unpinned_install(monkeypatch):
    """An unpinned installDebug hits every attached device, so a requested but
    unavailable emulator must skip the install rather than overwrite the app
    on a connected phone; without --emulator the old behavior stays."""
    calls = []
    monkeypatch.setattr(ms, "run_gradle_install",
                        lambda *a, **kw: calls.append((a, kw)) or True)

    assert ms.install_on_emulator_or_device(
        None, Path("emu.log"), emulator_requested=True) is False
    assert calls == []

    assert ms.install_on_emulator_or_device(
        None, Path("emu.log"), emulator_requested=False) is True
    assert calls == [((), {})]


def test_kill_tree_spares_the_given_subtree():
    """A forced `stop` kills the `up` tree, but the detached emulator is still
    its descendant; the spared subtree must survive so --keep-emulator and the
    clean `adb emu kill` shutdown are still decided by teardown_leftovers."""
    import subprocess
    import sys

    import psutil

    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    code = (
        "import subprocess, sys, time;"
        f"a = subprocess.Popen({sleeper!r});"
        f"b = subprocess.Popen({sleeper!r});"
        "print(a.pid, b.pid, flush=True); time.sleep(60)"
    )
    parent = subprocess.Popen([sys.executable, "-c", code],
                              stdout=subprocess.PIPE, text=True)
    spared_pid = None
    try:
        spared_pid, doomed_pid = map(int, parent.stdout.readline().split())
        ms.kill_tree(psutil, parent.pid, spare=psutil.Process(spared_pid))
        assert parent.wait(timeout=10) is not None
        assert not psutil.pid_exists(doomed_pid) or (
            psutil.Process(doomed_pid).status() == psutil.STATUS_ZOMBIE)
        assert psutil.Process(spared_pid).is_running()
    finally:
        ms.kill_tree(psutil, spared_pid)
        ms.kill_tree(psutil, parent.pid)


def _sim(name: str, udid: str, state: str = "Shutdown") -> dict:
    return {"name": name, "udid": udid, "state": state,
            "runtime": "com.apple.CoreSimulator.SimRuntime.iOS-26-0"}


def test_pick_simulator_reuses_a_booted_one_and_honors_a_request():
    """A booted simulator is what the tester already looks at; a request pins
    one by name or UDID; with nothing booted, iPhone 16 then any iPhone."""
    sims = [_sim("iPhone 17", SIM_B, "Booted"), _sim("iPhone 16", SIM_A)]
    assert ms.pick_simulator(sims, None)["udid"] == SIM_B
    assert ms.pick_simulator(sims, "iPhone 16")["udid"] == SIM_A
    assert ms.pick_simulator(sims, SIM_A)["name"] == "iPhone 16"
    assert ms.pick_simulator(sims, "iPhone 99") is None

    idle = [_sim("iPad Air", "C"), _sim("iPhone 17", SIM_B), _sim("iPhone 16", SIM_A)]
    assert ms.pick_simulator(idle, None)["udid"] == SIM_A
    assert ms.pick_simulator(idle[:2], None)["udid"] == SIM_B
    assert ms.pick_simulator([], None) is None


def test_runtime_version_orders_numerically():
    ids = ["com.apple.CoreSimulator.SimRuntime.iOS-9-3",
           "com.apple.CoreSimulator.SimRuntime.iOS-26-0",
           "com.apple.CoreSimulator.SimRuntime.iOS-18-6"]
    assert sorted(ids, key=ms._runtime_version, reverse=True)[0].endswith("iOS-26-0")


def test_android_launch_command_survives_the_device_shell(monkeypatch):
    """The device's sh reads the line from stdin: the default password's `>`
    and the `|` of a code must stay inside a quoted word. No argument of adb
    holds them, because adbd logs its arguments."""
    state = ms.default_state()
    sent = []

    def fake_tool(cmd, *, stdin_text):
        sent.append((cmd, stdin_text))
        return ms.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ms, "_run_tool", fake_tool)
    emulator = SimpleNamespace(adb="adb", serial="emulator-5554")
    assert ms.launch_android_app(
        emulator, state, pairing_code="MOBA2|http://127.0.0.1:9000|n-1")
    ((command, line),) = sent
    assert command == ["adb", "-s", "emulator-5554", "shell"]
    words = shlex.split(line)
    assert words[words.index(ms.ANDROID_DEV_PAIRING_CODE_EXTRA) + 1] == (
        "MOBA2|http://127.0.0.1:9000|n-1")
    assert words[words.index(ms.ANDROID_DEV_LOGIN_PASSWORD_EXTRA) + 1] == "Qwe>1234"
    assert words[words.index(ms.ANDROID_DEV_LOGIN_EMAIL_EXTRA) + 1] == ms.DEFAULT_EMAIL
    assert words[words.index("-n") + 1] == "com.mobaide.app/.MainActivity"
    assert {"-S", "--activity-clear-task"} <= set(words)


def test_dev_login_keys_match_the_apps():
    """The script and the two DEBUG readers must agree on the key names."""
    root = Path(ms.__file__).resolve().parents[2]
    kotlin = (root / "android/app/src/main/java/com/mobaide/app/data/auth/"
              "DevLoginHandoff.kt").read_text(encoding="utf-8")
    swift = (root / "ios/Mobaide/UI/Onboarding/LoginScreen.swift").read_text(encoding="utf-8")
    assert f'"{ms.ANDROID_DEV_LOGIN_EMAIL_EXTRA}"' in kotlin
    assert f'"{ms.ANDROID_DEV_LOGIN_PASSWORD_EXTRA}"' in kotlin
    assert f'"{ms.ANDROID_DEV_PAIRING_CODE_EXTRA}"' in kotlin
    assert f'"{ms.IOS_DEV_LOGIN_EMAIL_ARG.lstrip("-")}"' in swift
    assert f'"{ms.IOS_DEV_LOGIN_PASSWORD_ARG.lstrip("-")}"' in swift


def test_ios_pairing_code_reaches_the_app_at_launch_and_never_the_log(
    monkeypatch, tmp_path, capsys
):
    """The simulator has no camera, so `ios --pairing-code` relaunches the
    DEBUG app with the code as a launch argument. The code is a pairing
    secret: it must not reach the script's output."""
    code = "MOBA2|http://127.0.0.1:9000|n-1|pairing-secret-0f3a"
    commands = []

    def fake_tool(cmd, **_kwargs):
        commands.append(cmd)
        return ms.subprocess.CompletedProcess(cmd, 0, "", "")

    def no_install(*_args, **_kwargs):
        raise AssertionError("--pairing-code alone must not rebuild the app")

    monkeypatch.setattr(ms, "advertised_lan_ip", lambda _args: "192.168.1.5")
    monkeypatch.setattr(ms, "sync_ios_files", lambda *_args: False)
    monkeypatch.setattr(ms, "prepare_simulator", lambda _requested: SIM_A)
    monkeypatch.setattr(ms, "run_xcode_install", no_install)
    monkeypatch.setattr(ms, "_run_tool", fake_tool)
    args = ms.build_parser().parse_args(
        ["ios", "--state-dir", str(tmp_path), "--pairing-code", code])

    assert ms.cmd_ios(args) == 0

    (launch,) = [c for c in commands if c[:3] == ["xcrun", "simctl", "launch"]]
    assert SIM_A in launch
    assert launch[launch.index(ms.IOS_DEV_PAIRING_CODE_ARG) + 1] == code
    shown = capsys.readouterr()
    assert "pairing-secret" not in shown.out + shown.err
    root = Path(ms.__file__).resolve().parents[2]
    swift = (root / "ios/Mobaide/UI/Agents/AgentListModel.swift").read_text(
        encoding="utf-8")
    assert f'"{ms.IOS_DEV_PAIRING_CODE_ARG.lstrip("-")}"' in swift


def test_children_import_this_checkouts_code(monkeypatch):
    """The env's editable install usually points at the main checkout; the
    children must still run the checkout the script lives in."""
    monkeypatch.setenv("PYTHONPATH", "/somewhere/else")
    parts = ms.base_child_env()["PYTHONPATH"].split(os.pathsep)
    assert parts == [str(d) for d in ms.CHECKOUT_PYTHON_DIRS] + ["/somewhere/else"]
    assert all((d / "pyproject.toml").exists() for d in ms.CHECKOUT_PYTHON_DIRS)


def test_switching_checkouts_restores_the_previous_one(monkeypatch, tmp_path):
    """The state dir is shared by main and every worktree: taking the Android
    file over in checkout B must first restore checkout A's, and a revert run
    from a third checkout must reach the checkout that wrote the file."""
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    state = ms.default_state()
    _point_client_files_at(monkeypatch, a)
    _seed_local_properties()
    ms.sync_android_files(state, TEST_URL, lambda: None)
    assert _central_url(ms.ANDROID_URL_FILE) == TEST_URL

    _point_client_files_at(monkeypatch, b)
    _seed_local_properties()
    ms.sync_android_files(state, TEST_URL, lambda: None)
    assert ms.same_checkout(state["android"]["checkout"], b)
    assert "CENTRAL_SERVER_URL=" + PROD_URL in (
        a / "android" / "local.properties").read_text(encoding="utf-8")
    assert not (a / "android/app/src/debug").exists()

    _point_client_files_at(monkeypatch, c)
    c.mkdir()
    ms.revert_android_files(state, lambda: None)
    assert "CENTRAL_SERVER_URL=" + PROD_URL in (
        b / "android" / "local.properties").read_text(encoding="utf-8")
    assert ms.LOCAL_PROPERTIES_PATH == c / "android" / "local.properties"


def test_revert_from_a_deleted_worktree_is_a_noop(monkeypatch, tmp_path):
    state = ms.default_state()
    _point_client_files_at(monkeypatch, tmp_path / "gone")
    _seed_local_properties()
    ms.sync_ios_files(state, LOOPBACK_URL, lambda: None)
    import shutil
    shutil.rmtree(tmp_path / "gone")
    _point_client_files_at(monkeypatch, tmp_path / "here")
    ms.revert_ios_files(state, lambda: None)
    assert state["ios"]["managed_url"] is None
    assert not (tmp_path / "gone").exists()


def test_all_preset_turns_every_client_on():
    args = ms.build_parser().parse_args(["up", "--all"])
    ms.apply_all_preset(args)
    assert args.install_app and args.web
    assert args.emulator == ms.DEFAULT_AVD
    assert args.simulator is None  # an open simulator is reused, not replaced

    args = ms.build_parser().parse_args(["up", "--all", "--emulator", "Pixel_9"])
    ms.apply_all_preset(args)
    assert args.emulator == "Pixel_9"

    args = ms.build_parser().parse_args(["up"])
    ms.apply_all_preset(args)
    assert not args.install_app and not args.web and args.emulator is None


def test_all_preset_bakes_the_emulator_alias_only_where_it_reaches_the_server():
    """10.0.2.2 is the host's loopback seen from the emulator: right for a
    wildcard or loopback bind, wrong for a server bound to one LAN address
    (given now or remembered in state -- resolved after load_or_create_state)."""
    def url(*argv):
        args = ms.build_parser().parse_args(["up", "--all", *argv])
        ms.apply_all_preset(args)
        args.port = 9000
        args.host = args.host or ms.DEFAULT_HOST  # what load_or_create_state does
        return ms.resolve_android_url(args, "192.168.1.7")

    assert url() == "http://10.0.2.2:9000"
    assert url("--host", "127.0.0.1") == "http://10.0.2.2:9000"
    assert url("--host", "192.168.1.50") == "http://192.168.1.50:9000"
    assert url("--android-url", "reverse") == "http://127.0.0.1:9000"


def test_deleted_checkout_leaves_no_restore_value_for_the_next_one(monkeypatch, tmp_path):
    """Checkout A had a staging URL and was deleted before its revert. B has no
    Local.xcconfig at all: reverting B must remove the generated override,
    not write A's staging URL into B."""
    staging = "https://staging.example.com"
    a, b = tmp_path / "a", tmp_path / "b"
    state = ms.default_state()
    _point_client_files_at(monkeypatch, a)
    ms.LOCAL_XCCONFIG_PATH.parent.mkdir(parents=True)
    ms.LOCAL_XCCONFIG_PATH.write_text(
        f"CENTRAL_SERVER_URL = {ms._xcconfig_escape(staging)}\n", encoding="utf-8")
    ms.sync_ios_files(state, LOOPBACK_URL, lambda: None)
    import shutil
    shutil.rmtree(a)

    _point_client_files_at(monkeypatch, b)
    b.mkdir()
    ms.sync_ios_files(state, LOOPBACK_URL, lambda: None)
    ms.revert_ios_files(state, lambda: None)
    assert not ms.LOCAL_XCCONFIG_PATH.exists()


def test_dependency_probe_ignores_the_checkout_source_dirs(monkeypatch):
    """The checkout's central_server/ is on sys.path, so source discovery
    always succeeds; only the installed distribution proves its dependencies
    are there. A missing one must reach the first-run installer."""
    import importlib.metadata

    ms.use_checkout_python_code()
    real = importlib.metadata.distribution

    def fake(name):
        if name == "central-server":
            raise importlib.metadata.PackageNotFoundError(name)
        return real(name)

    monkeypatch.setattr(importlib.metadata, "distribution", fake)
    with pytest.raises(ImportError, match="central-server"):
        ms._require_installed_distributions()
    monkeypatch.setattr(importlib.metadata, "distribution", real)
    ms._require_installed_distributions()  # this env has both


def test_wsl_source_copy_leaves_out_the_checkouts_agent_identity(tmp_path):
    """`up --wsl` copies mobaide_agent into the distro. The checkout's own
    .env and stores hold the Windows dev agent's identity and must never ride
    along, or the WSL agent would boot as that agent."""
    root = tmp_path / "mobaide_agent"
    for rel in (
        "pyproject.toml", "mobaide/__init__.py", "mobaide/agent/env.template",
        "mobaide/agent/state/keep.py", ".env", "users.json", "projects.json",
        "state/agent.json", "tests/test_x.py", "mobaide/__pycache__/x.pyc",
        "mobaide_agent.egg-info/PKG-INFO",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x", encoding="utf-8")

    with tarfile.open(fileobj=io.BytesIO(ms.agent_source_tarball(root))) as tar:
        names = set(tar.getnames())

    assert names == {
        "pyproject.toml", "mobaide/__init__.py", "mobaide/agent/env.template",
        "mobaide/agent/state/keep.py",
    }


_WSL_NOW = "{23371C25-B1E9-4492-85F2-B5ADFA5A6C45}"


def _fw_rule(name=ms.WSL_FIREWALL_RULE, action="Allow", profile="Any", interfaces="Any",
             protocol="Any", local_ports="Any", remote="Any"):
    return {"id": "{rule}", "name": name, "action": action, "profile": profile,
            "interfaces": interfaces, "protocol": protocol, "local_ports": local_ports,
            "remote": remote}


def _block(**kw):
    return _fw_rule(name="python.exe", action="Block", profile="Public", **kw)


@pytest.mark.parametrize(("rules", "expected"), [
    # Pinned to the WSL adapter's GUID from before a reboot: the bug this guards.
    ([_fw_rule(interfaces=["6d0bede9-fe2c-4ac4-a878-024063754413"])], ["no longer exists"]),
    # ConvertTo-Json collapses a one-item list to the bare item.
    (_fw_rule(interfaces="23371c25-b1e9-4492-85f2-b5adfa5a6c45"), []),
    ([_fw_rule()], []),
    # A "Cancel" on the Defender prompt leaves a block rule; it beats any allow.
    ([_fw_rule(), _block()], ["Remove-NetFirewallRule -Name"]),
    ([_block(protocol="TCP", local_ports=["9000-9010"])], ["Remove-NetFirewallRule -Name"]),
    # Blocks that do not match the forwarder's traffic are never reported.
    ([_fw_rule(name="python.exe", action="Block", profile="Private")], []),
    ([_block(protocol="UDP")], []),
    ([_block(protocol="TCP", local_ports="8080")], []),
    # Scoped to some addresses: maybe deliberate, so no removal is suggested.
    ([_block(remote="203.0.113.0/24")], ["check it before"]),
])
def test_wsl_firewall_problems_find_rules_that_keep_the_wsl_agent_out(rules, expected):
    problems = ms.wsl_firewall_problems({"wsl_adapters": _WSL_NOW, "rules": rules}, 9001)
    assert len(problems) == len(expected)
    for problem, needle in zip(problems, expected):
        assert needle in problem
    assert not any("Remove-" in p for p in problems if "check it before" in p)


def test_wsl_firewall_hint_scopes_by_address_range_not_adapter():
    """The adapter GUID changes on every reboot; the printed rule must not
    depend on it, and must not open Python to every Public network."""
    hint = ms.wsl_firewall_hint(9001, "172.31.112.1", [])
    assert "-RemoteAddress 172.16.0.0/12" in hint
    assert "-InterfaceAlias" not in hint
    assert "-LocalPort 9001" in hint


def test_wsl_forwarder_relays_on_a_port_of_its_own():
    """The firewall rule opens only the forwarder's port, so the forwarder
    must not share the server's port, and must carry traffic to it."""
    import socket
    import threading

    server = socket.create_server(("127.0.0.1", 0))
    server_port = server.getsockname()[1]

    def echo():
        conn, _ = server.accept()
        conn.sendall(conn.recv(16).upper())
        conn.close()

    threading.Thread(target=echo, daemon=True).start()
    forwarder = ms.LoopbackForwarder("127.0.0.1", 0, ("127.0.0.1", server_port))
    try:
        listen_port = forwarder._sock.getsockname()[1]
        assert listen_port != server_port
        with socket.create_connection(("127.0.0.1", listen_port), timeout=5) as client:
            client.sendall(b"ping")
            assert client.recv(16) == b"PING"
    finally:
        forwarder.close()
        server.close()


def test_cloud_voice_settings_reach_the_server_only_when_asked(monkeypatch, tmp_path):
    """Cloud voice input stays off unless `up` asks for it: a shell that
    exports CLOUD_VOICE_* (a sourced central_server .env) must not silently
    send the stack's dictations to a real speech service."""
    stray = {
        "CLOUD_VOICE_URL": "https://stray.test",
        "CLOUD_VOICE_API_KEY": "stray-key",
        "CLOUD_VOICE_MODEL": "stray-model",
    }
    for name, value in stray.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLOUD_VOICE_ENABLED", "true")
    state = {"jwt_secret_key": "secret"}

    def server_env(argv, fake=None):
        args = ms.build_parser().parse_args(argv)
        return ms.build_server_env(
            state, args, tmp_path / "server", ms.cloud_voice_env(args, fake)
        )

    env = server_env(["up"])
    assert [name for name in env if name.startswith("CLOUD_VOICE_")] == []

    env = server_env(["up", "--cloud-voice"])
    assert {name: env[name] for name in stray} == stray

    fake = argparse.Namespace(url="http://127.0.0.1:1", key="fake-key", model="fake-speech")
    env = server_env(["up", "--fake-cloud-voice"], fake)
    assert {name: env[name] for name in stray} == {
        "CLOUD_VOICE_URL": fake.url,
        "CLOUD_VOICE_API_KEY": fake.key,
        "CLOUD_VOICE_MODEL": fake.model,
    }

    # A half-set environment is an error, not a half-configured server.
    monkeypatch.setenv("MOBAIDE_RELEASE_DIR", str(tmp_path / "release"))
    monkeypatch.delenv("CLOUD_VOICE_API_KEY")
    with pytest.raises(SystemExit):
        server_env(["up", "--cloud-voice"])


def test_fake_speech_service_answers_the_servers_own_client(tmp_path):
    """`up --fake-cloud-voice` is only useful while the fake speaks what
    central_server sends: the server's real client must get a transcript from
    it, and the down flag must read as an outage that ends when it is removed."""
    from central_server.cloud_voice.speech_client import SpeechClient, SpeechServiceError

    down_flag = tmp_path / ms.FAKE_SPEECH_DOWN_NAME
    fake = ms.FakeSpeechService(down_flag)
    one_second = bytes(32000)

    async def transcribe(key: str) -> str:
        client = SpeechClient(base_url=fake.url, api_key=key, model=fake.model)
        try:
            answer = await client.transcribe(
                one_second, user="u1", max_tokens=64, timeout=5.0
            )
            return answer.text
        finally:
            await client.aclose()

    try:
        assert asyncio.run(transcribe(fake.key)) == "fake cloud transcript 1000 ms"

        down_flag.touch()
        with pytest.raises(SpeechServiceError) as outage:
            asyncio.run(transcribe(fake.key))
        assert outage.value.kind == "unavailable"
        down_flag.unlink()
        assert asyncio.run(transcribe(fake.key)) == "fake cloud transcript 1000 ms"

        with pytest.raises(SpeechServiceError) as rejected:
            asyncio.run(transcribe("not-the-key"))
        assert rejected.value.kind == "unavailable"
    finally:
        fake.close()
