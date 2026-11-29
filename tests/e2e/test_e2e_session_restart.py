"""End-to-end test: a terminal session keeps running while the agent restarts.

With ``PERSIST_TERMINAL_SESSIONS`` the agent starts one PTY holder process per
terminal session. The holder outlives the agent; the next agent process finds
it and shows the session again, with the same id, pid and screen. A client
then sees a normal reconnect.

The agent here is a real subprocess that the test starts, ends and starts
again with the same identity, state folder and port. It is never the shared
``e2e_stack`` agent. ``MOBAIDE_TEST_PTY_HOLDER`` opts the test-mode agent into
real holders, and each session runs a small stdlib echo program, not a shell.

The echo program also takes orders from a file, so the test can make it write
or exit at a time when it is certain that no agent runs.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import pytest

from mock_mobile_client import FRAME_INPUT

pytestmark = [
    pytest.mark.timeout(240),
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="on Windows terminal sessions end with the agent",
    ),
]

# Echoes its terminal input byte for byte. An order file named after its pid
# makes it write the file's content, or exit, and then leave a receipt.
_ECHO_PROGRAM = r"""
import os, threading, time, tty

control = os.path.join(os.environ["MOBAIDE_E2E_CONTROL_DIR"], str(os.getpid()))
tty.setraw(0)


def take_orders():
    while True:
        try:
            with open(control + ".order", "rb") as handle:
                order = handle.read()
        except OSError:
            time.sleep(0.05)
            continue
        os.unlink(control + ".order")
        if order == b"exit":
            os._exit(0)
        os.write(1, order)
        open(control + ".receipt", "w").close()


threading.Thread(target=take_orders, daemon=True).start()
while True:
    data = os.read(0, 4096)
    if not data:
        break
    os.write(1, data)
"""


def _unique(prefix: str) -> bytes:
    return f"{prefix}-{uuid.uuid4().hex[:8]}".encode()


def _wait_until(predicate, *, timeout: float = 45.0, interval: float = 0.1, context=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(interval)
    detail = f"\n{context()}" if context is not None else ""
    raise TimeoutError(f"condition not met within {timeout}s{detail}")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class _RestartableAgent:
    """One agent identity whose process the test controls."""

    def __init__(self, stack, home: Path) -> None:
        self.home = home
        self._client = stack.client
        self.agent_id, agent_token = stack.client.create_agent("e2e-session-restart")
        self._port = _free_port()
        self._log_path = home / "agent.log"
        self.control_dir = home / "control"
        self.control_dir.mkdir()
        # A relayed create request cannot name a command: a terminal session
        # runs the login shell from $SHELL. This "shell" is the echo program.
        echo_shell = home / "bin" / "sh"
        echo_shell.parent.mkdir()
        echo_shell.write_text(f"#!{sys.executable}\n{_ECHO_PROGRAM}", encoding="utf-8")
        echo_shell.chmod(0o755)
        self._process: subprocess.Popen | None = None
        self._env = {
            **os.environ,
            "MOBAIDE_ENV": "test",
            "PERSIST_TERMINAL_SESSIONS": "true",
            "MOBAIDE_TEST_PTY_HOLDER": "1",
            "SHELL": str(echo_shell),
            "MOBAIDE_E2E_CONTROL_DIR": str(self.control_dir),
            "MOBAIDE_AGENT_PREFIX": str(home),
            "MOBAIDE_WORKTREES_DIR": str(home / "worktrees"),
            "JWT_SECRET_KEY": secrets.token_urlsafe(32),
            "HOST": "127.0.0.1",
            "PORT": str(self._port),
            "RELAY_SERVER_URL": f"ws://127.0.0.1:{stack.server_port}",
            "RELAY_AGENT_ID": self.agent_id,
            "RELAY_AGENT_TOKEN": agent_token,
            "MOBAIDE_AGENT_ALLOW_INSECURE_WS": "1",
            "RELAY_RECONNECT_BASE": "0.1",
            "RELAY_RECONNECT_MAX": "0.5",
            "LOG_FORMAT": "console",
            "LOG_LEVEL": "INFO",
            "PYTHONUNBUFFERED": "1",
        }
        # A CI runner can be a systemd service itself. This agent is a plain
        # process, which is the install type that keeps its sessions.
        self._env.pop("INVOCATION_ID", None)

    def start(self) -> None:
        with open(self._log_path, "ab") as log:
            self._process = subprocess.Popen(
                [sys.executable, "-u", "-m", "mobaide"],
                env=self._env,
                cwd=self.home,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        _wait_until(self._healthy, timeout=60.0, context=self.log_text)
        _wait_until(self._online, context=self.log_text)

    def _online(self) -> bool:
        return any(
            summary["agent_id"] == self.agent_id and summary["online"]
            for summary in self._client.list_agents()
        )

    def _healthy(self) -> bool:
        assert self._process is not None
        if self._process.poll() is not None:
            raise RuntimeError(f"the agent exited at start:\n{self.log_text()[-4000:]}")
        try:
            response = httpx.get(f"http://127.0.0.1:{self._port}/api/health", timeout=1.5)
        except httpx.HTTPError:
            return False
        return response.status_code == 200 and response.json().get("status") == "ok"

    def stop(self, how: signal.Signals) -> None:
        """End the agent process and wait until it is gone."""
        process, self._process = self._process, None
        if process is None:
            return
        process.send_signal(how)
        try:
            process.wait(timeout=60.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10.0)
            raise

    def log_text(self) -> str:
        return self._log_path.read_text(encoding="utf-8", errors="replace")

    def diagnostics(self) -> str:
        """The end of the agent log and the holders' life-cycle log."""
        holder_log = self.home / "logs" / "pty-holder.log"
        holders = (
            holder_log.read_text(encoding="utf-8", errors="replace")
            if holder_log.exists()
            else "(no holder log)"
        )
        return f"agent log:\n{self.log_text()[-3000:]}\nholder log:\n{holders[-2000:]}"

    def holder_pid(self, session_id: str) -> int:
        [record] = (self.home / "run").glob(f"pty-*/{session_id}.json")
        return int(json.loads(record.read_text(encoding="utf-8"))["holder_pid"])

    def holder_files(self, session_id: str) -> list[Path]:
        return list((self.home / "run").glob(f"pty-*/{session_id}.*"))


@pytest.fixture(scope="module")
def agent(e2e_stack):
    # Short on purpose: a holder's socket path must fit a Unix socket address
    # (104 bytes on macOS), and the default temp folder is too long there.
    home = Path(tempfile.mkdtemp(prefix="mobaide-e2e-", dir="/tmp"))
    restartable = _RestartableAgent(e2e_stack, home)
    try:
        restartable.start()
        yield restartable
    finally:
        try:
            restartable.stop(signal.SIGKILL)
        finally:
            from mobaide.core.held_pty import end_all_holders

            for socket_dir in (home / "run").glob("pty-*"):
                if not socket_dir.is_dir():
                    continue
                end_all_holders(socket_dir, timeout=3.0)
            shutil.rmtree(home, ignore_errors=True)


class _EchoSession:
    """A terminal session on ``agent``; its program is the echo program."""

    def __init__(self, stack, agent: _RestartableAgent) -> None:
        self._client = stack.client
        self._agent = agent
        self._token = stack.client.mint_mobile_token(agent.agent_id)
        self.session_id = stack.client.create_shell_session(agent.agent_id, self._token)
        row = self.row(self.first_listing())
        assert row is not None and row["state"] == "running"
        self.pid: int = row["pid"]
        self._control = agent.control_dir / str(self.pid)

    def type(self, marker: bytes) -> tuple[bytes, bytes]:
        """Attach, send ``marker`` and wait for its echo. Returns what the
        attach replayed and the live output."""
        return asyncio.run(
            self._client.replay_and_drive(
                self._agent.agent_id,
                self.session_id,
                self._token,
                frame=FRAME_INPUT + marker,
                expect=marker,
            )
        )

    def order(self, order: bytes) -> None:
        """Hand the echo program an order, with no agent involved."""
        staged = Path(f"{self._control}.staged")
        staged.write_bytes(order)
        os.replace(staged, f"{self._control}.order")

    def order_and_wait(self, output: bytes) -> None:
        self.order(output)
        _wait_until(
            lambda: os.path.exists(f"{self._control}.receipt"),
            context=self._agent.diagnostics,
        )

    def first_listing(self) -> list[dict]:
        """The first session list the agent serves, once its tunnel is up."""

        def attempt() -> tuple[list[dict]] | None:
            try:
                sessions = asyncio.run(
                    self._client.read_sessions_list(
                        self._agent.agent_id, self._token, timeout=5.0,
                    )
                )
            except Exception:
                return None
            return (sessions,)

        return _wait_until(attempt)[0]

    def row(self, sessions: list[dict]) -> dict | None:
        return next((s for s in sessions if s.get("session_id") == self.session_id), None)

    def delete(self) -> httpx.Response:
        return self._client.proxy_request(
            self._agent.agent_id, self._token, "DELETE", f"api/sessions/{self.session_id}",
        )


# Signal names, looked up in the test: Windows collects this module (and then
# skips it), and its ``signal`` module has no SIGKILL.
@pytest.mark.parametrize("how", ["SIGTERM", "SIGKILL"], ids=["stopped", "killed"])
def test_session_survives_an_agent_restart(e2e_stack, agent, how):
    session = _EchoSession(e2e_stack, agent)
    before, gap, after = _unique("BEFORE"), _unique("GAP"), _unique("AFTER")
    session.type(before)
    cli_pid = session.pid
    holder_pid = agent.holder_pid(session.session_id)

    agent.stop(getattr(signal, how))
    assert _pid_alive(cli_pid)
    session.order_and_wait(gap)
    agent.start()

    row = session.row(session.first_listing())
    assert row is not None, "the session is gone after the restart"
    assert (row["state"], row["pid"]) == ("running", cli_pid)
    replay, _echo = session.type(after)
    assert (replay.count(before), replay.count(gap)) == (1, 1)
    assert replay.index(before) < replay.index(gap)

    # A deliberate stop still ends the program, and its holder with it.
    assert session.delete().status_code == 204
    _wait_until(lambda: not _pid_alive(cli_pid) and not _pid_alive(holder_pid))
    assert session.row(session.first_listing()) is None


def test_session_whose_program_ended_during_the_gap_is_gone(e2e_stack, agent):
    session = _EchoSession(e2e_stack, agent)
    session.type(_unique("BEFORE"))
    cli_pid = session.pid

    agent.stop(signal.SIGTERM)
    session.order(b"exit")
    _wait_until(lambda: not _pid_alive(cli_pid))
    agent.start()

    assert session.row(session.first_listing()) is None
    _wait_until(lambda: agent.holder_files(session.session_id) == [])
