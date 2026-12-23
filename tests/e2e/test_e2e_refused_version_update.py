"""The relay refuses the agent's protocol version with 4002, so no manifest can
come through the tunnel. The agent fetches the signed manifest over HTTPS and
installs the release. The harness relay is plain http on loopback instead.
"""
from __future__ import annotations

import functools
import hashlib
import io
import socket
import subprocess
import sys
import tarfile
import threading
import time
import venv
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import mobaide
from mobaide.agent.updater import (
    EXIT_RESTART_REQUESTED,
    InstallLayout,
    _release_venv_python,
)

pytestmark = pytest.mark.timeout(240)

NEW_VERSION = "999.0.0"
REFUSED_PROTOCOL_VERSION = 5

# The agent of this checkout with the version that an old release sends.
_OLD_AGENT = f"""
import runpy
import mobaide.relay.client as client
client.PROTOCOL_VERSION = {REFUSED_PROTOCOL_VERSION}
runpy.run_module("mobaide", run_name="__main__")
"""


def _install_old_release(layout: InstallLayout) -> Path:
    """Make this checkout the current release of the prefix and return its
    interpreter: only an agent that runs from its release updates itself."""
    release = layout.releases_dir / mobaide.__version__
    venv.create(release / "venv", with_pip=False)
    python = _release_venv_python(release)
    site_packages = subprocess.run(
        [str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()
    # The source directory by name: Python does not read the .pth file of an
    # editable install in a directory that comes from another .pth file.
    paths = [str(Path(mobaide.__file__).resolve().parents[1])]
    paths += [p for p in sys.path if p and Path(p).name == "site-packages"]
    Path(site_packages, "checkout.pth").write_text("\n".join(paths), encoding="utf-8")
    layout.current_version_file.write_text(mobaide.__version__, encoding="utf-8")
    return python


def _build_release(directory: Path) -> tuple[Path, Path, str]:
    """The tarball, the wheel and the lock digest of a release that only knows
    its version."""
    wheel = directory / f"mobaide_agent-{NEW_VERSION}-py3-none-any.whl"
    dist_info = f"mobaide_agent-{NEW_VERSION}.dist-info"
    files = {
        "mobaide/__init__.py": f'__version__ = "{NEW_VERSION}"\n',
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: mobaide-agent\nVersion: {NEW_VERSION}\n"
        ),
        f"{dist_info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: e2e\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record = f"{dist_info}/RECORD"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
        archive.writestr(record, "".join(f"{name},,\n" for name in (*files, record)))

    tarball = directory / f"agent-{NEW_VERSION}.tar.gz"
    lock = b"# This release has no dependencies.\n"
    with tarfile.open(tarball, "w:gz") as archive:
        info = tarfile.TarInfo("requirements.lock")
        info.size = len(lock)
        archive.addfile(info, io.BytesIO(lock))
    return tarball, wheel, hashlib.sha256(lock).hexdigest()


@pytest.fixture
def release_host(tmp_path):
    """The release files and the base URL that serves them."""
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield _build_release(tmp_path), f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _wait_for_line(log_path: Path, line: str, agent: subprocess.Popen) -> None:
    deadline = time.monotonic() + 30
    while line not in _text(log_path):
        assert agent.poll() is None and time.monotonic() < deadline, _text(log_path)[-4000:]
        time.sleep(0.1)


def _text(log_path: Path) -> str:
    return log_path.read_text(encoding="utf-8", errors="replace")


def test_an_agent_that_the_relay_refuses_installs_the_signed_release(
    update_relay, update_agent, release_host, tmp_path
):
    (tarball, wheel, lock_sha256), files_url = release_host
    update_agent.stop()
    layout = InstallLayout(prefix=update_agent.prefix)
    log_path = tmp_path / "old-agent.log"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with log_path.open("wb") as log:
        agent = subprocess.Popen(
            [str(_install_old_release(layout)), "-u", "-c", _OLD_AGENT],
            env={**update_agent.env, "PORT": str(port), "RELAY_RECONNECT_MAX": "1"},
            cwd=str(tmp_path),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        _wait_for_line(log_path, f"agent sent {REFUSED_PROTOCOL_VERSION}", agent)
        # Only now: the agent also looks for a release before it connects.
        update_relay.publish_manifest(
            update_relay.trust.sign_manifest(
                NEW_VERSION,
                tarball_url=f"{files_url}/{tarball.name}",
                tarball_sha256=hashlib.sha256(tarball.read_bytes()).hexdigest(),
                wheel_url=f"{files_url}/{wheel.name}",
                wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                dependency_lock_sha256=lock_sha256,
            )
        )
        exit_code = agent.wait(timeout=120)
    finally:
        agent.kill()
        agent.wait()

    agent_log = _text(log_path)
    assert "relay.authenticated" not in agent_log
    # The exit code that makes the supervisor start the launcher again, which
    # starts the release that the pointer names.
    assert exit_code == EXIT_RESTART_REQUESTED, agent_log[-4000:]
    assert layout.current_version_file.read_text(encoding="utf-8").strip() == NEW_VERSION
    installed = subprocess.run(
        [
            str(_release_venv_python(layout.releases_dir / NEW_VERSION)),
            "-c",
            "import mobaide; print(mobaide.__version__)",
        ],
        cwd=str(tmp_path),
        env={k: v for k, v in update_agent.env.items() if k != "PYTHONPATH"},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert installed.stdout.strip() == NEW_VERSION
