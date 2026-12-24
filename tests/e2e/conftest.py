"""Subprocess-orchestration fixtures for the cross-platform E2E harness.

Boots the real central server + real mobaide agent as subprocesses on ephemeral
loopback ports (via pytest-xprocess). The agent boots unpaired, as after an
install, and shows a version 2 pairing code; the mock client claims it at the
relay and enrols its device with the agent on the secure channel. Readiness is
gated on ``agents_online >= 1`` before a configured ``MockMobileClient`` is
yielded. Teardown is guaranteed (process-tree kill + tmp-dir removal) on pass,
fail, or Ctrl-C, leaving no orphans.

Run from the repo root with both packages installed editable:
    python -m pytest tests/e2e/ -v
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
import psutil
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from xprocess import ProcessStarter

import mobaide
from hostile_relay import TunnelTap
from mobaide.agent._env_writer import env_path_for_prefix
from mobaide.agent.updater import InstallLayout
from mobaide.manifest_signing import canonical_json
from mobaide.secure_channel.store import SecureSettings, secure_channel_dir
from mock_mobile_client import MockDevice, MockMobileClient, SecureResponse

# The headless client uses the `websockets` asyncio client, which hangs under the
# Windows Proactor loop; force the Selector policy before any asyncio.run() in a test.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

E2E_EMAIL = "e2e-harness@test.local"
E2E_PASSWORD = "E2eHarnessPass123!"

# Seeded via ADMIN_SEED_EMAIL/ADMIN_SEED_PASSWORD below, purely so the harness
# can authenticate the admin-gated /api/health counts for the readiness poll
# (see wait_agents_online). Never used as the mobile-owner identity.
E2E_ADMIN_EMAIL = "e2e-harness-admin@test.local"
E2E_ADMIN_PASSWORD = "E2eHarnessAdminPass123!"


# What a developer's shell may export for a real agent; a harness agent takes
# its identity and its trust key from its own prefix only.
_INHERITED_AGENT_VARS = (
    "RELAY_SERVER_URL",
    "RELAY_AGENT_ID",
    "RELAY_AGENT_TOKEN",
    "MOBAIDE_AGENT_TRUST_KEY",
    "MOBAIDE_AGENT_PAIRING_QR_VERSION",
)
_PAIRING_CODE_PREFIXES = ("MOBA1|", "MOBA2|")


@dataclass(frozen=True)
class RelayTrust:
    """The keys of one harness run, made at run time.

    The release key signs the manifest and is what each agent prefix pins.
    The manifest names the relay pairing key, which signs the credential
    push of a QR pairing.
    """

    release_public_key: str
    pairing_private_key: str
    release_token: str
    signed_manifest: dict


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _make_relay_trust() -> RelayTrust:
    release_key = Ed25519PrivateKey.generate()
    pairing_key = Ed25519PrivateKey.generate()
    # The agent's own version: an agent takes trust data only from a manifest
    # that is not older than itself, and installs only a newer one.
    body = {
        "version": mobaide.__version__,
        "tarball_url": "https://e2e.invalid/agent.tar.gz",
        "tarball_sha256": "0" * 64,
        "wheel_url": "https://e2e.invalid/agent.whl",
        "wheel_sha256": "0" * 64,
        "released_at": datetime.now(timezone.utc).isoformat(),
        "trust": {
            "relay_pairing_public_keys": [
                _b64(pairing_key.public_key().public_bytes_raw())
            ],
        },
    }
    return RelayTrust(
        release_public_key=_b64(release_key.public_key().public_bytes_raw()),
        pairing_private_key=_b64(pairing_key.private_bytes_raw()),
        release_token=secrets.token_urlsafe(24),
        signed_manifest={
            "body": body,
            "signature_b64": _b64(release_key.sign(canonical_json(body))),
        },
    )


def _prepare_unpaired_prefix(prefix: Path, relay_ws_url: str, trust: RelayTrust) -> None:
    """Lay out a prefix as the installer leaves it: the pinned release key and
    an env file that names the relay but no agent identity yet."""
    layout = InstallLayout(prefix=prefix)
    layout.trust_dir.mkdir(parents=True, exist_ok=True)
    layout.trust_public_key.write_text(
        trust.release_public_key + "\n", encoding="utf-8", newline="\n"
    )
    env_file = env_path_for_prefix(prefix)
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(
        f"RELAY_SERVER_URL={relay_ws_url}\n", encoding="utf-8", newline="\n"
    )


def _agent_base_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in _INHERITED_AGENT_VARS:
        env.pop(var, None)
    return env


def _unpaired_agent_env(relay_ws_url: str, *, qr_version: int) -> dict[str, str]:
    return {
        "RELAY_SERVER_URL": relay_ws_url,
        # The loopback relay is plain ws/http, for the tunnel and for pairing.
        "MOBAIDE_AGENT_ALLOW_INSECURE_TRUST_KEY_FETCH": "1",
        "MOBAIDE_AGENT_PAIRING_QR_VERSION": str(qr_version),
        # The agent prints its code under a QR; the code line must reach the
        # log whatever the console code page of the runner is.
        "PYTHONIOENCODING": "utf-8",
    }


def run_agent_cli(
    prefix: Path,
    *args: str,
    timeout: float = 60.0,
    extra_env: dict[str, str] | None = None,
):
    """Run ``mobaide-agent <args> --prefix <prefix>`` as a person at the computer does."""
    env = _agent_base_env()
    env.update(
        MOBAIDE_AGENT_PREFIX=str(prefix),
        PYTHONIOENCODING="utf-8",
        PYTHONUNBUFFERED="1",
    )
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, "-m", "mobaide", *args, "--prefix", str(prefix)],
        env=env,
        cwd=str(prefix),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def enrolment_code(prefix: Path) -> str:
    """A fresh enrolment code of the paired agent in ``prefix`` (``devices add``)."""
    result = run_agent_cli(prefix, "devices", "add", "--no-wait")
    codes = [line for line in result.stdout.splitlines() if line.startswith("MOBA2|")]
    assert result.returncode == 0 and len(codes) == 1, (
        f"devices add failed (exit {result.returncode}): {result.stderr}"
    )
    return codes[0]


def _wait_for_log(
    log_path: Path,
    find: Callable[[str], str | None],
    what: str,
    *,
    timeout: float = 60.0,
) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            found = find(log_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            found = None
        if found:
            return found
        time.sleep(0.2)
    raise TimeoutError(f"{what} not in {log_path} after {timeout}s")


_CODE_READY_NOTICE = "A pairing code is ready"


def _latest_pairing_code(log_text: str) -> str | None:
    for line in reversed(log_text.splitlines()):
        if line.startswith(_PAIRING_CODE_PREFIXES):
            return line.strip()
    return None


def _pairing_ready(log_text: str) -> str | None:
    if _CODE_READY_NOTICE in log_text:
        return _CODE_READY_NOTICE
    return _latest_pairing_code(log_text)


def _shown_pairing_code(prefix: Path, qr_version: int) -> str:
    """The code that ``mobaide-agent show-qr`` shows at the computer.

    A version 2 code holds a pairing secret, so the service log never has it:
    only the interactive command prints it.
    """
    result = run_agent_cli(
        prefix,
        "show-qr",
        "--require-pending",
        extra_env={"MOBAIDE_AGENT_PAIRING_QR_VERSION": str(qr_version)},
    )
    codes = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.startswith(_PAIRING_CODE_PREFIXES)
    ]
    assert result.returncode == 0 and len(codes) == 1, (
        f"show-qr failed (exit {result.returncode}): {result.stderr}"
    )
    return codes[0]


def _pair_by_qr(
    client: MockMobileClient,
    log_path: Path,
    prefix: Path,
    device: MockDevice,
    name: str,
    *,
    qr_version: int,
) -> tuple[str, str]:
    """Claim the code that an unpaired agent shows; return (agent_id, code)."""
    _wait_for_log(log_path, _pairing_ready, "pairing code")
    code = _shown_pairing_code(prefix, qr_version)
    assert code.startswith(f"MOBA{qr_version}|"), code[:6]
    agent_id = client.claim_pairing_code(code, device, friendly_name=name)
    client.wait_agent_online(agent_id)
    return agent_id, code


@dataclass
class SpawnedAgent:
    """An extra agent subprocess a test owns outright (see ``spawn_agent``)."""

    agent_id: str
    agent_token: str
    prefix: Path
    log_path: Path
    # The code that the agent showed, when a device paired it by QR.
    pairing_code: str = ""
    _boot: Callable[..., Path] | None = field(default=None, repr=False)
    _stop: Callable[[], None] | None = field(default=None, repr=False)

    def log_text(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def restart(self, extra_env: dict[str, str] | None = None) -> None:
        """Stop the process and start a new one on the same prefix; return
        once the new process has its relay tunnel. ``extra_env`` changes the
        environment of the new process and of later starts."""
        assert self._boot is not None and self._stop is not None
        self._stop()
        self.log_path = self._boot(extra_env)
        _wait_for_log(
            self.log_path,
            lambda text: "relay.authenticated" if "relay.authenticated" in text else None,
            "relay tunnel after restart",
        )


@dataclass
class Harness:
    """What the ``e2e_stack`` fixture hands to a test."""

    server_base: str
    server_port: int
    agent_id: str
    access_token: str
    admin_token: str
    client: MockMobileClient
    tmp: Path
    # The device that paired the stack agent by QR; enrolled with it.
    device: MockDevice
    agent_prefix: Path
    trust: RelayTrust
    # The relay's own log: the output of the server process.
    server_log: Path | None = None

    def agent_cli(self, prefix: Path, *args: str):
        return run_agent_cli(prefix, *args)

    def enrolment_code(self, prefix: Path | None = None) -> str:
        return enrolment_code(prefix or self.agent_prefix)


def _free_port() -> int:
    """Reserve an ephemeral loopback port and release it for the subprocess to bind.

    Deliberately does NOT set SO_REUSEADDR (avoids the bind-then-report port-theft race).
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def _force_kill_tree(pid: int | None) -> None:
    """psutil fallback tree-kill for any child that escaped xprocess's terminate()."""
    if not pid or pid == os.getpid():
        return
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = parent.children(recursive=True)
    procs.append(parent)
    for p in procs:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(procs, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass


def _terminate(xprocess, name: str) -> None:
    """Terminate a managed process and its tree; never raises (finalizer-safe)."""
    try:
        info = xprocess.getinfo(name)
    except Exception:
        return
    pid = getattr(info, "pid", None)
    try:
        info.terminate(timeout=15)
    except Exception:
        pass
    _force_kill_tree(pid)


def _make_starter(*, args, env, cwd, ready):
    """Build a ProcessStarter subclass that gates readiness on an HTTP health probe.

    Attributes are defined in the class body (not post-assigned) so the abstract
    ``args`` member is satisfied and the subclass is instantiable.
    """
    _args = list(args)
    _env = dict(env)
    _cwd = str(cwd)

    class _Starter(ProcessStarter):
        args = _args
        env = _env
        popen_kwargs = {"cwd": _cwd}
        pattern = None  # readiness comes from startup_check, not log scraping
        timeout = 60
        terminate_on_interrupt = True

        def startup_check(self):
            return ready()

    return _Starter


def _server_ready(port: int):
    def check() -> bool:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
            return r.status_code == 200
        except Exception:
            return False

    return check


def _agent_ready(port: int):
    def check() -> bool:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1.5)
            return r.status_code == 200 and r.json().get("status") == "ok"
        except Exception:
            return False

    return check


@pytest.fixture(scope="session")
def e2e_stack(request, xprocess):
    """Session-scoped: real server + agent subprocesses + provisioned mobile client."""
    tmp = Path(tempfile.mkdtemp(prefix="cla78-e2e-"))
    request.addfinalizer(lambda: shutil.rmtree(tmp, ignore_errors=True))

    jwt_secret = secrets.token_urlsafe(32)
    server_port = _free_port()
    agent_port = _free_port()
    server_name = f"cla78_server_{server_port}"
    agent_name = f"cla78_agent_{agent_port}"
    server_dir = tmp / "server"
    agent_dir = tmp / "agent"
    server_dir.mkdir(parents=True, exist_ok=True)
    agent_dir.mkdir(parents=True, exist_ok=True)

    # Register terminations up-front so a failed ensure() cannot orphan a process.
    request.addfinalizer(lambda: _terminate(xprocess, server_name))

    trust = _make_relay_trust()
    server_env = {
        **os.environ,
        "MOBAIDE_ENV": "test",
        "JWT_SECRET_KEY": jwt_secret,
        "MANIFEST_SIGNING_PUBLIC_KEY": trust.release_public_key,
        "MANIFEST_SIGNING_PRIVATE_KEY": "",
        "RELAY_PAIRING_PRIVATE_KEY": trust.pairing_private_key,
        "RELEASE_AUTH_TOKEN": trust.release_token,
        "PUBLIC_BASE_URL": "",
        "EMAIL_VERIFICATION_REQUIRED": "false",
        "ADMIN_SEED_EMAIL": E2E_ADMIN_EMAIL,
        "ADMIN_SEED_PASSWORD": E2E_ADMIN_PASSWORD,
        "HOST": "127.0.0.1",
        "PORT": str(server_port),
        "DB_PATH": str(server_dir / "central.db"),
        "MANIFEST_STORE_PATH": str(server_dir / "manifest.json"),
        "LOG_FORMAT": "console",
        "LOG_LEVEL": "INFO",
        "PYTHONUNBUFFERED": "1",
    }
    server_starter = _make_starter(
        args=[sys.executable, "-u", "-m", "central_server"],
        env=server_env,
        cwd=tmp,
        ready=_server_ready(server_port),
    )
    _server_pid, server_log = xprocess.ensure(server_name, server_starter)

    client = MockMobileClient(f"http://127.0.0.1:{server_port}")
    request.addfinalizer(client.close)
    access_token = client.register_and_login(E2E_EMAIL, E2E_PASSWORD)

    # An unpaired agent learns the relay pairing key from the signed manifest,
    # so the manifest is published, as a release does, before the agent boots.
    httpx.post(
        f"http://127.0.0.1:{server_port}/api/internal/agent_manifest",
        json=trust.signed_manifest,
        headers={"X-Release-Token": trust.release_token},
        timeout=30,
    ).raise_for_status()

    relay_ws_url = f"ws://127.0.0.1:{server_port}"
    _prepare_unpaired_prefix(agent_dir, relay_ws_url, trust)
    request.addfinalizer(lambda: _terminate(xprocess, agent_name))
    agent_env = {
        **_agent_base_env(),
        **_unpaired_agent_env(relay_ws_url, qr_version=2),
        "MOBAIDE_ENV": "test",
        "JWT_SECRET_KEY": jwt_secret,
        "HOST": "127.0.0.1",
        "PORT": str(agent_port),
        "MOBAIDE_AGENT_ALLOW_INSECURE_WS": "1",
        "MOBAIDE_AGENT_PREFIX": str(agent_dir),
        # Voice against the generated fake model (no 670 MB download); an
        # inherited MOBAIDE_VOICE_DIR must not point it at a real install.
        "MOBAIDE_VOICE_FAKE": "1",
        "MOBAIDE_VOICE_DIR": "",
        "MOBAIDE_WORKTREES_DIR": str(agent_dir / "worktrees"),
        "LOG_FORMAT": "console",
        "LOG_LEVEL": "INFO",
        "PYTHONUNBUFFERED": "1",
    }
    agent_starter = _make_starter(
        args=[sys.executable, "-u", "-m", "mobaide"],
        env=agent_env,
        cwd=tmp,
        ready=_agent_ready(agent_port),
    )
    _pid, agent_log = xprocess.ensure(agent_name, agent_starter)

    # The real QR flow: the device scans the code on the computer, claims the
    # nonce at the relay, and enrols with the agent key and the one-time
    # pairing secret that only the code carries.
    device = MockDevice(name="e2e-paired-device")
    agent_id, pairing_code = _pair_by_qr(
        client, Path(agent_log), agent_dir, device, "e2e-agent", qr_version=2
    )
    asyncio.run(client.enrol(device, pairing_code, agent_id=agent_id))

    # The correct cross-process gate: wait for the relay handshake, not bare HTTP 200.
    # agents_online is admin-gated, so poll with the seeded admin's token, not the
    # mobile-owner's (which the agent-ownership endpoints reject as admin anyway).
    admin_token = client.login(E2E_ADMIN_EMAIL, E2E_ADMIN_PASSWORD)
    client.wait_agents_online(1, timeout=45, token=admin_token)

    yield Harness(
        server_base=f"http://127.0.0.1:{server_port}",
        server_port=server_port,
        agent_id=agent_id,
        access_token=access_token,
        admin_token=admin_token,
        client=client,
        tmp=tmp,
        device=device,
        agent_prefix=agent_dir,
        trust=trust,
        server_log=Path(server_log),
    )


def _agent_spawner(request, xprocess, e2e_stack):
    """The factory behind ``spawn_agent``. The agents stop when ``request`` ends."""

    def spawn(
        name: str,
        *,
        extra_env: dict[str, str] | None = None,
        claimed_by: MockDevice | None = None,
        qr_version: int = 1,
    ) -> SpawnedAgent:
        relay_ws_url = f"ws://127.0.0.1:{e2e_stack.server_port}"
        prefix = e2e_stack.tmp / f"cla78_extra_agent_{secrets.token_hex(4)}"
        prefix.mkdir(parents=True, exist_ok=True)
        agent_id = agent_token = ""
        if claimed_by is None:
            agent_id, agent_token = e2e_stack.client.create_agent(name)
            identity = {
                "RELAY_SERVER_URL": relay_ws_url,
                "RELAY_AGENT_ID": agent_id,
                "RELAY_AGENT_TOKEN": agent_token,
            }
        else:
            _prepare_unpaired_prefix(prefix, relay_ws_url, e2e_stack.trust)
            identity = _unpaired_agent_env(relay_ws_url, qr_version=qr_version)
        env = {
            **_agent_base_env(),
            **identity,
            "MOBAIDE_ENV": "test",
            "MOBAIDE_WORKTREES_DIR": str(prefix / "worktrees"),
            "JWT_SECRET_KEY": secrets.token_urlsafe(32),
            "HOST": "127.0.0.1",
            "MOBAIDE_AGENT_ALLOW_INSECURE_WS": "1",
            "MOBAIDE_AGENT_PREFIX": str(prefix),
            "LOG_FORMAT": "console",
            "LOG_LEVEL": "INFO",
            "PYTHONUNBUFFERED": "1",
            **(extra_env or {}),
        }
        running: list[str] = []

        def boot(overrides: dict[str, str] | None = None) -> Path:
            # A new port and a new process name for each start: the old port
            # can still be closing, and each process keeps its own log.
            env.update(overrides or {})
            agent_port = _free_port()
            process_name = f"cla78_extra_agent_{agent_port}"
            request.addfinalizer(lambda: _terminate(xprocess, process_name))
            starter = _make_starter(
                args=[sys.executable, "-u", "-m", "mobaide"],
                env={**env, "PORT": str(agent_port)},
                cwd=e2e_stack.tmp,
                ready=_agent_ready(agent_port),
            )
            _pid, log_path = xprocess.ensure(process_name, starter)
            running.append(process_name)
            return Path(log_path)

        def stop() -> None:
            _terminate(xprocess, running.pop())

        agent = SpawnedAgent(
            agent_id=agent_id,
            agent_token=agent_token,
            prefix=prefix,
            log_path=boot(),
            _boot=boot,
            _stop=stop,
        )
        if claimed_by is not None:
            agent.agent_id, agent.pairing_code = _pair_by_qr(
                e2e_stack.client,
                agent.log_path,
                agent.prefix,
                claimed_by,
                name,
                qr_version=qr_version,
            )
        return agent

    return spawn


@pytest.fixture
def spawn_agent(request, xprocess, e2e_stack):
    """Factory for a dedicated agent subprocess on the shared relay.

    For tests that remove, restart or break their agent: the session-scoped
    ``e2e_stack`` agent is shared by every other test and must stay online.

    With ``claimed_by`` the agent boots unpaired and that device pairs it by
    QR; else the harness registers it over REST and hands it its credentials.
    """
    return _agent_spawner(request, xprocess, e2e_stack)


@dataclass
class TappedAgent:
    """An agent whose relay tunnel passes through a ``TunnelTap``, and the
    device that paired it with a version 2 code and is enrolled with it."""

    agent: SpawnedAgent
    tap: TunnelTap
    device: MockDevice
    token: str

    @property
    def agent_id(self) -> str:
        return self.agent.agent_id

    def cli(self, *args: str):
        return run_agent_cli(self.agent.prefix, *args)

    def is_strict(self) -> bool:
        return SecureSettings(secure_channel_dir(self.agent.prefix)).strict_mode

    def set_mode(self, mode: str) -> dict | None:
        """Run ``mobaide-agent mode <mode>`` at the computer. Return the
        ``secure_mode`` notice of the running agent, once it sent it."""
        strict = mode == "strict"
        if self.is_strict() == strict:
            return None
        since = self.tap.mark()
        keep = ["--keep-browsers"] if strict else []
        result = self.cli("mode", mode, "--yes", *keep)
        assert result.returncode == 0, result.stderr
        return self.tap.wait_control(since=since, type="secure_mode", strict=strict)

    @contextlib.contextmanager
    def strict(self):
        """Strict mode for the ``with`` block; compatible mode again after it."""
        self.set_mode("strict")
        try:
            yield
        finally:
            self.set_mode("compatible")


def _tapped_agent(request, xprocess, stack, name: str) -> TappedAgent:
    """A new agent on the relay of ``stack``, behind a ``TunnelTap``, until
    ``request`` ends."""
    client = stack.client
    device = MockDevice(name="e2e-tapped-owner")
    agent = _agent_spawner(request, xprocess, stack)(name, claimed_by=device, qr_version=2)
    token = client.mint_mobile_token(agent.agent_id, device=device)
    asyncio.run(
        client.enrol(device, agent.pairing_code, agent_id=agent.agent_id, mobile_token=token)
    )
    tap = TunnelTap(f"ws://127.0.0.1:{stack.server_port}").start()
    request.addfinalizer(tap.stop)
    agent.restart({"RELAY_SERVER_URL": tap.ws_base})
    client.wait_agent_online(agent.agent_id)
    return TappedAgent(agent=agent, tap=tap, device=device, token=token)


@pytest.fixture(scope="module")
def tapped_agent(request, xprocess, e2e_stack):
    """An agent of its own for the tests of one module, behind a
    ``TunnelTap``. It starts in compatible mode; a test that turns strict mode
    on turns it off again."""
    return _tapped_agent(request, xprocess, e2e_stack, "e2e-tapped-agent")


PREVIEW_DOMAIN_HOST = "preview.e2e.test"


@dataclass
class PreviewStack:
    """What ``preview_stack`` hands to a test: a relay with dev-server previews
    on and an agent on it. The agent was registered over REST and has no
    enrolled device, so the plaintext relay route may open its grants. With a
    ``device``, the agent API calls go over the secure channel instead.
    Preview hosts are ``<label>.preview.e2e.test:<server_port>``; no DNS name
    resolves them, so a test connects to 127.0.0.1 and sends ``Host`` itself."""

    server_base: str
    server_port: int
    agent_id: str
    mobile_token: str
    client: MockMobileClient
    tmp: Path
    server_log: Path
    agent_log: Path
    trust: RelayTrust
    device: MockDevice | None = None

    def agent_api(self, method: str, path: str, body: Any = None) -> SecureResponse:
        if self.device is None:
            answer = self.client.proxy_request(
                self.agent_id, self.mobile_token, method, path, body
            )
            return SecureResponse(answer.status_code, answer.json() if answer.content else None)
        return asyncio.run(
            self.client.secure_request(
                self.device, self.agent_id, self.mobile_token, method, path, body
            )
        )


@pytest.fixture(scope="module")
def preview_stack(request, xprocess):
    """A relay of its own with previews on (plain HTTP, as ``manual_stack up
    --preview``), so the shared ``e2e_stack`` relay keeps them off."""
    tmp = Path(tempfile.mkdtemp(prefix="cla78-preview-"))
    request.addfinalizer(lambda: shutil.rmtree(tmp, ignore_errors=True))

    server_port = _free_port()
    server_name = f"cla78_preview_server_{server_port}"
    server_dir = tmp / "server"
    server_dir.mkdir(parents=True, exist_ok=True)
    request.addfinalizer(lambda: _terminate(xprocess, server_name))
    trust = _make_relay_trust()
    server_env = {
        **os.environ,
        "MOBAIDE_ENV": "test",
        "JWT_SECRET_KEY": secrets.token_urlsafe(32),
        "MANIFEST_SIGNING_PUBLIC_KEY": trust.release_public_key,
        "MANIFEST_SIGNING_PRIVATE_KEY": "",
        "RELAY_PAIRING_PRIVATE_KEY": trust.pairing_private_key,
        "RELEASE_AUTH_TOKEN": trust.release_token,
        "PUBLIC_BASE_URL": "",
        "EMAIL_VERIFICATION_REQUIRED": "false",
        "HOST": "127.0.0.1",
        "PORT": str(server_port),
        "DB_PATH": str(server_dir / "central.db"),
        "MANIFEST_STORE_PATH": str(server_dir / "manifest.json"),
        "PREVIEW_ENABLED": "true",
        "PREVIEW_DOMAIN": f"{PREVIEW_DOMAIN_HOST}:{server_port}",
        "PREVIEW_INSECURE_HTTP": "true",
        "LOG_FORMAT": "console",
        "LOG_LEVEL": "INFO",
        "PYTHONUNBUFFERED": "1",
    }
    _pid, server_log = xprocess.ensure(
        server_name,
        _make_starter(
            args=[sys.executable, "-u", "-m", "central_server"],
            env=server_env,
            cwd=tmp,
            ready=_server_ready(server_port),
        ),
    )

    server_base = f"http://127.0.0.1:{server_port}"
    client = MockMobileClient(server_base)
    request.addfinalizer(client.close)
    client.register_and_login(E2E_EMAIL, E2E_PASSWORD)
    httpx.post(
        f"{server_base}/api/internal/agent_manifest",
        json=trust.signed_manifest,
        headers={"X-Release-Token": trust.release_token},
        timeout=30,
    ).raise_for_status()

    agent_id, agent_token = client.create_agent("e2e-preview-agent")
    agent_port = _free_port()
    agent_name = f"cla78_preview_agent_{agent_port}"
    prefix = tmp / "agent"
    prefix.mkdir(parents=True, exist_ok=True)
    request.addfinalizer(lambda: _terminate(xprocess, agent_name))
    agent_env = {
        **_agent_base_env(),
        "RELAY_SERVER_URL": f"ws://127.0.0.1:{server_port}",
        "RELAY_AGENT_ID": agent_id,
        "RELAY_AGENT_TOKEN": agent_token,
        "MOBAIDE_ENV": "test",
        "JWT_SECRET_KEY": secrets.token_urlsafe(32),
        "HOST": "127.0.0.1",
        "PORT": str(agent_port),
        "MOBAIDE_AGENT_ALLOW_INSECURE_WS": "1",
        "MOBAIDE_AGENT_PREFIX": str(prefix),
        "MOBAIDE_WORKTREES_DIR": str(prefix / "worktrees"),
        "LOG_FORMAT": "console",
        "LOG_LEVEL": "INFO",
        "PYTHONUNBUFFERED": "1",
    }
    _pid, agent_log = xprocess.ensure(
        agent_name,
        _make_starter(
            args=[sys.executable, "-u", "-m", "mobaide"],
            env=agent_env,
            cwd=tmp,
            ready=_agent_ready(agent_port),
        ),
    )
    client.wait_agent_online(agent_id)

    return PreviewStack(
        server_base=server_base,
        server_port=server_port,
        agent_id=agent_id,
        mobile_token=client.mint_mobile_token(agent_id),
        client=client,
        tmp=tmp,
        server_log=Path(server_log),
        agent_log=Path(agent_log),
        trust=trust,
    )


@pytest.fixture(scope="module")
def tapped_preview_agent(request, xprocess, preview_stack):
    """``tapped_agent`` on the relay of ``preview_stack``, which has previews on."""
    return _tapped_agent(request, xprocess, preview_stack, "e2e-tapped-preview-agent")
