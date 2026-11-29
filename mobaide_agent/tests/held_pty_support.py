"""Shared pieces for the tests of terminal sessions kept in PTY holders.

Used by every test module that starts a holder: ``test_pty_holder.py``,
``test_held_pty.py``, ``test_held_sessions.py``, ``test_held_sessions_app.py``
and ``test_launcher_holders.py``. The fixtures ``holder_home`` and ``runtime``
are in ``conftest.py``. ``RawClient`` speaks the holder's wire format and
nothing else, so the holder tests do not depend on the agent's own client.
The children are small stdlib programs: no test starts a real CLI through a
holder.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from mobaide.core import pty_holder as wire
from mobaide.core.held_pty import HeldPtyBackend, HolderRuntime
from mobaide.core.pty_backend import PtyBackend

T = TypeVar("T")

NAMESPACE = "ns-under-test"


def wait_until(
    predicate: Callable[[], T], *, timeout: float = 10.0, interval: float = 0.02,
) -> T:
    """Poll ``predicate`` until it returns a truthy value, and return it."""
    deadline = time.monotonic() + timeout
    while True:
        result = predicate()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise AssertionError(f"condition not met within {timeout}s")
        time.sleep(interval)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def ended_pid() -> int:
    """The pid of a process that has ended."""
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def write_holder_record(
    socket_path: str | Path, holder_pid: int, *, release: str | None = None,
) -> None:
    """The record a holder keeps beside its socket, for a socket that the
    test made itself: which process serves it, and which release started it
    (``None``: a source run)."""
    Path(wire.record_path(str(socket_path))).write_text(
        json.dumps({"holder_pid": holder_pid, "release": release}), encoding="utf-8",
    )


def python_child(code: str, *, unbuffered: bool = True) -> list[str]:
    flags = ["-u"] if unbuffered else []
    return [sys.executable, *flags, "-c", code]


# A CLI that runs until something ends it.
SLEEPER = python_child("import time\ntime.sleep(300)\n")


def no_fallback() -> PtyBackend:
    """The fallback of a backend whose holder must start."""
    raise AssertionError("the holder did not start: the session fell back")


def make_runtime(
    home: Path,
    *,
    namespace: str = NAMESPACE,
    socket_dir: Path | None = None,
    orphan_seconds: float = 3600.0,
    release: str | None = None,
) -> HolderRuntime:
    return HolderRuntime(
        prefix=home,
        namespace=namespace,
        socket_dir=socket_dir or home / "run" / f"pty-{namespace}",
        log_path=home / "logs" / "pty-holder.log",
        orphan_seconds=orphan_seconds,
        release=release,
        agent_version="0.0.0-test",
    )


def detached_holder(
    runtime: HolderRuntime, session_id: str, *, meta: dict[str, Any] | None = None,
) -> int:
    """Start a holder as an agent process did, then let go of it as that
    agent's exit does. Returns the pid of its CLI, a ``SLEEPER``."""
    backend = HeldPtyBackend(runtime, session_id, no_fallback)
    if meta is not None:
        backend.set_meta(meta)
    backend.spawn(SLEEPER, cwd=None, env=None, rows=24, cols=80)
    pid = backend.get_pid()
    assert pid is not None
    backend.detach()
    return pid


class RawClient:
    """One bare connection to a holder's socket."""

    def __init__(self, socket_path: str | Path, *, timeout: float = 10.0) -> None:
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        self._sock.connect(str(socket_path))
        self._decoder = wire.FrameDecoder()
        self._frames: deque[tuple[int, bytes]] = deque()

    def next_frame(self) -> tuple[int, bytes] | None:
        """The next frame; ``None`` when the holder closed the connection."""
        while not self._frames:
            try:
                data = self._sock.recv(wire.OUTPUT_CHUNK_BYTES + 64)
            except ConnectionResetError:
                return None
            if not data:
                return None
            self._frames.extend(self._decoder.feed(data))
        return self._frames.popleft()

    def hello(self) -> dict[str, Any]:
        frame = self.next_frame()
        assert frame is not None, "the holder closed the connection before HELLO"
        kind, payload = frame
        assert kind == wire.FRAME_HELLO
        return json.loads(payload)

    def send(self, kind: int, payload: bytes = b"") -> None:
        self._sock.sendall(wire.encode_frame(kind, payload))

    def attach(self, offset: int) -> None:
        self.send(wire.FRAME_ATTACH, wire.OFFSET.pack(offset))

    def read_output(
        self, done: Callable[[bytes], bool] | None = None,
    ) -> tuple[int | None, bytes, dict[str, Any] | None]:
        """Read OUTPUT frames until ``done(output so far)``, or EXIT.

        Returns the offset of the first byte, the bytes and the EXIT payload
        (``None`` when ``done`` ended the read). Fails when a frame does not
        start where the frame before it ended.
        """
        first: int | None = None
        output = bytearray()
        while True:
            frame = self.next_frame()
            assert frame is not None, "the holder closed the connection mid-stream"
            kind, payload = frame
            if kind == wire.FRAME_EXIT:
                return first, bytes(output), json.loads(payload)
            if kind != wire.FRAME_OUTPUT:
                continue
            (offset,) = wire.OFFSET.unpack_from(payload)
            if first is None:
                first = offset
            assert offset == first + len(output), "gap or repeat between OUTPUT frames"
            output += payload[wire.OFFSET.size:]
            if done is not None and done(bytes(output)):
                return first, bytes(output), None

    def close(self) -> None:
        self._sock.close()

    def __enter__(self) -> RawClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def holder_hello(socket_path: str | Path) -> dict[str, Any]:
    """What the holder at ``socket_path`` says about itself right now."""
    with RawClient(socket_path) as client:
        return client.hello()


def recorded_output(socket_path: str | Path, marker: bytes) -> bytes:
    """Wait until the holder has recorded ``marker``; return its ring so far."""
    with RawClient(socket_path) as client:
        client.hello()
        client.attach(0)
        _first, output, _exit = client.read_output(lambda seen: marker in seen)
        return output
