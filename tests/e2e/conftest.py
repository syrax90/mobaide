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
import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Callable

import httpx
import psutil
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from xprocess import ProcessStarter

import mobaide
from agent_pairing import b64, code_in, public_key_text, signed_manifest, write_installed_prefix
from hostile_relay import TunnelTap
from mobaide.agent._env_writer import env_path_for_prefix, parse_env_file
from mobaide.secure_channel.store import SecureSettings, secure_channel_dir
from mock_mobile_client import EnrolledApp, MockDevice, MockMobileClient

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
)


@dataclass(frozen=True)
class RelayTrust:
    """The keys of one harness run, made at run time.

    The release key signs the manifest and is what each agent prefix pins.
    The manifest names the relay pairing key, which signs the credential
    push of a QR pairing.
    """

    release_key: Ed25519PrivateKey
    pairing_key: Ed25519PrivateKey
    release_token: str

    def sign_manifest(self, version: str, **release: str) -> dict:
        return signed_manifest(self.release_key, self.pairing_key, version, **release)


def _agent_base_env() -> dict[str, str]:
    env = dict(os.environ)
    for var in _INHERITED_AGENT_VARS:
        env.pop(var, None)
    return env


def _unpaired_agent_env(relay_ws_url: str) -> dict[str, str]:
    return {
        "RELAY_SERVER_URL": relay_ws_url,
        # The loopback relay is plain ws/http, for the tunnel and for pairing.
        "MOBAIDE_AGENT_ALLOW_INSECURE_TRUST_KEY_FETCH": "1",
        "PYTHONIOENCODING": "utf-8",
    }


def run_agent_cli(prefix: Path, *args: str, timeout: float = 60.0):
    """Run ``mobaide-agent <args> --prefix <prefix>`` as a person at the computer does."""
    env = _agent_base_env()
    env.update(
        MOBAIDE_AGENT_PREFIX=str(prefix),
        PYTHONIOENCODING="utf-8",
        PYTHONUNBUFFERED="1",
    )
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
    code = code_in(result.stdout)
    assert result.returncode == 0 and code, (
        f"devices add failed (exit {result.returncode}): {result.stderr}"
    )
    return code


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


def _pair_by_qr(
    client: MockMobileClient,
    log_path: Path,
    prefix: Path,
    device: MockDevice,
    name: str,
) -> EnrolledApp:
    """Pair an unpaired agent as a user does, with one scan of its code.

    The code holds a pairing secret, so the service log never has it: only
    the interactive command prints it.
    """
    _wait_for_log(
        log_path,
        lambda text: _CODE_READY_NOTICE if _CODE_READY_NOTICE in text else None,
        "pairing code",
    )
    result = run_agent_cli(prefix, "show-qr", "--require-pending")
    code = code_in(result.stdout)
    assert result.returncode == 0 and code, (
        f"show-qr failed (exit {result.returncode}): {result.stderr}"
    )
    return client.pair(device, code, name)


@dataclass
class SpawnedAgent:
    """An extra agent subprocess a test owns outright (see ``spawn_agent``)."""

    # The app of the device that paired the agent and is enrolled with it.
    app: EnrolledApp
    prefix: Path
    log_path: Path
    # The environment of the process. A later start uses it again.
    env: dict[str, str] = field(repr=False)
    _boot: Callable[..., Path] = field(repr=False)
    _stop: Callable[[], None] = field(repr=False)

    @property
    def agent_id(self) -> str:
        return self.app.agent_id

    def relay_token(self) -> str:
        """The relay credential that the pairing wrote into the prefix."""
        return parse_env_file(env_path_for_prefix(self.prefix))["RELAY_AGENT_TOKEN"]

    def stop(self) -> None:
        self._stop()
        self.app.client.wait_agent_offline(self.agent_id)

    def start(self) -> None:
        self.log_path = self._boot()
        self.app.client.wait_agent_online(self.agent_id)

    def log_text(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")

    def relaunch(self, extra_env: dict[str, str] | None = None) -> None:
        """Stop the process and start a new one on the same prefix; return
        once its local API answers. ``extra_env`` changes the environment of
        the new process and of later starts."""
        self._stop()
        self.log_path = self._boot(extra_env)

    def restart(self, extra_env: dict[str, str] | None = None) -> None:
        """``relaunch``, and wait until the new process has its relay tunnel."""
        self.relaunch(extra_env)
        _wait_for_log(
            self.log_path,
            lambda text: "relay.authenticated" if "relay.authenticated" in text else None,
            "relay tunnel after restart",
        )


@dataclass
class Relay:
    """A central server process with a logged-in owner."""

    server_base: str
    server_port: int
    access_token: str
    client: MockMobileClient
    tmp: Path
    trust: RelayTrust
    # The relay's own log: the output of the server process.
    server_log: Path

    def publish_manifest(self, signed_manifest: dict) -> None:
        """Publish a signed release manifest, as the release scripts do."""
        httpx.post(
            f"{self.server_base}/api/internal/agent_manifest",
            json=signed_manifest,
            headers={"X-Release-Token": self.trust.release_token},
            timeout=30,
        ).raise_for_status()


@dataclass
class Harness(Relay):
    """What the ``e2e_stack`` fixture hands to a test."""

    admin_token: str
    # The app of the device that paired the stack agent and is enrolled with it.
    app: EnrolledApp
    agent_prefix: Path

    @property
    def agent_id(self) -> str:
        return self.app.agent_id

    @property
    def device(self) -> MockDevice:
        return self.app.device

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


def _boot_relay(request, xprocess, *, previews: bool = False) -> Relay:
    """Boot a central server and log an owner in. It stops when ``request`` ends."""
    tmp = Path(tempfile.mkdtemp(prefix="cla78-e2e-"))
    request.addfinalizer(lambda: shutil.rmtree(tmp, ignore_errors=True))

    server_port = _free_port()
    server_name = f"cla78_server_{server_port}"
    server_dir = tmp / "server"
    server_dir.mkdir(parents=True, exist_ok=True)

    # Register the termination up-front so a failed ensure() cannot orphan a process.
    request.addfinalizer(lambda: _terminate(xprocess, server_name))

    trust = RelayTrust(
        release_key=Ed25519PrivateKey.generate(),
        pairing_key=Ed25519PrivateKey.generate(),
        release_token=secrets.token_urlsafe(24),
    )
    server_env = {
        **os.environ,
        "MOBAIDE_ENV": "test",
        "JWT_SECRET_KEY": secrets.token_urlsafe(32),
        "MANIFEST_SIGNING_PUBLIC_KEY": public_key_text(trust.release_key),
        "MANIFEST_SIGNING_PRIVATE_KEY": "",
        "RELAY_PAIRING_PRIVATE_KEY": b64(trust.pairing_key.private_bytes_raw()),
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
    if previews:
        server_env.update(
            PREVIEW_ENABLED="true",
            PREVIEW_DOMAIN=f"preview.e2e.test:{server_port}",
            PREVIEW_INSECURE_HTTP="true",
        )
    server_starter = _make_starter(
        args=[sys.executable, "-u", "-m", "central_server"],
        env=server_env,
        cwd=tmp,
        ready=_server_ready(server_port),
    )
    _server_pid, server_log = xprocess.ensure(server_name, server_starter)

    client = MockMobileClient(f"http://127.0.0.1:{server_port}")
    request.addfinalizer(client.close)
    relay = Relay(
        server_base=f"http://127.0.0.1:{server_port}",
        server_port=server_port,
        access_token=client.register_and_login(E2E_EMAIL, E2E_PASSWORD),
        client=client,
        tmp=tmp,
        trust=trust,
        server_log=Path(server_log),
    )
    # Published, as a release does, before an agent boots. It has the agent's
    # own version, so an agent takes its trust data and installs nothing.
    relay.publish_manifest(trust.sign_manifest(mobaide.__version__))
    return relay


@pytest.fixture(scope="session")
def e2e_stack(request, xprocess):
    """Session-scoped: real server + agent subprocesses + provisioned mobile client."""
    relay = _boot_relay(request, xprocess)
    agent = _agent_spawner(request, xprocess, relay)(
        "e2e-agent",
        device=MockDevice(name="e2e-paired-device"),
        # Voice against the generated fake model (no 670 MB download).
        extra_env={"MOBAIDE_VOICE_FAKE": "1"},
    )

    # The correct cross-process gate: wait for the relay handshake, not bare HTTP 200.
    # agents_online is admin-gated, so poll with the seeded admin's token, not the
    # mobile-owner's (which the agent-ownership endpoints reject as admin anyway).
    admin_token = relay.client.login(E2E_ADMIN_EMAIL, E2E_ADMIN_PASSWORD)
    relay.client.wait_agents_online(1, timeout=45, token=admin_token)

    return Harness(
        **{f.name: getattr(relay, f.name) for f in fields(relay)},
        admin_token=admin_token,
        app=agent.app,
        agent_prefix=agent.prefix,
    )


def _agent_spawner(request, xprocess, relay: Relay):
    """The factory behind ``spawn_agent``. The agents stop when ``request`` ends."""

    def spawn(
        name: str,
        *,
        device: MockDevice | None = None,
        extra_env: dict[str, str] | None = None,
        mode: str | None = None,
    ) -> SpawnedAgent:
        relay_ws_url = f"ws://127.0.0.1:{relay.server_port}"
        prefix = relay.tmp / f"cla78_agent_{secrets.token_hex(4)}"
        prefix.mkdir(parents=True, exist_ok=True)
        write_installed_prefix(
            prefix, relay_ws_url, public_key_text(relay.trust.release_key)
        )
        if mode is not None:
            # Before the first start, so no test meets the agent in its default mode.
            chosen = run_agent_cli(prefix, "mode", mode, "--yes")
            assert chosen.returncode == 0, chosen.stderr
        env = {
            **_agent_base_env(),
            **_unpaired_agent_env(relay_ws_url),
            "MOBAIDE_ENV": "test",
            "MOBAIDE_WORKTREES_DIR": str(prefix / "worktrees"),
            # An inherited value must not point the agent at a real voice install.
            "MOBAIDE_VOICE_DIR": "",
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
            process_name = f"cla78_agent_{agent_port}"
            request.addfinalizer(lambda: _terminate(xprocess, process_name))
            starter = _make_starter(
                args=[sys.executable, "-u", "-m", "mobaide"],
                env={**env, "PORT": str(agent_port)},
                cwd=relay.tmp,
                ready=_agent_ready(agent_port),
            )
            _pid, log_path = xprocess.ensure(process_name, starter)
            running.append(process_name)
            return Path(log_path)

        def stop() -> None:
            _terminate(xprocess, running.pop())

        log_path = boot()
        app = _pair_by_qr(
            relay.client, log_path, prefix, device or MockDevice(name=f"{name}-owner"), name
        )
        return SpawnedAgent(
            app=app, prefix=prefix, log_path=log_path, env=env, _boot=boot, _stop=stop
        )

    return spawn


@pytest.fixture
def spawn_agent(request, xprocess, e2e_stack):
    """Factory for a dedicated agent subprocess on the shared relay.

    For tests that remove, restart or break their agent: the session-scoped
    ``e2e_stack`` agent is shared by every other test and must stay online.

    The agent boots unpaired, as after an install. ``device`` (a new one by
    default) pairs it by QR and is enrolled with it; ``agent.app`` is its app.
    """
    return _agent_spawner(request, xprocess, e2e_stack)


@pytest.fixture
def update_relay(request, xprocess):
    """A relay of its own, for a test that publishes a newer release: every
    agent on the shared relay would install it."""
    return _boot_relay(request, xprocess)


@pytest.fixture
def update_agent(request, xprocess, update_relay):
    """An enrolled agent on ``update_relay``."""
    return _agent_spawner(request, xprocess, update_relay)("e2e-update-agent")


@pytest.fixture(scope="session")
def compatible_agent(request, xprocess, e2e_stack):
    """An agent that serves plaintext: ``mobaide-agent mode compatible``.

    For the tests of apps from before the secure channel and of devices that
    are not enrolled.
    """
    return _agent_spawner(request, xprocess, e2e_stack)(
        "e2e-compatible-agent", mode="compatible"
    )


@dataclass
class TappedAgent:
    """An agent whose relay tunnel passes through a ``TunnelTap``."""

    agent: SpawnedAgent
    tap: TunnelTap

    @property
    def agent_id(self) -> str:
        return self.agent.agent_id

    @property
    def device(self) -> MockDevice:
        return self.agent.app.device

    @property
    def token(self) -> str:
        return self.agent.app.token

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
    agent = _agent_spawner(request, xprocess, stack)(
        name, device=MockDevice(name="e2e-tapped-owner"), mode="compatible"
    )
    tap = TunnelTap(f"ws://127.0.0.1:{stack.server_port}").start()
    request.addfinalizer(tap.stop)
    agent.restart({"RELAY_SERVER_URL": tap.ws_base})
    stack.client.wait_agent_online(agent.agent_id)
    return TappedAgent(agent=agent, tap=tap)


@pytest.fixture(scope="module")
def tapped_agent(request, xprocess, e2e_stack):
    """An agent of its own for the tests of one module, behind a
    ``TunnelTap``. It starts in compatible mode; a test that turns strict mode
    on turns it off again."""
    return _tapped_agent(request, xprocess, e2e_stack, "e2e-tapped-agent")


@dataclass
class PreviewStack(Relay):
    """What ``preview_stack`` hands to a test: a relay with dev-server previews
    on and an agent on it. Preview hosts are
    ``<label>.preview.e2e.test:<server_port>``; no DNS name resolves them, so a
    test connects to 127.0.0.1 and sends ``Host`` itself."""

    app: EnrolledApp
    agent_prefix: Path

    def agent_cli(self, *args: str):
        return run_agent_cli(self.agent_prefix, *args)


@pytest.fixture(scope="module")
def preview_relay(request, xprocess):
    """A relay of its own with previews on (plain HTTP, as ``manual_stack up
    --preview``), so the shared ``e2e_stack`` relay keeps them off."""
    return _boot_relay(request, xprocess, previews=True)


def _preview_stack(relay: Relay, agent: SpawnedAgent) -> PreviewStack:
    relay.client.wait_agent_online(agent.agent_id)
    return PreviewStack(
        **{f.name: getattr(relay, f.name) for f in fields(relay)},
        app=agent.app,
        agent_prefix=agent.prefix,
    )


@pytest.fixture(scope="module")
def preview_stack(request, xprocess, preview_relay):
    """``preview_relay`` and an agent in compatible mode, which needs no
    consent for previews."""
    spawn = _agent_spawner(request, xprocess, preview_relay)
    return _preview_stack(preview_relay, spawn("e2e-preview-agent", mode="compatible"))


@pytest.fixture
def new_install_preview_stack(request, xprocess, preview_relay):
    """``preview_relay`` and an agent in the mode that an install leaves it in."""
    spawn = _agent_spawner(request, xprocess, preview_relay)
    return _preview_stack(preview_relay, spawn("e2e-preview-new-install"))


@pytest.fixture(scope="module")
def tapped_preview_agent(request, xprocess, preview_stack):
    """``tapped_agent`` on the relay of ``preview_stack``, which has previews on."""
    return _tapped_agent(request, xprocess, preview_stack, "e2e-tapped-preview-agent")
